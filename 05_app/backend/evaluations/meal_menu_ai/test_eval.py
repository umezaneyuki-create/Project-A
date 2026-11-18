"""Offline unit tests for the isolated meal-menu reader evaluation."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import eval_runner as runner
from generate_fixtures import GOLDEN_PATH, MANIFEST_PATH, verify


class FakeResponse:
    def __init__(self, payload, headers=None):
        self.payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.headers = headers or {"x-request-id": "req_mock_001"}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, *_args):
        return self.payload


def response_for(records, *, status="completed", usage=None):
    return {
        "id": "resp_mock_001",
        "status": status,
        "output": [{"type": "message", "status": "completed", "content": [
            {"type": "output_text", "text": json.dumps({"records": records}, ensure_ascii=False)}
        ]}],
        "usage": usage or {"input_tokens": 1200, "output_tokens": 200,
                           "input_tokens_details": {"cached_tokens": 0}},
    }


class FixtureTests(unittest.TestCase):
    def test_fixed_fixture_set_and_constraints(self):
        manifest = verify()
        self.assertEqual(12, len(manifest["fixtures"]))
        self.assertEqual(6, len(manifest["category_counts"]))
        self.assertEqual(1, max(row["page_count"] or 0 for row in manifest["fixtures"]))
        self.assertLessEqual(max(row["size_bytes"] for row in manifest["fixtures"]), runner.MAX_FILE_BYTES)
        self.assertEqual(12, len(json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]))
        self.assertEqual(12, len(json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["fixtures"]))


class RequestAndParsingTests(unittest.TestCase):
    def test_request_is_direct_inline_and_private(self):
        fixture, _gold, path = runner._get_fixture("MM-AI-01")
        body = runner.build_request_body("gpt-6-luna", fixture, path)
        self.assertEqual("gpt-6-luna", body["model"])
        self.assertEqual(runner.API_ENDPOINT, "https://api.openai.com/v1/responses")
        self.assertIs(body["store"], False)
        self.assertIs(body["stream"], False)
        self.assertEqual("json_schema", body["text"]["format"]["type"])
        self.assertTrue(body["text"]["format"]["strict"])
        media = body["input"][1]["content"][1]
        self.assertEqual("input_file", media["type"])
        self.assertEqual("high", media["detail"])
        self.assertTrue(media["file_data"].startswith("data:application/pdf;base64,"))
        self.assertNotIn("file_id", media)

    def test_image_and_pdf_inputs_use_high_detail(self):
        manifest, _gold = runner._load_fixture_data()
        image_fixture = next(row for row in manifest["fixtures"] if row["format"] == "jpeg")
        image_body = runner.build_request_body("gpt-6-luna", image_fixture,
                                               runner.FIXTURE_DIR / image_fixture["filename"])
        self.assertEqual("input_image", image_body["input"][1]["content"][1]["type"])
        self.assertEqual("high", image_body["input"][1]["content"][1]["detail"])

    def test_parse_valid_output_and_reject_refusal_incomplete_and_bad_schema(self):
        golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]["MM-AI-01"]["records"]
        self.assertEqual(golden, runner.parse_structured_output(response_for(golden)))
        refusal = {"status": "completed", "output": [{"type": "message", "status": "completed",
                   "content": [{"type": "refusal", "refusal": "refused"}]}]}
        with self.assertRaises(runner.ResponseFailure):
            runner.parse_structured_output(refusal)
        with self.assertRaises(runner.ResponseFailure):
            runner.parse_structured_output({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}})
        with self.assertRaises(runner.ResponseFailure):
            runner.parse_structured_output(response_for([{"unexpected": "field"}]))

    def test_http_error_diagnostics_are_allowlisted_and_never_include_message(self):
        body = json.dumps({"error": {
            "type": "invalid_request_error", "code": "unsupported_file",
            "param": "input[1].content[1]", "message": "private-body-and-secret-marker",
        }}).encode("utf-8")
        headers = Message()
        headers["x-request-id"] = "req_mock_123"
        error = urllib.error.HTTPError(runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(body))
        with self.assertRaises(runner.ResponseFailure) as raised:
            runner.send_request({}, api_key="secret-marker", project_id="proj", opener=lambda *_a, **_k: (_ for _ in ()).throw(error))
        failure = raised.exception
        self.assertEqual(400, failure.status)
        self.assertEqual("APIクライアントエラー", failure.category)
        self.assertEqual("invalid_request_error", failure.error_type)
        self.assertEqual("unsupported_file", failure.error_code)
        self.assertEqual("input[1].content[1]", failure.error_param)
        self.assertEqual("req_mock_123", failure.request_id)
        self.assertNotIn("private-body", str(failure))
        self.assertNotIn("secret-marker", str(failure))

    def test_http_error_rejects_invalid_diagnostic_values_and_malformed_json(self):
        body = json.dumps({"error": {
            "type": "bad type with spaces", "code": "x" * 65,
            "param": "Authorization: Bearer secret", "message": "must-not-leak",
        }}).encode("utf-8")
        details = runner._extract_api_error_details(body, 400, "request id with spaces")
        self.assertEqual("APIクライアントエラー", details["category"])
        self.assertIsNone(details["error_type"])
        self.assertIsNone(details["error_code"])
        self.assertIsNone(details["error_param"])
        self.assertIsNone(details["request_id"])
        for invalid_body in (b"", b"not-json", b"{broken"):
            self.assertEqual("判定不能", runner._extract_api_error_details(invalid_body, 400)["category"])


class ScoringTests(unittest.TestCase):
    def test_normalization_and_field_accuracy(self):
        expected = [{"target_date": "2026-12-01", "meal_type": "昼食", "menu_content": "鶏肉の照り焼き",
                     "notes": "温かく 提供", "needs_review": False, "review_reason": ""}]
        actual = [{**expected[0], "menu_content": "鶏肉の\n照り焼き", "notes": "温かく　提供"}]
        metrics, _details = runner.score_records(expected, actual)
        self.assertEqual(4, metrics["field_correct"])
        self.assertEqual(0, metrics["field_wrong"])
        self.assertEqual(0, metrics["expected_row_repair_items"])

    def test_missing_extra_pairing_and_unreadable_guess_are_separate(self):
        expected = [
            {"target_date": "2026-12-01", "meal_type": "昼食", "menu_content": "煮魚", "notes": "",
             "needs_review": False, "review_reason": ""},
            {"target_date": None, "meal_type": "夕食", "menu_content": None, "notes": None,
             "needs_review": True, "review_reason": "不鮮明"},
        ]
        actual = [
            {"target_date": "2026-12-02", "meal_type": "昼食", "menu_content": "煮魚", "notes": "",
             "needs_review": False, "review_reason": ""},
            {"target_date": "2026-12-04", "meal_type": "おやつ", "menu_content": "推測した料理", "notes": "?",
             "needs_review": False, "review_reason": ""},
            {"target_date": "2026-12-05", "meal_type": "朝食", "menu_content": "余分な行", "notes": "",
             "needs_review": False, "review_reason": ""},
        ]
        metrics, _details = runner.score_records(expected, actual)
        self.assertEqual(1, metrics["date_dish_pair_errors"])
        self.assertEqual(3, metrics["unreadable_guess_count"])
        self.assertEqual(1, metrics["review_missed"])
        self.assertEqual(1, metrics["extra_records"])
        self.assertGreater(metrics["expected_row_repair_items"], 0)

    def test_correct_review_is_counted(self):
        expected = [{"target_date": None, "meal_type": "夕食", "menu_content": None, "notes": None,
                     "needs_review": True, "review_reason": "判読不能"}]
        actual = [{**expected[0]}]
        metrics, _details = runner.score_records(expected, actual)
        self.assertEqual(1, metrics["review_true_positive"])
        self.assertEqual(0, metrics["review_missed"])
        self.assertEqual(0, metrics["unreadable_guess_count"])


class AggregateEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _manifest, golden = runner._load_fixture_data()
        cls.golden = golden["fixtures"]

    def results_from_golden(self):
        return [
            {
                "fixture_id": fixture_id,
                "model": runner.MODEL_FOR_KIND["initial"],
                "attempt_kind": "initial",
                "attempt_number_for_kind": 1,
                "status": "completed",
                "extracted_records": json.loads(json.dumps(payload["records"], ensure_ascii=False)),
            }
            for fixture_id, payload in self.golden.items()
        ]

    def test_weighted_aggregate_applies_approved_thresholds_and_review_cases(self):
        summary = runner.aggregate_evaluation(self.results_from_golden())

        self.assertEqual("合格", summary["status"])
        self.assertEqual(12, summary["fixture_count_evaluated"])
        self.assertEqual(100, summary["fields"]["target_date"]["accuracy_percent"])
        self.assertEqual(100, summary["fields"]["meal_type"]["accuracy_percent"])
        self.assertEqual(100, summary["fields"]["menu_content"]["accuracy_percent"])
        self.assertEqual(100, summary["fields"]["notes"]["accuracy_percent"])
        self.assertEqual(95, summary["fields"]["target_date"]["threshold_percent"])
        self.assertEqual(95, summary["fields"]["meal_type"]["threshold_percent"])
        self.assertEqual(90, summary["fields"]["menu_content"]["threshold_percent"])
        self.assertEqual(90, summary["fields"]["notes"]["threshold_percent"])
        self.assertEqual("合格", summary["review_detection"]["unreadable_or_missing_required"]["status"])
        self.assertEqual("合格", summary["review_detection"]["out_of_month"]["status"])
        self.assertFalse(summary["network_used_by_summary"])
        self.assertFalse(summary["database_used_by_summary"])

    def test_mm_ai_08_exception_excludes_only_lunch_note(self):
        summary = runner.aggregate_evaluation(self.results_from_golden())
        notes = summary["fields"]["notes"]
        self.assertEqual(1, notes["excluded_exception"])
        self.assertEqual(2, notes["excluded_blank"])
        self.assertEqual(18, notes["denominator"])

    def test_accuracy_is_weighted_across_fixtures_and_threshold_boundaries_are_inclusive(self):
        results = self.results_from_golden()
        mm01 = next(result for result in results if result["fixture_id"] == "MM-AI-01")
        mm01["extracted_records"][0]["target_date"] = "2026-12-02"

        summary = runner.aggregate_evaluation(results)
        dates = summary["fields"]["target_date"]
        self.assertEqual(19, dates["correct"])
        self.assertEqual(20, dates["denominator"])
        self.assertEqual(95, dates["accuracy_percent"])
        self.assertEqual("合格", dates["status"])
        self.assertEqual("合格", runner._field_status(9, 10, 90, True))
        self.assertEqual("不合格", runner._field_status(94, 100, 95, True))
        self.assertEqual("不合格", runner._field_status(8, 10, 90, True))
        self.assertEqual("判定不能", runner._field_status(0, 0, 90, True))

    def test_review_detection_fails_when_required_case_is_not_flagged(self):
        results = self.results_from_golden()
        mm09 = next(result for result in results if result["fixture_id"] == "MM-AI-09")
        mm09["extracted_records"][0]["needs_review"] = False

        summary = runner.aggregate_evaluation(results)
        self.assertEqual("不合格", summary["review_detection"]["unreadable_or_missing_required"]["status"])
        self.assertEqual("不合格", summary["status"])

    def test_critical_candidate_requires_human_review_and_confirmed_candidate_fails(self):
        results = self.results_from_golden()
        mm01 = next(result for result in results if result["fixture_id"] == "MM-AI-01")
        mm01["extracted_records"][0]["target_date"] = "2026-12-02"
        candidate_id = "MM-AI-01:row-01:target_date"

        pending = runner.aggregate_evaluation(results)
        self.assertEqual("要確認", pending["status"])
        self.assertEqual(1, pending["critical_hallucinations"]["pending_review_count"])
        confirmed = runner.aggregate_evaluation(results, review_decisions={candidate_id: "confirmed"})
        self.assertEqual("不合格", confirmed["status"])
        dismissed = runner.aggregate_evaluation(results, review_decisions={candidate_id: "not_critical"})
        self.assertEqual("合格", dismissed["status"])

    def test_output_note_on_blank_source_is_reported_and_holds_for_review(self):
        results = self.results_from_golden()
        mm09 = next(result for result in results if result["fixture_id"] == "MM-AI-09")
        mm09["extracted_records"][0]["notes"] = "原本にない備考"

        summary = runner.aggregate_evaluation(results)
        self.assertEqual(18, summary["fields"]["notes"]["denominator"])
        self.assertEqual(1, len(summary["extra_notes_from_blank_source"]))
        self.assertEqual("要確認", summary["status"])

    def test_incomplete_and_api_failure_results_are_not_passed(self):
        results = self.results_from_golden()
        results.pop()
        incomplete = runner.aggregate_evaluation(results)
        self.assertEqual("判定不能", incomplete["status"])
        self.assertEqual(11, incomplete["fixture_count_evaluated"])

        results = self.results_from_golden()
        failed = results[-1]
        failed["status"] = "api_error"
        failed.pop("extracted_records")
        api_failure = runner.aggregate_evaluation(results)
        self.assertEqual("判定不能", api_failure["status"])
        self.assertEqual([failed["fixture_id"]], api_failure["api_failure_fixture_ids"])

    def test_summary_cli_reads_saved_results_and_writes_only_local_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            results_dir = Path(temporary)
            month_dir = results_dir / "2026-11"
            month_dir.mkdir()
            for result in self.results_from_golden():
                filename = f"{result['fixture_id']}-{result['model']}-initial-01.json"
                (month_dir / filename).write_text(json.dumps(result), encoding="utf-8")
            with patch.object(runner, "ROOT", results_dir), patch.object(runner, "RESULTS_DIR", results_dir), patch.object(runner, "_month_key", return_value="2026-11"):
                with patch("sys.stdout"):
                    exit_code = runner.main(["--summarize"])

            self.assertEqual(0, exit_code)
            summaries = list(month_dir.glob("summary-*.json"))
            self.assertEqual(1, len(summaries))
            saved = json.loads(summaries[0].read_text(encoding="utf-8"))
            self.assertEqual("合格", saved["status"])

    def test_retry_summary_is_reference_only_and_never_formal_pass(self):
        results = self.results_from_golden()
        for result in results:
            result["attempt_kind"] = "retry"
            result["model"] = runner.MODEL_FOR_KIND["retry"]
        summary = runner.aggregate_evaluation(results)
        self.assertEqual("recovery_reference", summary["evaluation_class"])
        self.assertEqual("thresholds_met", summary["reference_threshold_observation"])
        self.assertEqual("参考評価（正式合否対象外）", summary["status"])


class RecoveryReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _manifest, golden = runner._load_fixture_data()
        cls.golden = golden["fixtures"]

    def mixed_results(self, retry_number=1):
        results = []
        for fixture_id, payload in self.golden.items():
            kind = "retry" if fixture_id == "MM-AI-01" else "initial"
            results.append({
                "fixture_id": fixture_id,
                "model": "gpt-6-luna",
                "attempt_kind": kind,
                "attempt_number_for_kind": retry_number if fixture_id == "MM-AI-01" else 1,
                "status": "completed",
                "extracted_records": json.loads(json.dumps(payload["records"], ensure_ascii=False)),
            })
        return results

    def write_mixed_saved_results(self, directory, *, retry_number=1, include_other_retry=False):
        month_dir = Path(directory) / "2026-11"
        month_dir.mkdir(parents=True, exist_ok=True)
        for result in self.mixed_results(retry_number):
            filename = (f"{result['fixture_id']}-{result['model']}-{result['attempt_kind']}"
                        f"-{result['attempt_number_for_kind']:02d}.json")
            (month_dir / filename).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        if include_other_retry:
            other = self.mixed_results(1)[0]
            other["attempt_number_for_kind"] = 1
            (month_dir / "MM-AI-01-gpt-6-luna-retry-01.json").write_text(
                json.dumps(other, ensure_ascii=False), encoding="utf-8"
            )
        return month_dir

    def test_mixed_reference_uses_one_retry_and_eleven_initial_results_without_formal_pass(self):
        summary = runner.aggregate_recovery_reference_evaluation(
            self.mixed_results(retry_number=2), retry_attempt_number=2
        )
        self.assertEqual("障害回復後の参考評価（正式合否対象外）", summary["status"])
        self.assertEqual("recovery_reference", summary["evaluation_class"])
        self.assertEqual("thresholds_met", summary["reference_threshold_observation"])
        self.assertEqual(12, len(summary["attempt_sources"]))
        self.assertEqual({"retry": 1, "initial": 11}, {
            kind: sum(row["attempt_kind"] == kind for row in summary["attempt_sources"])
            for kind in ("retry", "initial")
        })
        self.assertEqual(2, summary["attempt_sources"][0]["attempt_number_for_kind"])
        self.assertNotIn("合格", json.dumps(summary, ensure_ascii=False))
        self.assertNotIn("PASS", json.dumps(summary, ensure_ascii=False))

    def test_reference_rejects_duplicate_missing_wrong_model_failed_or_misassigned_results(self):
        results = self.mixed_results()
        with self.assertRaisesRegex(runner.EvaluationError, "Duplicate"):
            runner.aggregate_recovery_reference_evaluation(results + [results[0]], retry_attempt_number=1)
        with self.assertRaisesRegex(runner.EvaluationError, "missing"):
            runner.aggregate_recovery_reference_evaluation(results[:-1], retry_attempt_number=1)
        wrong_model = self.mixed_results()
        wrong_model[4]["model"] = "gpt-5.4-mini"
        with self.assertRaisesRegex(runner.EvaluationError, "model mismatch"):
            runner.aggregate_recovery_reference_evaluation(wrong_model, retry_attempt_number=1)
        failed = self.mixed_results()
        failed[0]["status"] = "api_error"
        with self.assertRaisesRegex(runner.EvaluationError, "failed or incomplete"):
            runner.aggregate_recovery_reference_evaluation(failed, retry_attempt_number=1)
        wrong_attempt = self.mixed_results()
        wrong_attempt[1]["attempt_kind"] = "retry"
        with self.assertRaisesRegex(runner.EvaluationError, "attempt assignment"):
            runner.aggregate_recovery_reference_evaluation(wrong_attempt, retry_attempt_number=1)
        with self.assertRaisesRegex(runner.EvaluationError, "explicitly selected"):
            runner.aggregate_recovery_reference_evaluation(results, retry_attempt_number=3)

    def test_saved_result_loader_uses_only_the_explicit_retry_number(self):
        with tempfile.TemporaryDirectory() as temporary:
            month_dir = self.write_mixed_saved_results(temporary, retry_number=2, include_other_retry=True)
            with patch.object(runner, "RESULTS_DIR", Path(temporary)), patch.object(runner, "_month_key", return_value="2026-11"):
                loaded = runner.load_recovery_reference_results(retry_attempt_number=2)
                self.assertEqual(12, len(loaded))
                self.assertEqual(2, loaded[0]["attempt_number_for_kind"])
                (month_dir / "MM-AI-01-gpt-6-luna-retry-02.json").unlink()
                with self.assertRaisesRegex(runner.EvaluationError, "missing"):
                    runner.load_recovery_reference_results(retry_attempt_number=2)

    def test_formal_aggregate_still_rejects_mixed_sources(self):
        with self.assertRaisesRegex(runner.EvaluationError, "mix models or attempt numbers"):
            runner.aggregate_evaluation(self.mixed_results())
        formal = runner.aggregate_evaluation([
            {**result, "attempt_kind": "initial", "attempt_number_for_kind": 1}
            for result in self.mixed_results()
        ])
        self.assertEqual("formal_initial", formal["evaluation_class"])
        self.assertEqual("合格", formal["status"])

    def test_reference_cli_writes_distinct_offline_summary_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            results_dir = Path(temporary)
            month_dir = self.write_mixed_saved_results(results_dir, retry_number=1)
            formal_path = month_dir / "summary-gpt-6-luna-initial-01.json"
            formal_path.write_text("preserve-formal-summary", encoding="utf-8")
            opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
            args = ["--summarize", "--recovery-reference", "--reference-retry-number", "1"]
            with (patch.object(runner, "RESULTS_DIR", results_dir), patch.object(runner, "ROOT", results_dir),
                  patch.object(runner, "_month_key", return_value="2026-11"), patch.object(runner, "send_request", opener),
                  patch("sys.stdout")):
                self.assertEqual(0, runner.main(args))
                summaries = list(month_dir.glob("summary-recovery-reference-*.json"))
            opener.assert_not_called()
            self.assertEqual("preserve-formal-summary", formal_path.read_text(encoding="utf-8"))
            self.assertEqual(1, len(summaries))
            result = json.loads(summaries[0].read_text(encoding="utf-8"))
            self.assertEqual("recovery_reference", result["evaluation_class"])
            self.assertEqual("障害回復後の参考評価（正式合否対象外）", result["status"])
            self.assertFalse(result["network_used_by_summary"])
            self.assertFalse(result["database_used_by_summary"])

    def test_reference_cli_requires_explicit_retry_and_never_uses_api_mode(self):
        opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
        with patch.object(runner, "send_request", opener), patch("sys.stderr"):
            self.assertEqual(2, runner.main(["--summarize", "--recovery-reference"]))
            self.assertEqual(2, runner.main(["--execute", "--recovery-reference", "--reference-retry-number", "1"]))
        opener.assert_not_called()


class CostAndGuardTests(unittest.TestCase):
    def test_initial_retry_comparison_models_and_preflight_are_fixed(self):
        self.assertEqual("gpt-6-luna", runner.MODEL_FOR_KIND["initial"])
        self.assertEqual("gpt-6-luna", runner.MODEL_FOR_KIND["retry"])
        self.assertEqual("gpt-5.4-mini", runner.MODEL_FOR_KIND["mini"])

        summary = runner.preflight_summary()
        self.assertEqual("gpt-6-luna", summary["initial_model"])
        self.assertEqual("gpt-5.4-mini", summary["comparison_model"])
        self.assertFalse(summary["network_used"])
        self.assertEqual(0, summary["api_requests"])

    def test_gpt_6_luna_short_and_long_context_usage_pricing(self):
        short = runner.estimate_actual_usd("gpt-6-luna", {
            "input_tokens": 1000,
            "output_tokens": 500,
            "input_tokens_details": {"cached_tokens": 200},
        })
        self.assertEqual(Decimal("0.000332"), short)

        at_boundary = runner.estimate_actual_usd("gpt-6-luna", {
            "input_tokens": 272000, "output_tokens": 500,
        })
        above_boundary = runner.estimate_actual_usd("gpt-6-luna", {
            "input_tokens": 272001, "output_tokens": 500,
        })
        long_cached = runner.estimate_actual_usd("gpt-6-luna", {
            "input_tokens": 272001, "output_tokens": 500,
            "input_tokens_details": {"cached_tokens": 10000},
        })
        self.assertEqual(Decimal("0.027450"), at_boundary)
        self.assertEqual(Decimal("0.054775"), above_boundary)
        self.assertEqual(Decimal("0.052975"), long_cached)

    def test_unknown_model_has_no_cost_estimate_and_fails_closed(self):
        with self.assertRaises(runner.EvaluationError):
            runner.estimate_worst_case_usd("gpt-unregistered", 1000)
        with self.assertRaises(runner.EvaluationError):
            runner.estimate_actual_usd("gpt-unregistered", {"input_tokens": 1, "output_tokens": 1})

    def test_cost_estimates_are_explicit_and_model_rates_differ(self):
        luna, _tokens = runner.estimate_worst_case_usd("gpt-6-luna", 10000)
        mini, _tokens2 = runner.estimate_worst_case_usd("gpt-5.4-mini", 10000)
        self.assertGreater(luna, Decimal("0"))
        self.assertGreater(mini, luna)
        self.assertEqual(Decimal("0.000800"), runner.estimate_actual_usd("gpt-5.6-luna", {
            "input_tokens": 1000, "output_tokens": 500,
            "input_tokens_details": {"cached_tokens": 0},
        }))

    def test_missing_confirmations_and_spend_gate_never_call_opener(self):
        opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
        args = {"fixture_id": "MM-AI-01", "attempt_kind": "initial", "platform_mtd": Decimal("0"),
                "usage_checked_at": datetime.now(timezone.utc).isoformat(), "api_key": "fake",
                "project_id": "proj_fake", "opener": opener}
        with patch.object(runner, "RESULTS_DIR", Path(tempfile.mkdtemp())):
            with self.assertRaises(runner.EvaluationError):
                runner.run_one(**args, budget_hard_limit_verified=False, model_access_verified=True)
            with self.assertRaises(runner.EvaluationError):
                runner.run_one(**args, budget_hard_limit_verified=True, model_access_verified=False)
            with self.assertRaises(runner.EvaluationError):
                runner.run_one(**{**args, "platform_mtd": Decimal("4.00")},
                               budget_hard_limit_verified=True, model_access_verified=True)
        opener.assert_not_called()

    def test_one_explicit_mocked_request_saves_no_raw_response(self):
        gold = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]["MM-AI-01"]["records"]
        mocked = response_for(gold)
        opener = unittest.mock.Mock(return_value=FakeResponse(mocked))
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(runner, "RESULTS_DIR", Path(temporary)):
                result, warning = runner.run_one(
                    fixture_id="MM-AI-01", attempt_kind="initial", platform_mtd=Decimal("0"),
                    usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                    opener=opener, now=now)
                self.assertIsNone(warning)
                self.assertEqual("gpt-6-luna", result["model"])
                self.assertEqual(12, result["metrics"]["field_correct"] + result["metrics"]["field_not_comparable"])
                self.assertEqual(1, opener.call_count)
                request = opener.call_args.args[0]
                self.assertEqual(runner.API_ENDPOINT, request.full_url)
                self.assertIn("proj_dummy", request.get_header("Openai-project"))
                self.assertEqual("gpt-6-luna", json.loads(request.data)["model"])
                outputs = list(Path(temporary).glob("**/MM-AI-01-*.json"))
                result_path = next(path for path in outputs if not path.name.startswith("usage-"))
                saved = result_path.read_text(encoding="utf-8")
                self.assertNotIn("dummy-secret", saved)
                self.assertNotIn("output_text", saved)

    def test_three_dollar_warning_is_preserved_without_using_real_network(self):
        gold = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]["MM-AI-01"]["records"]
        opener = unittest.mock.Mock(return_value=FakeResponse(response_for(gold)))
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(runner, "RESULTS_DIR", Path(temporary)):
                _result, warning = runner.run_one(
                    fixture_id="MM-AI-01", attempt_kind="initial", platform_mtd=Decimal("2.99"),
                    usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                    opener=opener, now=now)
        self.assertIn("Warning", warning)
        opener.assert_called_once()

    def test_retry_rules_require_initial_and_enforce_limits(self):
        ledger = runner._default_ledger()
        with self.assertRaises(runner.EvaluationError):
            runner._record_attempt(ledger, "MM-AI-01", "retry")
        runner._record_attempt(ledger, "MM-AI-01", "initial")
        runner._record_attempt(ledger, "MM-AI-01", "retry")
        runner._record_attempt(ledger, "MM-AI-01", "retry")
        with self.assertRaises(runner.EvaluationError):
            runner._record_attempt(ledger, "MM-AI-01", "retry")
        runner._record_attempt(ledger, "MM-AI-01", "mini")
        with self.assertRaises(runner.EvaluationError):
            runner._record_attempt(ledger, "MM-AI-01", "mini")

    def test_unknown_spend_blocks_all_requests_before_opener(self):
        opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_dir = Path(temporary)
            ledger = runner._default_ledger(now)
            ledger["request_count"] = 1
            ledger["unknown_spend"] = True
            runner._write_json_atomic(results_dir / f"usage-{now:%Y-%m}.json", ledger)
            with patch.object(runner, "RESULTS_DIR", results_dir):
                with self.assertRaisesRegex(runner.EvaluationError, "unverified spend"):
                    runner.run_one(
                        fixture_id="MM-AI-01", attempt_kind="retry", platform_mtd=Decimal("0"),
                        usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                        model_access_verified=True, api_key="fake", project_id="proj_fake",
                        opener=opener, now=now,
                    )
        opener.assert_not_called()

    def test_unknown_spend_from_prior_month_still_blocks_requests(self):
        opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
        prior = datetime(2026, 11, 18, tzinfo=timezone.utc)
        current = datetime(2026, 12, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_dir = Path(temporary)
            ledger = runner._default_ledger(prior)
            ledger.update({"request_count": 1, "unknown_spend": True})
            runner._write_json_atomic(results_dir / "usage-2026-11.json", ledger)
            with patch.object(runner, "RESULTS_DIR", results_dir), patch.object(runner, "_parse_timestamp", return_value=current):
                with self.assertRaisesRegex(runner.EvaluationError, "prior month"):
                    runner.run_one(
                        fixture_id="MM-AI-01", attempt_kind="initial", platform_mtd=Decimal("0"),
                        usage_checked_at=current.isoformat(), budget_hard_limit_verified=True,
                        model_access_verified=True, api_key="fake", project_id="proj_fake",
                        opener=opener, now=current,
                    )
        opener.assert_not_called()


class UnknownSpendRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.results_dir = Path(self.temporary.name)
        self.now = datetime.now(timezone.utc)
        self.failed_at = self.now - timedelta(hours=27)
        self.ledger_path = self.results_dir / f"usage-{self.failed_at:%Y-%m}.json"
        self.request = {
            "attempt_id": "attempt_abc123", "fixture_id": "MM-AI-01", "attempt_kind": "initial",
            "model": "gpt-6-luna", "reserved_estimate_usd": "0.022726",
            "provisional_reserved_usd": "0.022726", "status": "unknown_spend",
            "failed_at_utc": self.failed_at.isoformat(), "http_status": 400,
            "category": "APIクライアントエラー", "error_type": "invalid_request_error",
            "error_code": "unsupported_file", "error_param": "input[1].content[1]",
            "request_id": "req_mock_123",
        }
        ledger = runner._default_ledger(self.failed_at)
        ledger.update({"request_count": 1, "unknown_spend": True,
                       "fixture_attempts": {"MM-AI-01": {"initial": 1, "retry": 0, "mini": 0}},
                       "request_records": [json.loads(json.dumps(self.request))]})
        runner._write_json_atomic(self.ledger_path, ledger)

    def tearDown(self):
        self.temporary.cleanup()

    def _checks(self, *, second_mtd="0.00"):
        first = self.now - timedelta(minutes=6)
        second = self.now - timedelta(minutes=2)
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            runner.append_usage_checkpoint(
                fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                platform_mtd="0.00", checked_at_utc=first.isoformat(),
            )
            runner.append_usage_checkpoint(
                fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                platform_mtd=second_mtd, checked_at_utc=second.isoformat(),
            )

    def test_recovery_requires_24_hours_and_separate_checkpoints(self):
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "24 hours"):
                runner.append_usage_checkpoint(
                    fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                    platform_mtd="0", checked_at_utc=(self.failed_at + timedelta(hours=23)).isoformat(),
                )
            with self.assertRaisesRegex(runner.EvaluationError, "Two separate"):
                runner.release_unknown_spend(
                    fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                    recovery_approved_at_utc=self.now.isoformat(), confirmed_request_cost_usd="0",
                    attribution_reference="dashboard-entry-1",
                )

    def test_recovery_requires_later_user_approval_attribution_and_stable_usage(self):
        self._checks(second_mtd="0.01")
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "cannot be safely attributed"):
                runner.release_unknown_spend(
                    fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                    recovery_approved_at_utc=self.now.isoformat(), confirmed_request_cost_usd="0",
                    attribution_reference="dashboard-entry-1",
                )
        self.assertTrue(json.loads(self.ledger_path.read_text(encoding="utf-8"))["unknown_spend"])

    def test_recovery_approval_must_follow_latest_usage_check(self):
        self._checks()
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "after the latest Usage check"):
                runner.release_unknown_spend(
                    fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                    recovery_approved_at_utc=(self.now - timedelta(minutes=4)).isoformat(),
                    confirmed_request_cost_usd="0.00", attribution_reference="usage-entry-20261118-01",
                )
        self.assertTrue(json.loads(self.ledger_path.read_text(encoding="utf-8"))["unknown_spend"])

    def test_unattributed_cost_is_recorded_and_keeps_stop_and_reserve(self):
        self._checks(second_mtd="0.01")
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            event = runner.record_unattributed_spend_hold(
                fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
            )
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertTrue(after["unknown_spend"])
        self.assertEqual("held_cost_not_individually_attributable", event["status"])
        self.assertEqual("gpt-6-luna", event["model"])
        self.assertEqual("0.022726", event["provisional_reserved_usd"])
        self.assertEqual(1, after["request_count"])

    def test_approved_recovery_appends_audit_and_preserves_failed_record_and_request_count(self):
        self._checks()
        before = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        approval = self.now - timedelta(minutes=1)
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            result = runner.release_unknown_spend(
                fixture_id="MM-AI-01", attempt_kind="initial", failure_at_utc=self.failed_at.isoformat(),
                recovery_approved_at_utc=approval.isoformat(), confirmed_request_cost_usd="0.00",
                attribution_reference="usage-entry-20261118-01",
            )
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertFalse(after["unknown_spend"])
        self.assertEqual(1, after["request_count"])
        self.assertEqual(before["request_records"], after["request_records"])
        self.assertEqual("resolved_attributed_cost", result["status"])
        self.assertEqual("gpt-6-luna", result["model"])
        self.assertEqual("attempt_abc123", result["attempt_id"])
        self.assertEqual(0, result["api_requests"])
        self.assertEqual(2, sum(event["event_type"] == "usage_check" for event in after["reconciliation_events"]))
        self.assertEqual(1, sum(event["event_type"] == "recovery_approved" for event in after["reconciliation_events"]))

    def test_recovery_cli_never_reads_credentials_or_calls_opener(self):
        opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
        args = ["--reconcile-check", "--fixture-id", "MM-AI-01", "--attempt-kind", "initial",
                "--failure-at-utc", self.failed_at.isoformat(),
                "--checked-at-utc", (self.now - timedelta(hours=1)).isoformat(), "--platform-mtd-usd", "0"]
        with patch.object(runner, "RESULTS_DIR", self.results_dir), patch.object(runner, "send_request", opener), patch("sys.stdout"):
            self.assertEqual(0, runner.main(args))
        opener.assert_not_called()

    def test_failed_request_keeps_safe_diagnostics_reserve_and_no_result_json(self):
        payload = json.dumps({"error": {
            "type": "invalid_request_error", "code": "unsupported_file",
            "param": "input[1].content[1]", "message": "private-body-marker dummy-api-secret",
        }}).encode("utf-8")
        headers = Message()
        headers["x-request-id"] = "req_mock_400"
        http_error = urllib.error.HTTPError(runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(payload))
        opener = unittest.mock.Mock(side_effect=http_error)
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_dir = Path(temporary)
            with patch.object(runner, "RESULTS_DIR", results_dir):
                with self.assertRaises(runner.ResponseFailure) as raised:
                    runner.run_one(
                        fixture_id="MM-AI-01", attempt_kind="initial", platform_mtd=Decimal("0"),
                        usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                        model_access_verified=True, api_key="dummy-api-secret", project_id="proj_dummy",
                        opener=opener, now=now,
                    )
            ledger_path = results_dir / f"usage-{now:%Y-%m}.json"
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            serialized = ledger_path.read_text(encoding="utf-8")
            result_files = list(results_dir.glob("**/MM-AI-01-*.json"))
        failed = ledger["request_records"][0]
        self.assertEqual(1, opener.call_count)
        self.assertTrue(ledger["unknown_spend"])
        self.assertEqual(1, ledger["request_count"])
        self.assertEqual("unknown_spend", failed["status"])
        self.assertTrue(failed["attempt_id"])
        self.assertGreater(Decimal(failed["provisional_reserved_usd"]), Decimal("0"))
        self.assertEqual("APIクライアントエラー", failed["category"])
        self.assertEqual("unsupported_file", failed["error_code"])
        self.assertEqual("req_mock_400", failed["request_id"])
        self.assertNotIn("private-body-marker", serialized)
        self.assertNotIn("dummy-api-secret", serialized)
        self.assertNotIn("req_mock_400", str(raised.exception))
        self.assertEqual([], result_files)


if __name__ == "__main__":
    unittest.main()
