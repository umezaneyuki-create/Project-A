"""Offline-only coverage for the DEC-213 notebook AI single-request gate."""

import json
import importlib
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from django.test import RequestFactory, TransactionTestCase, override_settings

from core.models import (
    FacilityUser,
    FunctionPermission,
    HealthRecord,
    Notebook,
    OperationHistory,
    PermissionRole,
    SystemUser,
)

from core.services import ai_api_guard as guard
from core.services import notebook_ai


def _ledger():
    rows = [
        {"fixture_id": "MM-AI-01", "attempt_kind": "initial", "model": "gpt-6-luna",
         "status": "unknown_spend",
         "provisional_reserved_usd": "0.022726"},
        {"fixture_id": "MM-AI-01", "attempt_kind": "retry", "model": "gpt-6-luna",
         "status": "unknown_spend", "http_status": 400, "limited_exception": True,
         "limited_exception_sequence": 1, "provisional_reserved_usd": "0.022726"},
        {"fixture_id": "MM-AI-02", "attempt_kind": "initial", "model": "gpt-6-luna",
         "status": "completed", "limited_exception": True, "limited_exception_sequence": 2,
         "provisional_reserved_usd": "0"},
        {"fixture_id": "MM-AI-01", "attempt_kind": "initial", "round_id": "DEC196-R2",
         "model": "gpt-6-luna", "status": "unknown_spend", "provisional_reserved_usd": "0.022726"},
    ]
    return {
        "month_utc": datetime.now(timezone.utc).strftime("%Y-%m"), "request_count": 4,
        "estimated_usd": "0.000319", "estimated_since_dashboard_check_usd": "0",
        "dashboard_baseline_usd": "0.000319", "provisional_reserved_usd_total": "0.068178",
        "unknown_spend": True, "limited_exception_request_count": 2,
        "request_records": rows,
    }


def _context(**overrides):
    now = datetime.now(timezone.utc)
    data = {
        "approval_id": "DEC213-ONCE-20261124", "actor_id": "1", "facility_user_id": "101",
        "target_date": "2026-11-20", "estimated_usd": "0.001000", "platform_mtd_usd": "0.00",
        "usage_checked_at": now.isoformat(), "hard_limit_verified": True,
        "model_access_verified": True, "project_id_match": True, "model": "gpt-6-luna",
    }
    data.update(overrides)
    return data


class NotebookAIGuardTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "usage-2026-11.json"
        self.path.write_text(json.dumps(_ledger()), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def reserve(self, **overrides):
        return guard.reserve_notebook_request(self.path, context=_context(**overrides))

    @override_settings(OPENAI_API_KEY="offline-test-key", NOTEBOOK_AI_MODEL="gpt-6-luna",
                       NOTEBOOK_AI_TIMEOUT_SECONDS=4, NOTEBOOK_AI_OFFLINE_TEST_MODE=False)
    def test_t01_one_mocked_responses_call_has_project_header_and_store_false(self):
        response = BytesIO(json.dumps({
            "status": "completed", "usage": {"input_tokens": 100, "output_tokens": 20},
            "output": [{"type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "記録に基づく下書き"}]}],
        }).encode())
        response.status = 200
        request_count = []

        def fake_urlopen(request, timeout):
            request_count.append(request)
            return response

        with patch.object(notebook_ai, "urlopen", side_effect=fake_urlopen):
            draft, usage = notebook_ai._call_openai(
                {"当日の記録": "架空"}, model="gpt-6-luna", project_id="proj-test",
                return_usage=True, one_time=True,
            )
        self.assertEqual(1, len(request_count))
        self.assertEqual("proj-test", request_count[0].get_header("Openai-project"))
        self.assertFalse(json.loads(request_count[0].data)["store"])
        self.assertEqual(100, usage["input_tokens"])
        self.assertEqual("記録に基づく下書き", draft)

    def test_t02_missing_one_time_approval_is_rejected_before_reservation(self):
        with self.assertRaises(guard.EvaluationError):
            self.reserve(approval_id=None)
        self.assertEqual(4, json.loads(self.path.read_text(encoding="utf-8"))["request_count"])

    def test_t03_project_or_model_mismatch_is_rejected(self):
        for values in ({"project_id_match": False}, {"model": "other-model"}):
            with self.subTest(values=values), self.assertRaises(guard.EvaluationError):
                self.reserve(**values)

    def test_t04_stale_usage_and_cost_ceiling_fail_closed(self):
        with self.assertRaises(guard.EvaluationError):
            self.reserve(usage_checked_at="2020-01-01T00:00:00+00:00")
        with self.assertRaises(guard.EvaluationError):
            self.reserve(estimated_usd="0.050001")

    def test_t05_unknown_count_or_reserve_mismatch_rejected(self):
        ledger = _ledger()
        ledger["provisional_reserved_usd_total"] = "0.068177"
        self.path.write_text(json.dumps(ledger), encoding="utf-8")
        with self.assertRaises(guard.EvaluationError):
            self.reserve()

    def test_t06_duplicate_approval_is_consumed_atomically(self):
        barrier = threading.Barrier(2)

        def attempt():
            barrier.wait(timeout=5)
            try:
                self.reserve()
                return "reserved"
            except guard.EvaluationError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual(1, results.count("reserved"))
        self.assertEqual(1, results.count("rejected"))
        self.assertEqual(5, json.loads(self.path.read_text(encoding="utf-8"))["request_count"])

    def test_t07_success_records_cost_and_keeps_old_unknown_spend(self):
        self.reserve()
        row = guard.finalize_notebook_request(
            self.path, approval_id="DEC213-ONCE-20261124",
            usage={"input_tokens": 100, "output_tokens": 20, "input_tokens_details": {"cached_tokens": 0}},
            api_outcome="completed", db_outcome="created_private_draft",
        )
        after = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual("completed", row["status"])
        self.assertTrue(after["unknown_spend"])
        self.assertEqual(3, sum(x["status"] == "unknown_spend" for x in after["request_records"]))

    def test_t08_transport_failure_keeps_reservation_and_no_retry_record(self):
        self.reserve()
        row = guard.finalize_notebook_request(
            self.path, approval_id="DEC213-ONCE-20261124", usage=None, api_outcome="unknown",
        )
        self.assertEqual("unknown_spend", row["status"])
        self.assertEqual(5, json.loads(self.path.read_text(encoding="utf-8"))["request_count"])

    def test_t09_api_cost_remains_recorded_when_db_save_fails(self):
        self.reserve()
        guard.finalize_notebook_request(
            self.path, approval_id="DEC213-ONCE-20261124",
            usage={"input_tokens": 100, "output_tokens": 20}, api_outcome="completed",
            db_outcome="failed_or_not_saved",
        )
        row = json.loads(self.path.read_text(encoding="utf-8"))["request_records"][-1]
        self.assertEqual("completed", row["status"])
        self.assertEqual("failed_or_not_saved", row["db_outcome"])
        self.assertIn("actual_usd", row)

    def test_t10_interrupted_request_remains_in_progress_with_reserve(self):
        row = self.reserve()
        after = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual("in_progress", row["status"])
        self.assertEqual("0.069178", after["provisional_reserved_usd_total"])

    @override_settings(OPENAI_API_KEY="offline-test-key", NOTEBOOK_AI_MODEL="gpt-6-luna",
                       NOTEBOOK_AI_TIMEOUT_SECONDS=4, NOTEBOOK_AI_OFFLINE_TEST_MODE=False)
    def test_t11_normal_flow_cannot_use_one_time_mode(self):
        with self.assertRaises(notebook_ai.NotebookAIGenerationError):
            notebook_ai._call_openai({"x": "y"})

    def test_t12_meal_menu_unknown_spend_guard_is_shared_and_preserved(self):
        runner_dir = Path(__file__).resolve().parents[1] / "evaluations" / "meal_menu_ai"
        with patch.object(sys, "path", [str(runner_dir), *sys.path]):
            runner = importlib.import_module("eval_runner")
        self.assertIs(runner.EvaluationError, guard.EvaluationError)
        self.assertTrue(json.loads(self.path.read_text(encoding="utf-8"))["unknown_spend"])

    def test_t13_multiple_unknowns_cannot_pass_release_precondition(self):
        import importlib
        runner_dir = Path(__file__).resolve().parents[1] / "evaluations" / "meal_menu_ai"
        with patch.object(sys, "path", [str(runner_dir), *sys.path]):
            runner = importlib.import_module("eval_runner")
        failed_at = datetime.now(timezone.utc) - timedelta(hours=30)
        ledger = {
            "month_utc": failed_at.strftime("%Y-%m"), "request_count": 2, "unknown_spend": True,
            "provisional_reserved_usd_total": "0.200000",
            "request_records": [
                {"fixture_id": "MM-AI-01", "attempt_kind": "initial", "status": "unknown_spend",
                 "reserved_estimate_usd": "0.100000", "provisional_reserved_usd": "0.100000",
                 "failed_at_utc": failed_at.isoformat()},
                {"fixture_id": "MM-AI-02", "attempt_kind": "initial", "status": "unknown_spend",
                 "reserved_estimate_usd": "0.100000", "provisional_reserved_usd": "0.100000"},
            ],
        }
        path = Path(self.temp.name) / f"usage-{failed_at:%Y-%m}.json"
        path.write_text(json.dumps(ledger), encoding="utf-8")
        original = path.read_bytes()
        with patch.object(runner, "RESULTS_DIR", Path(self.temp.name)):
            with self.assertRaisesRegex(runner.EvaluationError, "exactly one unresolved"):
                runner.release_unknown_spend(
                    fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=failed_at.isoformat(),
                    recovery_approved_at_utc=datetime.now(timezone.utc).isoformat(),
                    confirmed_request_cost_usd="0", attribution_reference="test-record",
                )
        self.assertEqual(original, path.read_bytes())

    def test_t14_invalid_usage_stays_unknown(self):
        self.reserve()
        row = guard.finalize_notebook_request(
            self.path, approval_id="DEC213-ONCE-20261124",
            usage={"input_tokens": True, "output_tokens": 20}, api_outcome="completed",
        )
        self.assertEqual("unknown_spend", row["status"])

    def test_t15_month_change_rejects_reuse_and_preserves_consumption(self):
        self.path = Path(self.temp.name) / "usage-2026-12.json"
        self.path.write_text(json.dumps(_ledger()), encoding="utf-8")
        with self.assertRaises(guard.EvaluationError):
            self.reserve(usage_checked_at="2026-11-24T00:00:00+00:00")

    def test_t16_ledger_write_failure_prevents_reservation_and_request(self):
        with patch.object(guard, "write_json_atomic", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.reserve()
        self.assertEqual(4, json.loads(self.path.read_text(encoding="utf-8"))["request_count"])


@override_settings(OPENAI_API_KEY="offline-test-key", NOTEBOOK_AI_MODEL="gpt-6-luna",
                   NOTEBOOK_AI_TIMEOUT_SECONDS=4, NOTEBOOK_AI_OFFLINE_TEST_MODE=False)
class NotebookAIPostResponseLedgerFailureTests(TransactionTestCase):
    """Prove a failed post-response ledger write cannot create a business draft."""

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="単件費用台帳失敗テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-NBLEDGER0001",
            full_name="単件費用台帳失敗テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        for code in ("NOTEBOOK_MANAGE", "HEALTH_RECORD", "BATH_RECORD", "MEAL_RECORD",
                     "WATER_RECORD", "ACTIVITY_OBSERVATION", "OTHER_RECORD"):
            values = {f"{operation}_permission": "NOT_APPLICABLE" for operation in
                      ("view", "create", "edit", "delete", "confirm", "publish", "manage")}
            values["view_permission"] = "ALLOW"
            if code == "NOTEBOOK_MANAGE":
                values.update(create_permission="ALLOW", edit_permission="ALLOW", confirm_permission="ALLOW")
            FunctionPermission.objects.create(
                permission_role=self.role, business_function=code, **values,
            )
        self.facility_user = FacilityUser.objects.create(
            full_name="模擬利用者", name_kana="モギリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
            contact_name="模擬家族", contact_phone="09000000000",
            contact_email="family@example.test", resident_address="架空住所", contact_address="架空住所",
        )
        self.target_date = date(2026, 11, 20)
        HealthRecord.objects.create(
            facility_user=self.facility_user, target_date=self.target_date,
            confirmed_temperature=Decimal("36.5"), confirmed_systolic_blood_pressure=120,
            confirmed_diastolic_blood_pressure=70, confirmed_pulse=72,
            confirmed_oxygen_saturation=98,
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            special_note="", special_note_publish_status=HealthRecord.PublishStatus.PRIVATE,
            confirmation_comment="", confirmation_comment_publish_status=HealthRecord.PublishStatus.PRIVATE,
        )
        self.request = RequestFactory().post("/internal/notebooks/ai-draft/")
        self.request.user = SystemUser.objects.get(pk=self.staff.pk)
        self.temp = tempfile.TemporaryDirectory()
        self.ledger_path = Path(self.temp.name) / "usage-2026-11.json"
        self.initial_ledger = _ledger()
        self.ledger_path.write_text(json.dumps(self.initial_ledger), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_t17_post_response_ledger_write_failure_keeps_reservation_and_blocks_draft_and_replay(self):
        approval_id = "DEC213-ONCE-POST-RESPONSE-20261124"
        context = {
            "approval_id": approval_id,
            "approved_project_id": "proj-test",
            "platform_mtd_usd": "0.00",
            "usage_checked_at": datetime.now(timezone.utc).isoformat(),
            "hard_limit_verified": True,
            "model_access_verified": True,
        }
        response = BytesIO(json.dumps({
            "status": "completed",
            "usage": {"input_tokens": 100, "output_tokens": 30,
                      "input_tokens_details": {"cached_tokens": 0}},
            "output": [{"type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "模擬下書き"}]}],
        }).encode("utf-8"))
        response.status = 200
        real_write = guard.write_json_atomic
        write_count = 0

        def fail_only_post_response_write(path, value):
            nonlocal write_count
            write_count += 1
            if write_count == 1:
                return real_write(path, value)
            raise OSError("injected post-response ledger persistence failure")

        with patch.dict("os.environ", {"OPENAI_PROJECT_ID": "proj-test"}):
            with patch.object(notebook_ai, "_notebook_ledger_path", return_value=self.ledger_path):
                with patch.object(guard, "write_json_atomic", side_effect=fail_only_post_response_write):
                    with patch.object(notebook_ai, "urlopen", return_value=response) as api:
                        with self.assertRaisesRegex(notebook_ai.NotebookAIGenerationError, "費用台帳を確定できません"):
                            notebook_ai.generate_notebook_draft_once(
                                self.request, facility_user_id=self.facility_user.pk,
                                target_date=self.target_date, context=context,
                            )

                        persisted = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                        row = persisted["request_records"][-1]
                        self.assertEqual(1, api.call_count)
                        self.assertEqual(2, write_count)
                        self.assertEqual(5, persisted["request_count"])
                        self.assertEqual(self.initial_ledger["request_records"], persisted["request_records"][:4])
                        self.assertTrue(persisted["unknown_spend"])
                        self.assertEqual(3, sum(item["status"] == "unknown_spend"
                                                for item in persisted["request_records"]))
                        self.assertEqual(2, persisted["limited_exception_request_count"])
                        self.assertEqual(self.initial_ledger["estimated_usd"], persisted["estimated_usd"])
                        self.assertEqual(self.initial_ledger["estimated_since_dashboard_check_usd"],
                                         persisted["estimated_since_dashboard_check_usd"])
                        self.assertEqual("in_progress", row["status"])
                        self.assertEqual(approval_id, row["one_time_approval_id"])
                        self.assertEqual(1, row["api_requests"])
                        self.assertGreater(Decimal(row["provisional_reserved_usd"]), Decimal("0"))
                        self.assertEqual(Decimal("0.068178") + Decimal(row["provisional_reserved_usd"]),
                                         Decimal(persisted["provisional_reserved_usd_total"]))
                        self.assertEqual(0, Notebook.objects.count())
                        self.assertFalse(OperationHistory.objects.exists())

                        with self.assertRaises(notebook_ai.NotebookAIGenerationError):
                            notebook_ai.generate_notebook_draft_once(
                                self.request, facility_user_id=self.facility_user.pk,
                                target_date=self.target_date, context=context,
                            )
                        self.assertEqual(1, api.call_count)
                        after_replay = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                        self.assertEqual(persisted, after_replay)



    def test_redirect_retains_unknown_spend_and_rejects_replay_without_saving(self):
        import io
        import urllib.request
        from email.message import Message
        from urllib.response import addinfourl
        from core.models import NotebookPhotoRelation
        requests = []
        class Transport(urllib.request.BaseHandler):
            handler_order = 0
            def https_open(self, request):
                requests.append(request.full_url)
                headers = Message()
                headers["Location"] = "https://other.invalid/sensitive-location"
                result = addinfourl(io.BytesIO(b"sensitive-body"), headers, request.full_url, 302)
                result.msg = "mock"
                return result
        def opener(handler):
            return urllib.request.build_opener(handler, Transport())
        approval_id = "DEC213-REDIRECT-TEST"
        context = {"approval_id": approval_id, "approved_project_id": "proj-test",
                   "platform_mtd_usd": "0.00", "usage_checked_at": datetime.now(timezone.utc).isoformat(),
                   "hard_limit_verified": True, "model_access_verified": True}
        with patch.dict("os.environ", {"OPENAI_PROJECT_ID": "proj-test"}), patch.object(notebook_ai, "_notebook_ledger_path", return_value=self.ledger_path), patch.object(notebook_ai, "build_opener", side_effect=opener):
            for attempt in range(2):
                with self.assertRaises(notebook_ai.NotebookAIGenerationError) as error:
                    notebook_ai.generate_notebook_draft_once(self.request, facility_user_id=self.facility_user.pk, target_date=self.target_date, context=context)
                self.assertNotIn("sensitive-location", str(error.exception))
                self.assertNotIn("sensitive-body", str(error.exception))
            self.assertEqual([notebook_ai.RESPONSES_URL], requests)
        saved = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(5, saved["request_count"])
        self.assertEqual(self.initial_ledger["request_records"], saved["request_records"][:4])
        self.assertEqual(4, sum(r["status"] == "unknown_spend" for r in saved["request_records"]))
        self.assertEqual(2, saved["limited_exception_request_count"])
        self.assertTrue(saved["unknown_spend"])
        row = saved["request_records"][-1]
        self.assertEqual(approval_id, row["one_time_approval_id"])
        self.assertGreater(Decimal(row["provisional_reserved_usd"]), 0)
        self.assertEqual(Decimal("0.068178") + Decimal(row["provisional_reserved_usd"]), Decimal(saved["provisional_reserved_usd_total"]))
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(NotebookPhotoRelation.objects.exists())
        self.assertFalse(OperationHistory.objects.exists())


class NotebookAICommandDatabaseGateTests(TestCase):
    def test_database_gate_requires_exact_name_and_matching_connection(self):
        from django.core.management import CommandError
        from core.management.commands import generate_notebook_ai_once as command
        expected = "project_a_synthetic_notebook_ai_test_20261124_r1"
        self.assertEqual(expected, command.APPROVED_TEST_DATABASE)
        options = {"execute": True, "confirm": True}
        rejected = ("project_a_notebook_ai_test_20261124_r1",
                    "project_a_synthetic_baseline_20261120_r2",
                    "project_a_synthetic_restoretest_20261120_r1",
                    "project_a_synthetic_other")
        for name in rejected:
            with self.subTest(name=name), patch.object(command.settings, "DATABASES", {"default": {"NAME": name}}), patch.object(command, "generate_notebook_draft_once") as generate:
                with self.assertRaises(CommandError):
                    command.Command().handle(**options)
                generate.assert_not_called()
        with patch.object(command.settings, "DATABASES", {"default": {"NAME": expected}}), patch.object(command.connection, "vendor", "postgresql"), patch.object(command.connection, "cursor") as cursor, patch.object(command, "generate_notebook_draft_once") as generate:
            cursor.return_value.__enter__.return_value.fetchone.return_value = ("other",)
            with self.assertRaisesRegex(CommandError, "一致しません"):
                command.Command().handle(**options)
            generate.assert_not_called()
        with patch.object(command.settings, "DATABASES", {"default": {"NAME": expected}}), patch.object(command.settings, "OPENAI_API_KEY", ""), patch.object(command.connection, "vendor", "postgresql"), patch.object(command.connection, "cursor") as cursor, patch.object(command, "generate_notebook_draft_once") as generate:
            cursor.return_value.__enter__.return_value.fetchone.return_value = (expected,)
            with self.assertRaisesRegex(CommandError, "API認証設定"):
                command.Command().handle(**options, approved_project_id=None)
            generate.assert_not_called()
        with patch.object(command, "generate_notebook_draft_once") as generate:
            with self.assertRaises(CommandError):
                command.Command().handle(execute=False, confirm=False)
            generate.assert_not_called()


class StepFGuardTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "ledger.json"
        self.initial = _ledger()
        self.initial.update(request_count=5, estimated_usd="0.000361", estimated_since_dashboard_check_usd="0.000042")
        self.initial["request_records"].append({"flow": "notebook_once", "one_time_approval_id": "NB-AI-20261125-01", "status": "completed", "api_outcome": "completed", "db_outcome": "created_private_draft", "api_requests": 1, "actual_usd": "0.000042", "provisional_reserved_usd": "0", "model": "gpt-6-luna", "actor_id": "2", "facility_user_id": "1", "target_date": "2026-11-07"})
        self.path.write_text(json.dumps(self.initial), encoding="utf-8")
        self.context = _context(step_f=True, isolated_step_f_verified=True, actor_id="2", facility_user_id="6", target_date="2026-11-25", approval_id="TEST-STEP-F-0001")

    def tearDown(self):
        self.temp.cleanup()

    def test_ft03_ft06_success_once_and_different_id_rejected(self):
        guard.reserve_notebook_request(self.path, context=self.context)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(6, saved["request_count"])
        self.assertEqual(self.initial["request_records"], saved["request_records"][:5])
        self.assertTrue(saved["unknown_spend"])
        for ident in ("TEST-STEP-F-0001", "TEST-STEP-F-0002", "NB-AI-20261125-01"):
            with self.assertRaises(guard.EvaluationError):
                guard.reserve_notebook_request(self.path, context=dict(self.context, approval_id=ident))

    def test_ft04_and_ft08_target_and_expired_or_excess_are_rejected(self):
        for changes in ({"actor_id":"3"}, {"facility_user_id":"7"}, {"target_date":"2026-11-24"}, {"isolated_step_f_verified":False}, {"estimated_usd":"0.06"}, {"hard_limit_verified":False}, {"project_id_match":False}, {"usage_checked_at":"2020-01-01T00:00:00Z"}, {"approval_id":"NB-AI-20261125-01"}):
            with self.subTest(changes=changes), self.assertRaises(guard.EvaluationError):
                guard.reserve_notebook_request(self.path, context=dict(self.context, **changes))
        self.assertEqual(self.initial, json.loads(self.path.read_text(encoding="utf-8")))

    def test_ft05_each_step_e_field_and_totals_must_match(self):
        for key,value in (("one_time_approval_id","wrong"),("status","unknown_spend"),("api_outcome","unknown"),("db_outcome","failed"),("actual_usd","0.000043"),("api_requests",2),("provisional_reserved_usd","0.01")):
            altered = json.loads(json.dumps(self.initial)); altered["request_records"][-1][key] = value
            with self.subTest(key=key), self.assertRaises(guard.EvaluationError):
                guard.validate_step_f_initial_ledger(altered)
        for key,value in (("request_count",4),("limited_exception_request_count",3),("unknown_spend",False),("provisional_reserved_usd_total","0"),("estimated_usd","0")):
            altered = json.loads(json.dumps(self.initial)); altered[key]=value
            with self.subTest(key=key), self.assertRaises(guard.EvaluationError):
                guard.validate_step_f_initial_ledger(altered)

    def test_ft07_concurrent_distinct_approvals_only_one_reservation(self):
        def attempt(i):
            try:
                guard.reserve_notebook_request(self.path, context=dict(self.context, approval_id=f"TEST-STEP-F-{i:04}"))
                return True
            except guard.EvaluationError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(1, sum(pool.map(attempt, (1, 2))))

    def test_ft10_unknown_and_ft12_step_e_cannot_use_f_state(self):
        with self.assertRaises(guard.EvaluationError):
            guard.reserve_notebook_request(self.path, context=_context())
        guard.reserve_notebook_request(self.path, context=self.context)
        guard.finalize_notebook_request(self.path, approval_id=self.context["approval_id"], usage=None, api_outcome="unknown")
        saved=json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual("unknown_spend",saved["request_records"][-1]["status"])
        self.assertEqual(4, sum(r["status"]=="unknown_spend" for r in saved["request_records"]))
        self.assertTrue(saved["unknown_spend"])
        self.assertEqual(Decimal("0.068178")+Decimal("0.001000"), Decimal(saved["provisional_reserved_usd_total"]))
        with self.assertRaises(guard.EvaluationError):
            guard.reserve_notebook_request(self.path, context=dict(self.context, approval_id="TEST-STEP-F-0009"))

    def test_ft09_completed_usage_preserves_prior_history_and_prevents_new_approval(self):
        guard.reserve_notebook_request(self.path, context=self.context)
        row=guard.finalize_notebook_request(self.path, approval_id=self.context["approval_id"], usage={"input_tokens":100,"output_tokens":30}, api_outcome="completed", db_outcome="pending")
        saved=json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual("completed", row["status"])
        self.assertEqual("0",row["provisional_reserved_usd"])
        self.assertEqual(self.initial["request_records"],saved["request_records"][:5])
        self.assertEqual("0.068178",saved["provisional_reserved_usd_total"])
        self.assertEqual(3,sum(r["status"]=="unknown_spend" for r in saved["request_records"]))
        with self.assertRaises(guard.EvaluationError):
            guard.reserve_notebook_request(self.path,context=dict(self.context,approval_id="TEST-STEP-F-0008"))

    def test_ft11_finalize_failure_leaves_persisted_reservation(self):
        guard.reserve_notebook_request(self.path,context=self.context)
        before=json.loads(self.path.read_text(encoding="utf-8"))
        with patch.object(guard,"write_json_atomic",side_effect=OSError("offline failure")):
            with self.assertRaises(OSError):
                guard.finalize_notebook_request(self.path,approval_id=self.context["approval_id"],usage={"input_tokens":100,"output_tokens":30},api_outcome="completed")
        after=json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(before,after)
        self.assertEqual("in_progress",after["request_records"][-1]["status"])
        with self.assertRaises(guard.EvaluationError):
            guard.reserve_notebook_request(self.path,context=dict(self.context,approval_id="TEST-STEP-F-0010"))

    def test_ft04_command_requires_exact_environment_and_target(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from django.core.management import CommandError
        from core.management.commands import generate_notebook_ai_once as cmd
        options = {"step_f":True,"execute":True,"confirm":True,"approved_project_id":"proj-test", "actor_id":2,"facility_user_id":6,"target_date":"2026-11-25","approval_id":"TEST-STEP-F-0001","platform_mtd_usd":"0","usage_checked_at":datetime.now(timezone.utc).isoformat(),"hard_limit_verified":True,"model_access_verified":True}
        photo = str(cmd.STEP_F_PHOTOS)
        env = {"PROJECT_A_DB_NAME":cmd.STEP_F_DB,"PROJECT_A_PRIVATE_PHOTO_ROOT":photo,"OPENAI_PROJECT_ID":"proj-test"}
        cursor=MagicMock(); cursor.__enter__.return_value.fetchone.return_value=(cmd.STEP_F_DB,)
        with patch.dict("os.environ",env), patch.object(cmd.settings,"DATABASES",{"default":{"NAME":cmd.STEP_F_DB}}), patch.object(cmd.settings,"PROJECT_A_PRIVATE_PHOTO_ROOT",photo), patch.object(cmd.settings,"OPENAI_API_KEY","offline-key"), patch.object(cmd.connection,"vendor","postgresql"), patch.object(cmd.connection,"cursor",return_value=cursor), patch.object(cmd.Path,"is_dir",return_value=True), patch.object(cmd.SystemUser.objects,"get",side_effect=lambda **kw: SimpleNamespace(pk=kw["pk"])), patch.object(cmd.FacilityUser.objects,"get",side_effect=lambda **kw: SimpleNamespace(pk=kw["pk"])), patch.object(cmd,"has_staff_permission",return_value=True), patch.object(cmd,"generate_notebook_draft_once",return_value=SimpleNamespace(pk=1)) as generate:
            for changes in ({"actor_id":3},{"facility_user_id":7},{"target_date":"2026-11-24"}):
                with self.subTest(changes=changes), self.assertRaises(CommandError):
                    cmd.Command().handle(**dict(options,**changes))
            generate.assert_not_called()
            with patch.dict("os.environ",{"PROJECT_A_DB_NAME":"project_a_dev"}), self.assertRaises(CommandError):
                cmd.Command().handle(**options)
            with patch.dict("os.environ",{"PROJECT_A_PRIVATE_PHOTO_ROOT":"C:/wrong"}), self.assertRaises(CommandError):
                cmd.Command().handle(**options)
            cursor.__enter__.return_value.fetchone.return_value=("other",)
            with self.assertRaises(CommandError):
                cmd.Command().handle(**options)
            generate.assert_not_called()


    def test_ft04_service_environment_rejects_actual_db_mismatch(self):
        from unittest.mock import MagicMock
        conn=MagicMock();conn.settings_dict={"NAME":"project_a_synthetic_notebook_ai_test_20261125_r2"}
        conn.cursor.return_value.__enter__.return_value.fetchone.return_value=("different",)
        root=r"C:\Project A Data\synthetic-work\notebook-ai-test-20261125-r2"
        with patch.dict("os.environ",{"PROJECT_A_DB_NAME":"project_a_synthetic_notebook_ai_test_20261125_r2","PROJECT_A_PRIVATE_PHOTO_ROOT":root}), override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=root), patch("django.db.connection",conn), patch.object(Path,"is_dir",return_value=True):
            with self.assertRaises(notebook_ai.NotebookAIGenerationError):
                notebook_ai._verify_step_f_environment()
            conn.cursor.return_value.__enter__.return_value.fetchone.return_value=("project_a_synthetic_notebook_ai_test_20261125_r2",)
            notebook_ai._verify_step_f_environment()


@override_settings(OPENAI_API_KEY="offline-test-key", NOTEBOOK_AI_MODEL="gpt-6-luna", NOTEBOOK_AI_TIMEOUT_SECONDS=4, NOTEBOOK_AI_OFFLINE_TEST_MODE=False)
class StepFIntegrationTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        NotebookAIPostResponseLedgerFailureTests.setUp(self)
        self.addCleanup(self.temp.cleanup)
        self.fstaff = SystemUser.objects.create_user(id=2,login_identifier="PA-STEPF0000001",full_name="架空職員",account_type=SystemUser.AccountType.STAFF,account_status=SystemUser.AccountStatus.ENABLED,credential_status=SystemUser.CredentialStatus.REGULAR,permission_role=self.role)
        self.fuser = FacilityUser.objects.create(id=6,full_name="架空利用者",name_kana="カクウ",care_level=FacilityUser.CareLevel.CARE_1,start_date=date(2020,1,1))
        self.fday=date(2026,11,25)
        HealthRecord.objects.create(facility_user=self.fuser,target_date=self.fday,confirmed_temperature=Decimal("36.4"),confirmed_systolic_blood_pressure=124,confirmed_diastolic_blood_pressure=76,confirmed_pulse=72,confirmed_oxygen_saturation=98,confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,special_note="",special_note_publish_status=HealthRecord.PublishStatus.PRIVATE,confirmation_comment="",confirmation_comment_publish_status=HealthRecord.PublishStatus.PRIVATE)
        data=_ledger();data.update(request_count=5,estimated_usd="0.000361",estimated_since_dashboard_check_usd="0.000042")
        data["request_records"].append({"flow":"notebook_once","one_time_approval_id":"NB-AI-20261125-01","status":"completed","api_outcome":"completed","db_outcome":"created_private_draft","api_requests":1,"actual_usd":"0.000042","provisional_reserved_usd":"0","model":"gpt-6-luna","actor_id":"2","facility_user_id":"1","target_date":"2026-11-07"})
        self.ledger_path.write_text(json.dumps(data),encoding="utf-8")
        self.fcontext={"step_f":True,"approval_id":"TEST-STEP-F-INTEGRATION","approved_project_id":"proj-test","platform_mtd_usd":"0.00","usage_checked_at":datetime.now(timezone.utc).isoformat(),"hard_limit_verified":True,"model_access_verified":True}

    def _run_f(self, *, fail_write=False, fail_db=False, fail_api=False):
        from contextlib import ExitStack
        from types import SimpleNamespace
        root=r"C:\Project A Data\synthetic-work\notebook-ai-test-20261125-r2"
        env={"OPENAI_PROJECT_ID":"proj-test","PROJECT_A_DB_NAME":"project_a_synthetic_notebook_ai_test_20261125_r2","PROJECT_A_PRIVATE_PHOTO_ROOT":root}
        real_write=guard.write_json_atomic; count=[0]
        def writer(path,value):
            count[0]+=1
            if fail_write and count[0]==2: raise OSError("offline failure")
            return real_write(path,value)
        with ExitStack() as stack:
            stack.enter_context(patch.dict("os.environ",env))
            stack.enter_context(override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=root))
            stack.enter_context(patch.object(notebook_ai,"_verify_step_f_environment"))
            stack.enter_context(patch.object(notebook_ai,"_notebook_ledger_path",return_value=self.ledger_path))
            stack.enter_context(patch.object(guard,"write_json_atomic",side_effect=writer))
            api=stack.enter_context(patch.object(notebook_ai,"_call_openai",return_value=("架空の下書き",{"input_tokens":100,"output_tokens":30}),side_effect=notebook_ai.NotebookAIGenerationError("offline failure") if fail_api else None))
            if fail_db: stack.enter_context(patch.object(notebook_ai,"create_notebook",side_effect=RuntimeError("offline db failure")))
            try:
                result=notebook_ai.generate_notebook_draft_once(SimpleNamespace(user=self.fstaff),facility_user_id=6,target_date=self.fday,context=self.fcontext)
            except notebook_ai.NotebookAIGenerationError as exc:
                if not (fail_write or fail_db or fail_api): raise
                result=None
            return result,api.call_count

    def test_ft09_single_mocked_response_saves_draft_audit_and_cost(self):
        result,calls=self._run_f();self.assertEqual(1,calls);self.assertIsNotNone(result);self.assertEqual("下書き",result.notebook_status)
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.26",target_record_id=str(result.pk)).exists())
        d=json.loads(self.ledger_path.read_text(encoding="utf-8"));self.assertEqual("created_private_draft",d["request_records"][-1]["db_outcome"]);self.assertEqual(6,d["request_count"]);self.assertTrue(d["unknown_spend"])

    def test_ft11_post_response_failure_and_db_failure_do_not_save(self):
        result,calls=self._run_f(fail_write=True);self.assertIsNone(result);self.assertEqual(1,calls);self.assertFalse(Notebook.objects.filter(facility_user_id=6,target_date=self.fday).exists())
        d=json.loads(self.ledger_path.read_text(encoding="utf-8"));self.assertEqual("in_progress",d["request_records"][-1]["status"])

    def test_ft11_db_failure_records_cost_without_partial_draft(self):
        result,calls=self._run_f(fail_db=True)
        self.assertIsNone(result);self.assertEqual(1,calls)
        self.assertFalse(Notebook.objects.filter(facility_user_id=6,target_date=self.fday).exists())
        d=json.loads(self.ledger_path.read_text(encoding="utf-8"));row=d["request_records"][-1]
        self.assertEqual("completed",row["status"]);self.assertEqual("failed_or_not_saved",row["db_outcome"])
        self.assertEqual("0",row["provisional_reserved_usd"])
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.26",actor_id=2).exists())

    def test_ft10_unknown_response_blocks_distinct_approval(self):
        result,calls=self._run_f(fail_api=True);self.assertIsNone(result);self.assertEqual(1,calls)
        data=json.loads(self.ledger_path.read_text(encoding="utf-8"));self.assertEqual("unknown_spend",data["request_records"][-1]["status"])
        self.assertEqual(4,sum(r["status"]=="unknown_spend" for r in data["request_records"]))
        self.fcontext["approval_id"]="TEST-STEP-F-NEW-APPROVAL"
        result,calls=self._run_f(fail_api=True);self.assertIsNone(result);self.assertEqual(0,calls)
        self.assertFalse(Notebook.objects.filter(facility_user_id=6,target_date=self.fday).exists())
