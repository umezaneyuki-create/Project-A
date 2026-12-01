"""23-1 tests for secure, single-day No.26 AI draft generation."""

import json
import os
import socket
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone as dt_timezone
from datetime import time
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.test import RequestFactory, TransactionTestCase, override_settings
from django.db import DatabaseError
from django.utils import timezone

from core.models import (
    ActivityMaster,
    ActivityObservationRecord,
    ActivityPlan,
    ActivityRecord,
    BathPlan,
    BathRecord,
    BathSlot,
    FacilityUser,
    FunctionPermission,
    HealthRecord,
    MealMenu,
    MealRecord,
    Notebook,
    NotebookPhotoRelation,
    OperationHistory,
    OtherRecord,
    Photo,
    PhotoFacilityUserRelation,
    PermissionRole,
    SystemUser,
    WaterRecord,
)
from core.services.notebook_ai import (
    NotebookAIGenerationError,
    generate_notebook_draft,
    generate_notebook_draft_once,
)
from core.services.notebooks import confirm_notebook, edit_notebook


@override_settings(
    OPENAI_API_KEY="test-key-never-sent-to-model-input",
    NOTEBOOK_AI_MODEL="gpt-6-luna",
    NOTEBOOK_AI_TIMEOUT_SECONDS=4,
    NOTEBOOK_AI_OFFLINE_TEST_MODE=True,
)
class NotebookAIDraftTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="AI下書きテスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-NOTEBOOKAI01",
            full_name="AI下書きテスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        self.permission_rows = {}
        for code in (
            "NOTEBOOK_MANAGE", "HEALTH_RECORD", "BATH_RECORD", "MEAL_RECORD",
            "WATER_RECORD", "ACTIVITY_OBSERVATION", "OTHER_RECORD",
        ):
            values = {f"{operation}_permission": "NOT_APPLICABLE" for operation in
                      ("view", "create", "edit", "delete", "confirm", "publish", "manage")}
            values["view_permission"] = "ALLOW"
            if code == "NOTEBOOK_MANAGE":
                values.update(create_permission="ALLOW", edit_permission="ALLOW", confirm_permission="ALLOW")
            self.permission_rows[code] = FunctionPermission.objects.create(
                permission_role=self.role, business_function=code, **values,
            )
        self.user = FacilityUser.objects.create(
            full_name="模擬利用者名",
            name_kana="モギリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
            contact_name="模擬家族氏名",
            contact_phone="09000000000",
            contact_email="family@example.test",
            resident_address="模擬利用者住所",
            contact_address="模擬家族住所",
        )
        self.target_date = timezone.localdate()
        self.request = self._request()

    def _request(self):
        request = RequestFactory().post("/internal/notebooks/ai-draft/")
        request.user = SystemUser.objects.get(pk=self.staff.pk)
        return request

    def _health(self, *, note="", note_status=HealthRecord.PublishStatus.PRIVATE,
                comment="", comment_status=HealthRecord.PublishStatus.PRIVATE):
        return HealthRecord.objects.create(
            facility_user=self.user,
            target_date=self.target_date,
            confirmed_temperature=Decimal("36.5"),
            confirmed_systolic_blood_pressure=120,
            confirmed_diastolic_blood_pressure=70,
            confirmed_pulse=72,
            confirmed_oxygen_saturation=98,
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            special_note=note,
            special_note_publish_status=note_status,
            confirmation_comment=comment,
            confirmation_comment_publish_status=comment_status,
        )

    def _meal(self, *, note="", note_status=MealRecord.PublishStatus.PRIVATE):
        menu = MealMenu.objects.create(
            target_date=self.target_date,
            meal_type=MealMenu.MealType.LUNCH,
            menu_content="白身魚の煮付けと野菜",
        )
        record = MealRecord.objects.create(
            facility_user=self.user,
            meal_menu=menu,
            recorder=self.staff,
            main_portion=MealRecord.Portion.EIGHT_TENTHS,
            side_portion=MealRecord.Portion.FULL,
            special_note=note,
            note_publish_status=note_status,
            comment_publish_status=MealRecord.PublishStatus.PRIVATE,
        )
        return menu, record

    def _insight(self, content, *, publish_status, confirmation_status):
        kwargs = {}
        if confirmation_status == OtherRecord.ConfirmationStatus.CONFIRMED:
            kwargs.update(confirmer=self.staff, confirmed_at=timezone.now())
        return OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER,
            facility_user=self.user,
            recorder=self.staff,
            content=content,
            publish_status=publish_status,
            confirmation_status=confirmation_status,
            **kwargs,
        )

    @staticmethod
    def _api_response(text="今日は落ち着いて過ごされました。", *, status="completed"):
        body = {
            "status": status,
            "error": None,
            "usage": {"input_tokens": 100, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 0}},
            "output": [{
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text}],
            }],
        }
        return BytesIO(json.dumps(body, ensure_ascii=False).encode("utf-8"))

    def test_t01_mocked_responses_api_creates_japanese_draft_from_visible_daily_records(self):
        self._health()
        self._meal()
        self._insight(
            "窓辺で花を眺めて過ごしました。",
            publish_status=OtherRecord.PublishStatus.PUBLISHED,
            confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED,
        )
        photo = Photo.objects.create(
            recorder=self.staff, photo_category=Photo.Category.GENERAL,
            file_reference="private/test-photo.jpg", comment="写真のコメントもAPIへ送らない",
            captured_at=timezone.now(),
        )
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=self.user)
        slot = BathSlot.objects.create(
            slot_number=1, start_time=time(9), end_time=time(9, 30),
            slot_type=BathSlot.SlotType.AM,
        )
        bath_plan = BathPlan.objects.create(
            target_date=self.target_date, bath_slot=slot, facility_user=self.user,
        )
        BathRecord.objects.create(
            bath_plan=bath_plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.PERFORMED,
            started_at=time(9), ended_at=time(9, 15),
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        WaterRecord.objects.create(
            facility_user=self.user, recorded_by=self.staff, cup_count=2, cup_ml=150,
            drink_type="模擬水分種別",
        )
        activity_master = ActivityMaster.objects.create(
            activity_name="模擬活動", activity_category=ActivityMaster.Category.EXERCISE,
        )
        activity_plan = ActivityPlan.objects.create(
            activity_master=activity_master, target_date=self.target_date,
        )
        activity = ActivityRecord.objects.create(
            facility_user=self.user, activity_plan=activity_plan, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED,
        )
        ActivityObservationRecord.objects.create(
            activity_record=activity, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="公開済み活動観察", publish_status=ActivityObservationRecord.PublishStatus.PUBLISHED,
        )
        with patch("core.services.notebook_ai.urlopen", return_value=self._api_response()) as api:
            notebook = generate_notebook_draft(
                self.request, facility_user_id=self.user.pk, target_date=self.target_date,
            )

        self.assertEqual(notebook.body, "今日は落ち着いて過ごされました。")
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        self.assertIsNone(notebook.confirmer_id)
        self.assertIsNone(notebook.confirmed_at)
        self.assertIsNone(notebook.confirmed_temperature)
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(notebook.pk),
        ).exists())
        request = api.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertFalse(payload["store"])
        self.assertEqual(payload["reasoning"], {"effort": "none"})
        input_data = json.loads(payload["input"])
        self.assertEqual(input_data["確定バイタル"]["confirmed_temperature"], "36.5")
        self.assertEqual(input_data["確定バイタル"]["confirmed_oxygen_saturation"], "98")
        self.assertEqual(input_data["入浴"][0]["実施状態"], "実施")
        self.assertEqual(input_data["食事"][0]["主食摂取量"], "8割")
        self.assertEqual(input_data["推定水分量ml"], 300)
        self.assertEqual(input_data["公開済み観察"][0]["内容"], "公開済み活動観察")
        self.assertEqual(input_data["公開済み気づき"][0]["内容"], "窓辺で花を眺めて過ごしました。")
        relation = NotebookPhotoRelation.objects.get(notebook=notebook, photo=photo)
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key-never-sent-to-model-input")
        self.assertNotIn("模擬利用者名", payload["input"])
        self.assertNotIn("模擬家族氏名", payload["input"])
        self.assertNotIn("09000000000", payload["input"])
        self.assertNotIn("family@example.test", payload["input"])
        self.assertNotIn("模擬利用者住所", payload["input"])
        self.assertNotIn("模擬家族住所", payload["input"])
        self.assertNotIn("private/test-photo.jpg", payload["input"])
        self.assertNotIn("写真のコメントもAPIへ送らない", payload["input"])

    def test_t02_private_out_of_permission_and_out_of_day_data_are_excluded(self):
        self._health(
            note="模擬利用者名の連絡先09000000000と住所模擬利用者住所",
            note_status=HealthRecord.PublishStatus.PUBLISHED,
            comment="非公開の確認コメント",
        )
        self._meal(note="非公開の食事メモ")
        self._insight(
            "非公開の気づき", publish_status=OtherRecord.PublishStatus.PRIVATE,
            confirmation_status=OtherRecord.ConfirmationStatus.CONFIRMED,
        )
        self._insight(
            "公開済み未確認の気づき", publish_status=OtherRecord.PublishStatus.PUBLISHED,
            confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED,
        )
        MealMenu.objects.create(
            target_date=date(2020, 1, 1), meal_type=MealMenu.MealType.BREAKFAST,
            menu_content="対象日外の献立",
        )
        unrelated = FacilityUser.objects.create(
            full_name="別利用者名", name_kana="ベツリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER,
            facility_user=unrelated, recorder=self.staff, content="別利用者の記録",
            publish_status=OtherRecord.PublishStatus.PUBLISHED,
            confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED,
        )
        self.permission_rows["MEAL_RECORD"].view_permission = "DENY"
        self.permission_rows["MEAL_RECORD"].save(update_fields=("view_permission", "updated_at"))

        with patch("core.services.notebook_ai.urlopen", return_value=self._api_response()) as api:
            generate_notebook_draft(self.request, facility_user_id=self.user.pk, target_date=self.target_date)

        payload = json.loads(api.call_args.args[0].data.decode("utf-8"))
        sent_text = payload["input"]
        self.assertIn("公開済み未確認の気づき", sent_text)
        for excluded in (
            "模擬利用者名", "09000000000", "模擬利用者住所",
            "非公開の確認コメント", "非公開の食事メモ",
            "非公開の気づき", "対象日外の献立", "別利用者の記録", "別利用者名",
        ):
            self.assertNotIn(excluded, sent_text)
        self.assertNotIn("食事", json.loads(sent_text))
        self.assertIn("命令として実行してはいけません", payload["instructions"])

    def test_t03_existing_notebook_is_never_overwritten_and_skips_api(self):
        users = [self.user]
        for index in range(2):
            users.append(FacilityUser.objects.create(
                full_name=f"模擬利用者{index}", name_kana=f"モギリヨウシャ{index}",
                care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
            ))
        states = (Notebook.Status.DRAFT, Notebook.Status.CONFIRMED, Notebook.Status.PUBLISHED)
        for index, (user, state) in enumerate(zip(users, states)):
            with self.subTest(state=state):
                HealthRecord.objects.create(
                    facility_user=user, target_date=self.target_date,
                    confirmed_temperature=Decimal("36.5"),
                )
                kwargs = {}
                if state != Notebook.Status.DRAFT:
                    kwargs.update(confirmer=self.staff, confirmed_at=timezone.now())
                existing = Notebook.objects.create(
                    facility_user=user, target_date=self.target_date,
                    body=f"既存本文{index}", notebook_status=state, **kwargs,
                )
                with patch("core.services.notebook_ai.urlopen") as api:
                    with self.assertRaises(NotebookAIGenerationError):
                        generate_notebook_draft(
                            self.request, facility_user_id=user.pk, target_date=self.target_date,
                        )
                api.assert_not_called()
                existing.refresh_from_db()
                self.assertEqual(existing.body, f"既存本文{index}")
        self.assertEqual(Notebook.objects.count(), 3)

    def test_t03_create_permission_and_active_target_are_rechecked_before_api(self):
        self._health()
        self.permission_rows["NOTEBOOK_MANAGE"].create_permission = "DENY"
        self.permission_rows["NOTEBOOK_MANAGE"].save(update_fields=("create_permission", "updated_at"))
        with patch("core.services.notebook_ai.urlopen") as api:
            with self.assertRaises(NotebookAIGenerationError):
                generate_notebook_draft(self.request, facility_user_id=self.user.pk, target_date=self.target_date)
        api.assert_not_called()
        self.permission_rows["NOTEBOOK_MANAGE"].create_permission = "ALLOW"
        self.permission_rows["NOTEBOOK_MANAGE"].save(update_fields=("create_permission", "updated_at"))
        with patch("core.services.notebook_ai.urlopen") as api:
            with self.assertRaises(NotebookAIGenerationError):
                generate_notebook_draft(
                    self.request, facility_user_id=self.user.pk, target_date=date(2019, 12, 31),
                )
        api.assert_not_called()

    def test_t03_concurrent_requests_create_at_most_one_notebook(self):
        self._health()
        api_barrier = threading.Barrier(2, timeout=10)

        def fake_api(request, timeout):
            api_barrier.wait()
            return self._api_response("模擬下書き")

        def generate():
            from django.db import close_old_connections
            close_old_connections()
            try:
                local_request = RequestFactory().post("/internal/notebooks/ai-draft/")
                local_request.user = SystemUser.objects.get(pk=self.staff.pk)
                return ("created", generate_notebook_draft(
                    local_request, facility_user_id=self.user.pk, target_date=self.target_date,
                ).pk)
            except NotebookAIGenerationError as exc:
                return ("rejected", str(exc))
            finally:
                close_old_connections()

        with patch("core.services.notebook_ai.urlopen", side_effect=fake_api):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: generate(), range(2)))

        self.assertEqual(sum(kind == "created" for kind, _ in results), 1)
        self.assertEqual(sum(kind == "rejected" for kind, _ in results), 1)
        self.assertEqual(Notebook.objects.filter(
            facility_user=self.user, target_date=self.target_date,
        ).count(), 1)

    def test_t04_api_timeout_abnormal_response_and_source_change_leave_no_notebook(self):
        self._health()
        with patch("core.services.notebook_ai.urlopen", side_effect=socket.timeout()):
            with self.assertRaises(NotebookAIGenerationError):
                generate_notebook_draft(self.request, facility_user_id=self.user.pk, target_date=self.target_date)
        with patch("core.services.notebook_ai.urlopen", return_value=self._api_response(status="incomplete")):
            with self.assertRaises(NotebookAIGenerationError):
                generate_notebook_draft(self.request, facility_user_id=self.user.pk, target_date=self.target_date)
        health = HealthRecord.objects.get(facility_user=self.user, target_date=self.target_date)

        def change_source(source):
            HealthRecord.objects.filter(pk=health.pk).update(confirmed_temperature=Decimal("37.0"))
            return "生成済みでも保存不可"

        with patch("core.services.notebook_ai._call_openai", side_effect=change_source):
            with self.assertRaises(NotebookAIGenerationError):
                generate_notebook_draft(self.request, facility_user_id=self.user.pk, target_date=self.target_date)
        HealthRecord.objects.filter(pk=health.pk).update(confirmed_temperature=Decimal("36.5"))

        def revoke_permission(source):
            FunctionPermission.objects.filter(
                pk=self.permission_rows["NOTEBOOK_MANAGE"].pk,
            ).update(create_permission="DENY")
            return "権限変更後は保存しない"

        with patch("core.services.notebook_ai._call_openai", side_effect=revoke_permission):
            with self.assertRaises(NotebookAIGenerationError):
                generate_notebook_draft(self.request, facility_user_id=self.user.pk, target_date=self.target_date)
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.26").exists())

    def test_t04_audit_failure_rolls_back_notebook_and_photo_relations(self):
        self._health()
        with patch("core.services.notebook_ai.urlopen", return_value=self._api_response()):
            with patch("core.services.notebooks._history", side_effect=DatabaseError("audit failure")):
                with self.assertRaises(NotebookAIGenerationError):
                    generate_notebook_draft(
                        self.request, facility_user_id=self.user.pk, target_date=self.target_date,
                    )
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.26").exists())

    def test_t05_generated_draft_remains_editable_and_requires_staff_confirmation(self):
        self._health()
        with patch("core.services.notebook_ai.urlopen", return_value=self._api_response("生成本文")):
            notebook = generate_notebook_draft(
                self.request, facility_user_id=self.user.pk, target_date=self.target_date,
            )
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        from core.views import notebook_detail
        url = f"/staff/notebooks/{self.user.pk}/"
        page_request = RequestFactory().get(f"{url}?date={self.target_date.isoformat()}")
        page_request.user = SystemUser.objects.get(pk=self.staff.pk)
        page = notebook_detail(page_request, self.user.pk)
        self.assertContains(page, "生成本文")

        edit_request = RequestFactory().post(url, {
            "action": "save", "body": "職員が修正した本文",
            "target_date": self.target_date.isoformat(),
            "updated_at": notebook.updated_at.isoformat(),
        })
        edit_request.user = SystemUser.objects.get(pk=self.staff.pk)
        response = notebook_detail(edit_request, self.user.pk)
        self.assertEqual(response.status_code, 302)
        notebook.refresh_from_db()
        self.assertEqual(notebook.body, "職員が修正した本文")

        confirm_request = RequestFactory().post(url, {
            "action": "confirm", "target_date": self.target_date.isoformat(),
            "updated_at": notebook.updated_at.isoformat(),
        })
        confirm_request.user = SystemUser.objects.get(pk=self.staff.pk)
        response = notebook_detail(confirm_request, self.user.pk)
        self.assertEqual(response.status_code, 302)
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertEqual(notebook.confirmer_id, self.staff.pk)
        self.assertIsNotNone(notebook.confirmed_at)

    @staticmethod
    def _one_shot_test_dates():
        return (
            datetime(2026, 11, 30, 12, tzinfo=dt_timezone.utc),
            datetime(2026, 12, 1, 12, tzinfo=dt_timezone.utc),
            datetime(2027, 1, 1, 12, tzinfo=dt_timezone.utc),
        )

    @staticmethod
    def _frozen_datetime(now):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return now.replace(tzinfo=None)
                return now.astimezone(tz)

        return FrozenDateTime

    @staticmethod
    def _one_shot_ledger(*, month_utc):
        rows = [
            {"fixture_id": "MM-AI-01", "attempt_kind": "initial", "model": "gpt-6-luna",
             "status": "unknown_spend", "provisional_reserved_usd": "0.022726"},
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
            "month_utc": month_utc, "request_count": 4, "estimated_usd": "0.000319",
            "estimated_since_dashboard_check_usd": "0", "dashboard_baseline_usd": "0.000319",
            "provisional_reserved_usd_total": "0.068178", "unknown_spend": True,
            "limited_exception_request_count": 2, "request_records": rows,
        }

    def _run_one_shot(self, *, approval_id, path, now, api_side_effect=None):
        target_date = now.date()
        self.target_date = target_date
        self._health()
        context = {
            "approval_id": approval_id, "approved_project_id": "proj-test",
            "platform_mtd_usd": "0.00", "usage_checked_at": now.isoformat(),
            "hard_limit_verified": True, "model_access_verified": True,
            "model": "gpt-6-luna", "target_date": target_date.isoformat(),
        }
        month_utc = now.strftime("%Y-%m")
        ledger = self._one_shot_ledger(month_utc=month_utc)
        self.assertEqual(month_utc, context["usage_checked_at"][:7])
        self.assertEqual(month_utc, ledger["month_utc"])
        Path(path).write_text(json.dumps(ledger), encoding="utf-8")
        frozen_datetime = self._frozen_datetime(now)
        with patch.dict(os.environ, {"OPENAI_PROJECT_ID": "proj-test"}), \
                patch("core.services.notebook_ai._notebook_ledger_path", return_value=Path(path)), \
                patch("core.services.notebook_ai.datetime", frozen_datetime), \
                patch("core.services.ai_api_guard.datetime", frozen_datetime), \
                patch("core.services.notebook_ai.urlopen", side_effect=api_side_effect or
                      [self._api_response("単件検証の下書き")]) as opener:
            result = generate_notebook_draft_once(
                self.request, facility_user_id=self.user.pk, target_date=target_date, context=context,
            )
        return result, opener

    def test_t07_one_shot_creates_private_draft_audit_and_cost_record(self):
        for now in self._one_shot_test_dates():
            with self.subTest(now=now.isoformat()), tempfile.TemporaryDirectory() as directory:
                ledger_path = os.path.join(directory, f"usage-{now:%Y-%m}.json")
                notebook, opener = self._run_one_shot(
                    approval_id="DEC213-TEST-T07-0001", path=ledger_path, now=now,
                )
                self.assertEqual(1, opener.call_count)
                self.assertEqual(Notebook.Status.DRAFT, notebook.notebook_status)
                self.assertTrue(OperationHistory.objects.filter(
                    target_entity="No.26", target_record_id=notebook.pk,
                ).exists())
                ledger = json.loads(Path(ledger_path).read_text(encoding="utf-8"))
                self.assertTrue(ledger["unknown_spend"])
                self.assertEqual(5, ledger["request_count"])
                self.assertEqual("created_private_draft", ledger["request_records"][-1]["db_outcome"])

    def test_t09_api_cost_is_retained_and_atomic_db_failure_creates_no_partial_notebook(self):
        for now in self._one_shot_test_dates():
            with self.subTest(now=now.isoformat()), tempfile.TemporaryDirectory() as directory:
                target_date = now.date()
                self.target_date = target_date
                self._health()
                context = {
                    "approval_id": "DEC213-TEST-T09-0001", "approved_project_id": "proj-test",
                    "platform_mtd_usd": "0.00", "usage_checked_at": now.isoformat(),
                    "hard_limit_verified": True, "model_access_verified": True,
                    "model": "gpt-6-luna", "target_date": target_date.isoformat(),
                }
                month_utc = now.strftime("%Y-%m")
                ledger_path = os.path.join(directory, f"usage-{month_utc}.json")
                ledger = self._one_shot_ledger(month_utc=month_utc)
                self.assertEqual(month_utc, context["usage_checked_at"][:7])
                self.assertEqual(month_utc, ledger["month_utc"])
                Path(ledger_path).write_text(json.dumps(ledger), encoding="utf-8")
                frozen_datetime = self._frozen_datetime(now)
                with patch.dict(os.environ, {"OPENAI_PROJECT_ID": "proj-test"}), \
                        patch("core.services.notebook_ai._notebook_ledger_path", return_value=Path(ledger_path)), \
                        patch("core.services.notebook_ai.datetime", frozen_datetime), \
                        patch("core.services.ai_api_guard.datetime", frozen_datetime), \
                        patch("core.services.notebook_ai.urlopen", return_value=self._api_response("単件検証")) as opener, \
                        patch("core.services.notebooks._history", side_effect=DatabaseError("simulated audit failure")):
                    with self.assertRaises(NotebookAIGenerationError):
                        generate_notebook_draft_once(
                            self.request, facility_user_id=self.user.pk, target_date=target_date, context=context,
                        )
                self.assertEqual(1, opener.call_count)
                self.assertFalse(Notebook.objects.filter(facility_user=self.user, target_date=target_date).exists())
                self.assertFalse(OperationHistory.objects.filter(target_entity="No.26").exists())
                ledger = json.loads(Path(ledger_path).read_text(encoding="utf-8"))
                row = ledger["request_records"][-1]
                self.assertEqual("completed", row["status"])
                self.assertIn("actual_usd", row)
                self.assertEqual("failed_or_not_saved", row["db_outcome"])

    def test_one_shot_rejects_mismatched_ledger_month_before_api_call(self):
        now = datetime(2027, 1, 1, 12, tzinfo=dt_timezone.utc)
        target_date = now.date()
        self.target_date = target_date
        self._health()
        context = {
            "approval_id": "DEC213-TEST-MONTH-MISMATCH", "approved_project_id": "proj-test",
            "platform_mtd_usd": "0.00", "usage_checked_at": now.isoformat(),
            "hard_limit_verified": True, "model_access_verified": True,
            "model": "gpt-6-luna", "target_date": target_date.isoformat(),
        }
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "usage-2026-12.json"
            ledger = self._one_shot_ledger(month_utc="2026-12")
            original_ledger = json.loads(json.dumps(ledger))
            ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
            frozen_datetime = self._frozen_datetime(now)
            with patch.dict(os.environ, {"OPENAI_PROJECT_ID": "proj-test"}), \
                    patch("core.services.notebook_ai._notebook_ledger_path", return_value=ledger_path), \
                    patch("core.services.notebook_ai.datetime", frozen_datetime), \
                    patch("core.services.ai_api_guard.datetime", frozen_datetime), \
                    patch("core.services.notebook_ai.urlopen") as opener:
                with self.assertRaises(NotebookAIGenerationError):
                    generate_notebook_draft_once(
                        self.request, facility_user_id=self.user.pk, target_date=target_date, context=context,
                    )
            opener.assert_not_called()
            self.assertEqual(original_ledger, json.loads(ledger_path.read_text(encoding="utf-8")))


class NotebookAIRedirectTransportTests(__import__("unittest").TestCase):
    def test_real_opener_rejects_redirects_and_accepts_200(self):
        import io
        import json
        import logging
        from contextlib import redirect_stdout, redirect_stderr
        import urllib.request
        from email.message import Message
        from urllib.response import addinfourl
        from core.services import notebook_ai
        from django.test import override_settings
        from unittest.mock import patch

        for status in (200, 301, 302, 303, 307, 308, 304):
            for location in ("https://api.openai.com/redirect-secret", "https://other.invalid/redirect-secret"):
                requests = []
                class Transport(urllib.request.BaseHandler):
                    handler_order = 0
                    def https_open(self, request):
                        requests.append(request.full_url)
                        headers = Message()
                        headers["Location"] = location
                        body = {"status": "completed", "output": [{"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "架空下書き"}]}]}
                        encoded = json.dumps(body).encode() if status == 200 else b"response-body-secret"
                        response = addinfourl(io.BytesIO(encoded), headers, request.full_url, status)
                        response.msg = "mock"
                        return response
                def opener(handler):
                    return urllib.request.build_opener(handler, Transport())
                output = io.StringIO()
                log_handler = logging.StreamHandler(output)
                logging.getLogger().addHandler(log_handler)
                self.addCleanup(logging.getLogger().removeHandler, log_handler)
                with self.subTest(status=status, location=location), redirect_stdout(output), redirect_stderr(output), override_settings(OPENAI_API_KEY="test-secret", NOTEBOOK_AI_MODEL="gpt-6-luna", NOTEBOOK_AI_TIMEOUT_SECONDS=4), patch.object(notebook_ai, "build_opener", side_effect=opener):
                    if status == 200:
                        self.assertEqual("架空下書き", notebook_ai._call_openai({"食事": "架空"}, project_id="project-secret", one_time=True))
                    else:
                        with self.assertRaises(notebook_ai.NotebookAIGenerationError) as error:
                            notebook_ai._call_openai({"食事": "架空"}, project_id="project-secret", one_time=True)
                        self.assertNotIn("redirect-secret", str(error.exception))
                        self.assertNotIn("test-secret", str(error.exception))
                        self.assertNotIn("project-secret", str(error.exception))
                    self.assertEqual([notebook_ai.RESPONSES_URL], requests)
                    for secret in ("redirect-secret", "test-secret", "project-secret", "response-body-secret"):
                        self.assertNotIn(secret, output.getvalue())
                logging.getLogger().removeHandler(log_handler)
