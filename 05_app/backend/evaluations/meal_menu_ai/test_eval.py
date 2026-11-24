"""Offline unit tests for the isolated meal-menu reader evaluation."""

from __future__ import annotations

import json
import contextlib
import io
import os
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
        headers["Content-Type"] = "application/json; charset=utf-8"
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
        diagnostics = failure.safe_diagnostics()
        self.assertEqual(400, diagnostics["http_status"])
        self.assertEqual("json", diagnostics["response_content_type"])
        self.assertEqual("error_object", diagnostics["response_error_structure"])
        self.assertTrue(diagnostics["request_id_present"])
        self.assertTrue(diagnostics["request_id_valid"])
        self.assertNotIn("private-body", str(failure))
        self.assertNotIn("secret-marker", str(failure))

    def test_http_error_classifies_html_empty_text_invalid_json_and_invalid_utf8(self):
        cases = (
            (b"<html>private response</html>", "text/html; charset=utf-8", "html", "success", "failed", "not_json"),
            (b"", None, "missing", "success", "failed", "not_json"),
            (b"plain private text", "text/plain", "text", "success", "failed", "not_json"),
            (b"{broken", "application/json", "json", "success", "failed", "not_json"),
            (b"\xff\xfe", "application/json", "json", "failed", "not_attempted", "not_json"),
        )
        for body, content_type, ct_result, utf8_result, json_result, structure_result in cases:
            with self.subTest(content_type=ct_result, body_state=bool(body)):
                headers = Message()
                if content_type is not None:
                    headers["Content-Type"] = content_type
                error = urllib.error.HTTPError(runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(body))
                with self.assertRaises(runner.ResponseFailure) as raised:
                    runner.send_request({}, api_key="dummy-key", project_id="dummy-project",
                                        opener=lambda *_a, **_k: (_ for _ in ()).throw(error))
                diagnostics = raised.exception.safe_diagnostics()
                self.assertEqual(400, diagnostics["http_status"])
                self.assertEqual(ct_result, diagnostics["response_content_type"])
                self.assertEqual("empty" if not body else "non_empty", diagnostics["response_body_state"])
                self.assertEqual(utf8_result, diagnostics["response_utf8_decode"])
                self.assertEqual(json_result, diagnostics["response_json_parse"])
                self.assertEqual(structure_result, diagnostics["response_error_structure"])
                self.assertFalse(diagnostics["request_id_present"])
                self.assertFalse(diagnostics["request_id_valid"])
                self.assertEqual("判定不能", diagnostics["category"])

    def test_http_error_classifies_other_json_and_invalid_request_id(self):
        body = json.dumps({"message": "private marker"}).encode("utf-8")
        headers = Message()
        headers["Content-Type"] = "application/problem+json"
        headers["x-request-id"] = "request id contains spaces"
        error = urllib.error.HTTPError(runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(body))
        with self.assertRaises(runner.ResponseFailure) as raised:
            runner.send_request({}, api_key="dummy-key", project_id="dummy-project",
                                opener=lambda *_a, **_k: (_ for _ in ()).throw(error))
        diagnostic = raised.exception.safe_diagnostics()
        self.assertEqual("json", diagnostic["response_content_type"])
        self.assertEqual("success", diagnostic["response_json_parse"])
        self.assertEqual("other_json", diagnostic["response_error_structure"])
        self.assertTrue(diagnostic["request_id_present"])
        self.assertFalse(diagnostic["request_id_valid"])
        self.assertIsNone(diagnostic["request_id"])
        self.assertEqual("判定不能", diagnostic["category"])

    def test_http_error_caps_body_observation_without_saving_body(self):
        secret = b"body-secret-marker"
        body = b'{"error":{"type":"invalid_request_error","code":"bad_request"}}' + b" " * 8500 + secret
        headers = Message()
        headers["Content-Type"] = "application/json"
        error = urllib.error.HTTPError(runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(body))
        with self.assertRaises(runner.ResponseFailure) as raised:
            runner.send_request({}, api_key="dummy-key", project_id="dummy-project",
                                opener=lambda *_a, **_k: (_ for _ in ()).throw(error))
        diagnostic = raised.exception.safe_diagnostics()
        self.assertEqual(runner.MAX_ERROR_BODY_BYTES + 1, diagnostic["response_body_bytes_observed"])
        self.assertTrue(diagnostic["response_body_size_capped"])
        self.assertEqual("not_attempted", diagnostic["response_json_parse"])
        self.assertEqual("not_json", diagnostic["response_error_structure"])
        self.assertNotIn(secret.decode(), str(raised.exception))

    def test_http_error_console_rendering_contains_only_safe_diagnostics(self):
        secret = "console-secret-marker"
        failure = runner.ResponseFailure(
            400, category="判定不能", error_code="bad_request",
            diagnostics={"response_content_type": "html", "response_body_bytes_observed": 24,
                         "response_body_size_capped": False, "response_body_state": "non_empty",
                         "response_utf8_decode": "success", "response_json_parse": "failed",
                         "response_error_structure": "not_json", "request_id_present": False,
                         "request_id_valid": False, "raw_body": secret, "content_type": secret},
        )
        output = io.StringIO()
        with patch.object(runner, "run_one", side_effect=failure), contextlib.redirect_stderr(output):
            self.assertEqual(2, runner.main([
                "--execute", "--fixture-id", "MM-AI-01", "--attempt-kind", "initial",
                "--platform-mtd-usd", "0", "--usage-checked-at", datetime.now(timezone.utc).isoformat(),
                "--budget-hard-limit-verified", "--model-access-verified",
            ]))
        rendered = output.getvalue()
        self.assertIn('"response_content_type": "html"', rendered)
        self.assertNotIn(secret, rendered)
        self.assertNotIn("raw_body", rendered)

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


class FormalRoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _manifest, golden = runner._load_fixture_data()
        cls.golden = golden["fixtures"]

    def results_from_golden(self, *, round_id="DEC196-R2"):
        rows = []
        for fixture_id, payload in self.golden.items():
            row = {
                "fixture_id": fixture_id,
                "model": runner.MODEL_FOR_KIND["initial"],
                "attempt_kind": "initial",
                "attempt_number_for_kind": 1,
                "status": "completed",
                "extracted_records": json.loads(json.dumps(payload["records"], ensure_ascii=False)),
            }
            if round_id is not None:
                row["round_id"] = round_id
            rows.append(row)
        return rows

    def test_round_execution_saves_separately_and_duplicate_is_rejected(self):
        now = datetime.now(timezone.utc)
        old_result = {"legacy": "preserve"}
        gold = self.golden["MM-AI-02"]["records"]
        opener = unittest.mock.Mock(return_value=FakeResponse(response_for(gold)))
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            legacy = results_root / f"{now:%Y-%m}" / "MM-AI-02-gpt-6-luna-initial-01.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text(json.dumps(old_result), encoding="utf-8")
            ledger = runner._default_ledger(now)
            ledger.update({"request_count": 3, "limited_exception_request_count": 2,
                           "estimated_usd": "0.100000", "estimated_since_dashboard_check_usd": "0.100000"})
            runner._write_json_atomic(results_root / f"usage-{now:%Y-%m}.json", ledger)
            with patch.object(runner, "RESULTS_DIR", results_root):
                result, _warning = runner.run_one(
                    fixture_id="MM-AI-02", attempt_kind="initial", round_id="DEC196-R2",
                    platform_mtd=Decimal("0"), usage_checked_at=now.isoformat(),
                    budget_hard_limit_verified=True, model_access_verified=True,
                    api_key="dummy", project_id="project-dummy", opener=opener, now=now,
                )
                self.assertEqual("DEC196-R2", result["round_id"])
                saved = results_root / "rounds" / "DEC196-R2" / "results" / "MM-AI-02-gpt-6-luna-initial-01.json"
                self.assertTrue(saved.is_file())
                self.assertEqual(old_result, json.loads(legacy.read_text(encoding="utf-8")))
                round_meta = json.loads((saved.parents[1] / "round.json").read_text(encoding="utf-8"))
                self.assertEqual("DEC196-R2", round_meta["round_id"])
                self.assertTrue(round_meta["manifest_sha256"])
                saved_ledger = json.loads((results_root / f"usage-{now:%Y-%m}.json").read_text(encoding="utf-8"))
                self.assertEqual(4, saved_ledger["request_count"])
                self.assertEqual(2, saved_ledger["limited_exception_request_count"])
                self.assertGreater(Decimal(saved_ledger["estimated_usd"]), Decimal("0.100000"))
                with self.assertRaisesRegex(runner.EvaluationError, "already has an initial"):
                    runner.run_one(
                        fixture_id="MM-AI-02", attempt_kind="initial", round_id="DEC196-R2",
                        platform_mtd=Decimal("0"), usage_checked_at=now.isoformat(),
                        budget_hard_limit_verified=True, model_access_verified=True,
                        api_key="dummy", project_id="project-dummy", opener=opener, now=now,
                    )
        self.assertEqual(1, opener.call_count)

    def test_round_summary_saves_only_final_complete_round_and_never_overwrites(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            with patch.object(runner, "RESULTS_DIR", results_root):
                round_dir = runner._ensure_round_metadata("DEC196-R2", "gpt-6-luna", now=now)
                results_dir = round_dir / "results"
                results_dir.mkdir()
                for row in self.results_from_golden():
                    path = results_dir / f"{row['fixture_id']}-gpt-6-luna-initial-01.json"
                    path.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
                legacy_summary = results_root / f"{now:%Y-%m}" / "summary-gpt-6-luna-initial-01.json"
                legacy_summary.parent.mkdir()
                legacy_summary.write_text("legacy", encoding="utf-8")
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(0, runner.main(["--summarize", "--round-id", "DEC196-R2"]))
                final_summary = round_dir / "summary-gpt-6-luna-initial-01.json"
                saved = json.loads(final_summary.read_text(encoding="utf-8"))
                self.assertEqual("DEC196-R2", saved["round_id"])
                self.assertEqual("legacy", legacy_summary.read_text(encoding="utf-8"))
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(2, runner.main(["--summarize", "--round-id", "DEC196-R2"]))

    def test_round_summary_does_not_persist_pending_human_critical_review(self):
        now = datetime.now(timezone.utc)
        rows = self.results_from_golden()
        rows[0]["extracted_records"][0]["target_date"] = "2026-12-31"
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            with patch.object(runner, "RESULTS_DIR", results_root):
                round_dir = runner._ensure_round_metadata("DEC196-R2", "gpt-6-luna", now=now)
                results_dir = round_dir / "results"
                results_dir.mkdir()
                for row in rows:
                    (results_dir / f"{row['fixture_id']}-gpt-6-luna-initial-01.json").write_text(
                        json.dumps(row, ensure_ascii=False), encoding="utf-8"
                    )
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(0, runner.main(["--summarize", "--round-id", "DEC196-R2"]))
                displayed = json.loads(output.getvalue())
                self.assertEqual("要確認", displayed["status"])
                self.assertIsNone(displayed["summary_saved_to"])
                self.assertFalse((round_dir / "summary-gpt-6-luna-initial-01.json").exists())

    def test_round_metadata_and_path_are_strict_and_immutable(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(runner, "RESULTS_DIR", Path(temporary)):
                with self.assertRaises(runner.EvaluationError):
                    runner._round_directory("../escape")
                round_dir = runner._ensure_round_metadata("DEC196-R2", "gpt-6-luna", now=now)
                metadata_path = round_dir / "round.json"
                original = json.loads(metadata_path.read_text(encoding="utf-8"))
                changed = dict(original, model="other-model")
                metadata_path.write_text(json.dumps(changed), encoding="utf-8")
                with self.assertRaisesRegex(runner.EvaluationError, "conditions differ"):
                    runner._ensure_round_metadata("DEC196-R2", "gpt-6-luna", now=now)

    def test_round_aggregate_uses_existing_dec196_scoring_and_ids(self):
        rows = self.results_from_golden()
        summary = runner.aggregate_evaluation(rows, expected_round_id="DEC196-R2")
        self.assertEqual("DEC196-R2", summary["round_id"])
        self.assertEqual("formal_initial", summary["evaluation_class"])
        self.assertEqual("合格", summary["status"])
        self.assertEqual(12, summary["fixture_count_evaluated"])
        self.assertEqual(95, summary["fields"]["target_date"]["threshold_percent"])

    def test_incomplete_failed_duplicate_mixed_round_and_model_results_cannot_pass(self):
        rows = self.results_from_golden()
        self.assertEqual("判定不能", runner.aggregate_evaluation(rows[:-1], expected_round_id="DEC196-R2")["status"])
        failed = json.loads(json.dumps(rows))
        failed[0]["status"] = "unknown_spend"
        self.assertEqual("判定不能", runner.aggregate_evaluation(failed, expected_round_id="DEC196-R2")["status"])
        with self.assertRaisesRegex(runner.EvaluationError, "Duplicate"):
            runner.aggregate_evaluation(rows + [rows[0]], expected_round_id="DEC196-R2")
        mixed = json.loads(json.dumps(rows))
        mixed[0]["round_id"] = "DEC196-R1"
        with self.assertRaisesRegex(runner.EvaluationError, "mix"):
            runner.aggregate_evaluation(mixed, expected_round_id="DEC196-R2")
        wrong_model = json.loads(json.dumps(rows))
        wrong_model[0]["model"] = "other-model"
        with self.assertRaisesRegex(runner.EvaluationError, "mix models"):
            runner.aggregate_evaluation(wrong_model, expected_round_id="DEC196-R2")

    def test_round_loader_rejects_foreign_round_and_preserves_legacy_loader(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            with patch.object(runner, "RESULTS_DIR", results_root):
                round_dir = runner._ensure_round_metadata("DEC196-R2", "gpt-6-luna", now=now)
                result_dir = round_dir / "results"
                result_dir.mkdir()
                row = self.results_from_golden()[0]
                row["round_id"] = "DEC196-R1"
                (result_dir / "MM-AI-01-gpt-6-luna-initial-01.json").write_text(json.dumps(row), encoding="utf-8")
                with self.assertRaisesRegex(runner.EvaluationError, "does not belong"):
                    runner.load_saved_results(attempt_kind="initial", attempt_number=1, round_id="DEC196-R2", now=now)
                self.assertEqual([], runner.load_saved_results(attempt_kind="initial", attempt_number=1, now=now))

    def test_round_cannot_be_combined_with_recovery_reference_and_reference_logic_unchanged(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, runner.main(["--summarize", "--recovery-reference", "--reference-retry-number", "1",
                                            "--round-id", "DEC196-R2"]))
        reference = runner.aggregate_recovery_reference_evaluation(
            [dict(row, attempt_kind=("retry" if row["fixture_id"] == "MM-AI-01" else "initial"),
                  attempt_number_for_kind=(1 if row["fixture_id"] == "MM-AI-01" else 1))
             for row in self.results_from_golden(round_id=None)],
            retry_attempt_number=1,
        )
        self.assertEqual("recovery_reference", reference["evaluation_class"])
        self.assertNotIn("合格", reference["status"])

    def test_unknown_spend_blocks_round_before_opener_and_round_creation(self):
        now = datetime.now(timezone.utc)
        opener = unittest.mock.Mock(side_effect=AssertionError("network must not be called"))
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            ledger = runner._default_ledger(now)
            ledger.update({"request_count": 3, "unknown_spend": True})
            runner._write_json_atomic(results_root / f"usage-{now:%Y-%m}.json", ledger)
            with patch.object(runner, "RESULTS_DIR", results_root):
                with self.assertRaisesRegex(runner.EvaluationError, "unverified spend"):
                    runner.run_one(
                        fixture_id="MM-AI-04", attempt_kind="initial", round_id="DEC196-R2",
                        platform_mtd=Decimal("0"), usage_checked_at=now.isoformat(),
                        budget_hard_limit_verified=True, model_access_verified=True,
                        api_key="dummy", project_id="dummy", opener=opener, now=now,
                    )
            self.assertFalse((results_root / "rounds" / "DEC196-R2").exists())
        opener.assert_not_called()

    def test_dec199_r2_risk_exception_preserves_unknown_spend_and_reserve(self):
        now = datetime.now(timezone.utc)
        initial = {"fixture_id": "MM-AI-01", "attempt_kind": "initial", "model": "gpt-6-luna",
                   "reserved_estimate_usd": "0.022726", "status": "unknown_spend"}
        retry = {"fixture_id": "MM-AI-01", "attempt_kind": "retry", "model": "gpt-6-luna",
                 "reserved_estimate_usd": "0.022726", "provisional_reserved_usd": "0.022726",
                 "status": "unknown_spend", "http_status": 400, "limited_exception": True,
                 "limited_exception_sequence": 1}
        prior_success = {"fixture_id": "MM-AI-02", "attempt_kind": "initial", "model": "gpt-6-luna",
                         "reserved_estimate_usd": "0.019534", "status": "completed",
                         "limited_exception": True, "limited_exception_sequence": 2}
        ledger = runner._default_ledger(now)
        ledger.update({"request_count": 3, "limited_exception_request_count": 2, "unknown_spend": True,
                       "estimated_usd": "0.000319", "estimated_since_dashboard_check_usd": "0.000319",
                       "provisional_reserved_usd_total": "0.045452",
                       "fixture_attempts": {
                           "MM-AI-01": {"initial": 1, "retry": 1, "mini": 0},
                           "MM-AI-02": {"initial": 1, "retry": 0, "mini": 0},
                       }, "request_records": [initial, retry, prior_success]})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner._write_json_atomic(root / f"usage-{now:%Y-%m}.json", ledger)
            opener = unittest.mock.Mock(return_value=FakeResponse(response_for(self.golden["MM-AI-01"]["records"])))
            with patch.object(runner, "RESULTS_DIR", root):
                result, _warning = runner.run_one(
                    fixture_id="MM-AI-01", attempt_kind="initial", round_id="DEC196-R2",
                    r2_development_risk_exception=True, platform_mtd=Decimal("0"),
                    usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy", project_id="dummy", opener=opener, now=now,
                )
                after = json.loads((root / f"usage-{now:%Y-%m}.json").read_text(encoding="utf-8"))
            self.assertEqual("DEC196-R2", result["round_id"])
            self.assertEqual(4, after["request_count"])
            self.assertEqual(2, after["limited_exception_request_count"])
            self.assertTrue(after["unknown_spend"])
            self.assertEqual("0.045452", after["provisional_reserved_usd_total"])
            self.assertEqual([initial, retry, prior_success], after["request_records"][:3])
            self.assertEqual("DEC-199", after["request_records"][3]["development_risk_exception_decision"])
            self.assertEqual(1, opener.call_count)

    def test_dec199_batch_stops_on_first_failed_fixture(self):
        now = datetime.now(timezone.utc)
        manifest, _gold = runner._load_fixture_data()
        calls = []
        def run_mock(**kwargs):
            calls.append(kwargs["fixture_id"])
            if len(calls) == 2:
                raise runner.EvaluationError("simulated stop")
            return ({"fixture_id": kwargs["fixture_id"], "round_id": "DEC196-R2", "model": "gpt-6-luna",
                     "metrics": {}, "estimated_api_cost_usd": "0", "status": "completed"}, None)
        args = ["--execute-round", "--round-id", "DEC196-R2", "--accept-r2-unresolved-spend-risk",
                "--platform-mtd-usd", "0", "--usage-checked-at", now.isoformat(),
                "--budget-hard-limit-verified", "--model-access-verified"]
        with patch.object(runner, "_ledger_path", return_value=Path("offline-ledger.json")), \
                patch.object(runner, "_assert_no_unresolved_ledgers"), \
                patch.object(runner, "_read_ledger", return_value={"unknown_spend": True, "request_records": []}), \
                patch.object(runner, "_assert_r2_development_risk_eligible"), \
                patch.object(runner, "run_one", side_effect=run_mock), patch.dict(os.environ, {
                    "OPENAI_API_KEY": "dummy", "OPENAI_PROJECT_ID": "dummy",
                }), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, runner.main(args))
        self.assertEqual([manifest["fixtures"][0]["id"], manifest["fixtures"][1]["id"]], calls)

    def test_dec199_risk_flag_cannot_be_used_for_single_request_or_other_round(self):
        now = datetime.now(timezone.utc)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, runner.main(["--execute", "--fixture-id", "MM-AI-01", "--round-id", "DEC196-R2",
                                             "--accept-r2-unresolved-spend-risk"]))

    def test_fixture_three_attempt_cap_and_evaluation_wide_48_limit_remain_cumulative(self):
        ledger = runner._default_ledger()
        ledger["fixture_attempts"]["MM-AI-01"] = {"initial": 2, "retry": 0, "mini": 0}
        ledger["request_records"] = [
            {"fixture_id": "MM-AI-01", "model": "gpt-6-luna", "attempt_kind": "initial", "status": "completed"},
            {"fixture_id": "MM-AI-01", "model": "gpt-6-luna", "attempt_kind": "retry", "status": "unknown_spend"},
        ]
        runner._record_attempt(ledger, "MM-AI-01", "initial", round_id="DEC196-R2")
        self.assertEqual(3, ledger["fixture_attempts"]["MM-AI-01"]["initial"])
        with self.assertRaisesRegex(runner.EvaluationError, "limit of three"):
            runner._record_attempt(ledger, "MM-AI-01", "initial", round_id="DEC196-R2")
        ledger["request_count"] = runner.MAX_REQUESTS
        with self.assertRaisesRegex(runner.EvaluationError, "48-request"):
            runner._check_attempt_rules(ledger, "MM-AI-03", "initial", round_id="DEC196-R2")
        self.assertEqual(runner.MAX_REQUESTS, ledger["request_count"])

    def test_prior_month_same_fixture_attempts_are_not_reset_for_new_round(self):
        previous = datetime(2026, 11, 30, tzinfo=timezone.utc)
        current = datetime(2026, 12, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            old_ledger = runner._default_ledger(previous)
            old_ledger["fixture_attempts"]["MM-AI-01"] = {"initial": 1, "retry": 1, "mini": 0}
            old_ledger["request_records"] = [
                {"fixture_id": "MM-AI-01", "model": "gpt-6-luna", "attempt_kind": "initial"},
                {"fixture_id": "MM-AI-01", "model": "gpt-6-luna", "attempt_kind": "retry"},
                {"fixture_id": "MM-AI-02", "model": "gpt-6-luna", "attempt_kind": "initial",
                 "round_id": "DEC196-R2", "status": "completed"},
            ]
            runner._write_json_atomic(results_root / "usage-2026-11.json", old_ledger)
            current_path = results_root / "usage-2026-12.json"
            with patch.object(runner, "RESULTS_DIR", results_root):
                self.assertEqual(2, runner._historical_luna_attempt_count("MM-AI-01", current_path))
                current_ledger = runner._default_ledger(current)
                runner._record_attempt(current_ledger, "MM-AI-01", "initial",
                                       round_id="DEC196-R2", prior_luna_attempts=2)
                with self.assertRaisesRegex(runner.EvaluationError, "limit of three"):
                    runner._record_attempt(current_ledger, "MM-AI-01", "initial",
                                           round_id="DEC196-R2", prior_luna_attempts=2)
                self.assertTrue(runner._has_historical_round_attempt("DEC196-R2", "MM-AI-02", current_path))
                with self.assertRaisesRegex(runner.EvaluationError, "already has an initial"):
                    runner._record_attempt(runner._default_ledger(current), "MM-AI-02", "initial",
                                           round_id="DEC196-R2", prior_round_attempt=True)

    def test_round_loader_requires_metadata_and_rejects_unexpected_result_files(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            results_root = Path(temporary)
            round_dir = results_root / "rounds" / "DEC196-R2"
            with patch.object(runner, "RESULTS_DIR", results_root):
                runner._ensure_round_metadata("DEC196-R2", "gpt-6-luna", now=now)
            (round_dir / "results").mkdir(parents=True, exist_ok=True)
            (round_dir / "results" / "foreign.json").write_text("{}", encoding="utf-8")
            with patch.object(runner, "RESULTS_DIR", results_root):
                with self.assertRaisesRegex(runner.EvaluationError, "unexpected result file"):
                    runner.load_saved_results(attempt_kind="initial", attempt_number=1,
                                              round_id="DEC196-R2", now=now)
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


class MM_AI_02_OneShotExceptionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.results_dir = Path(self.temporary.name)
        self.now = datetime.now(timezone.utc)
        self.ledger_path = self.results_dir / f"usage-{self.now:%Y-%m}.json"
        self._write_approved_baseline()

    def tearDown(self):
        self.temporary.cleanup()

    def _write_approved_baseline(self):
        ledger = runner._default_ledger(self.now)
        ledger.update({
            "request_count": 2,
            "limited_exception_request_count": 1,
            "unknown_spend": True,
            "fixture_attempts": {"MM-AI-01": {"initial": 1, "retry": 1, "mini": 0}},
            "request_records": [
                {
                    "attempt_id": "initial_attempt_mock", "fixture_id": "MM-AI-01", "attempt_kind": "initial",
                    "model": "gpt-6-luna", "reserved_estimate_usd": "0.022726", "status": "unknown_spend",
                },
                {
                    "attempt_id": "retry_attempt_mock", "fixture_id": "MM-AI-01", "attempt_kind": "retry",
                    "model": "gpt-6-luna", "reserved_estimate_usd": "0.022726",
                    "provisional_reserved_usd": "0.022726", "status": "unknown_spend", "http_status": 400,
                    "limited_exception": True, "limited_exception_sequence": 1,
                    "response_content_type": "json", "response_json_parse": "success",
                },
            ],
            "provisional_reserved_usd_total": "0.045452",
        })
        runner._write_json_atomic(self.ledger_path, ledger)

    def _run(self, *, opener, fixture_id="MM-AI-02", attempt_kind="initial", limited_exception=True,
             one_shot=True, platform_mtd="0.00", usage_checked_at=None, budget=True, model_access=True):
        return runner.run_one(
            fixture_id=fixture_id, attempt_kind=attempt_kind, platform_mtd=Decimal(platform_mtd),
            usage_checked_at=(usage_checked_at or self.now.isoformat()), budget_hard_limit_verified=budget,
            model_access_verified=model_access, api_key="dummy-api-key", project_id="dummy-project-id",
            opener=opener, now=self.now, limited_exception=limited_exception,
            mm_ai_02_one_shot_after_failed_retry=one_shot,
        )

    def test_exact_ledger_allows_one_mm_ai_02_initial_and_preserves_history(self):
        before = json.loads(self.ledger_path.read_text(encoding="utf-8"))["request_records"]
        golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]["MM-AI-02"]["records"]
        opener = unittest.mock.Mock(return_value=FakeResponse(response_for(golden)))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            result, warning = self._run(opener=opener, platform_mtd="2.95")
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(1, opener.call_count)
        self.assertEqual("formal_initial", result["evaluation_class"])
        self.assertIsNotNone(warning, "the $3 warning remains active with prior provisional reserves")
        self.assertEqual(3, after["request_count"])
        self.assertEqual(2, after["limited_exception_request_count"])
        self.assertTrue(after["unknown_spend"])
        self.assertEqual("0.045452", after["provisional_reserved_usd_total"])
        self.assertEqual(before, after["request_records"][:2])
        self.assertEqual("completed", after["request_records"][2]["status"])
        self.assertEqual("mm_ai_02_initial_after_mm_ai_01_retry_http_400",
                         after["request_records"][2]["limited_exception_scope"])
        result_file = self.results_dir / f"{self.now:%Y-%m}" / "MM-AI-02-gpt-6-luna-initial-01.json"
        self.assertTrue(result_file.exists())

        retry_opener = unittest.mock.Mock(side_effect=AssertionError("one-shot flag must not be reusable"))
        before_repeat = self.ledger_path.read_bytes()
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "exactly the two recorded"):
                self._run(opener=retry_opener)
        retry_opener.assert_not_called()
        self.assertEqual(before_repeat, self.ledger_path.read_bytes())

    def test_http_400_failure_keeps_diagnostics_and_stops_without_followup(self):
        secret = "mock-private-response-marker"
        body = json.dumps({"error": {"type": "invalid_request_error", "code": "bad_request",
                                      "message": secret}}).encode("utf-8")
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["x-request-id"] = "req_mock_a2"
        http_error = urllib.error.HTTPError(runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(body))
        opener = unittest.mock.Mock(side_effect=http_error)
        before = json.loads(self.ledger_path.read_text(encoding="utf-8"))["request_records"]
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaises(runner.ResponseFailure) as raised:
                self._run(opener=opener)
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        serialized = self.ledger_path.read_text(encoding="utf-8")
        self.assertEqual(1, opener.call_count)
        self.assertEqual(before, after["request_records"][:2])
        self.assertEqual(3, after["request_count"])
        self.assertEqual(2, after["limited_exception_request_count"])
        self.assertTrue(after["unknown_spend"])
        self.assertEqual("error_object", after["request_records"][2]["response_error_structure"])
        self.assertNotIn(secret, serialized)
        self.assertNotIn(secret, str(raised.exception))
        self.assertEqual([], list(self.results_dir.glob("**/MM-AI-02-*.json")))

        followup = unittest.mock.Mock(side_effect=AssertionError("must stop after the failed one-shot"))
        before_followup = self.ledger_path.read_bytes()
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaises(runner.EvaluationError):
                self._run(opener=followup)
        followup.assert_not_called()
        self.assertEqual(before_followup, self.ledger_path.read_bytes())

    def test_result_unknown_stays_blocked_and_never_auto_retries(self):
        opener = unittest.mock.Mock(side_effect=urllib.error.URLError("private network detail"))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaises(runner.EvaluationError):
                self._run(opener=opener)
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(1, opener.call_count)
        self.assertEqual(3, after["request_count"])
        self.assertEqual(2, after["limited_exception_request_count"])
        self.assertTrue(after["unknown_spend"])
        self.assertEqual("unknown_spend", after["request_records"][2]["status"])
        self.assertNotIn("private network detail", self.ledger_path.read_text(encoding="utf-8"))

    def test_required_flags_target_kind_and_existing_limited_path(self):
        scenarios = (
            {"limited_exception": False, "one_shot": True},
            {"limited_exception": True, "one_shot": False},
            {"limited_exception": True, "one_shot": True, "fixture_id": "MM-AI-03"},
            {"limited_exception": True, "one_shot": True, "attempt_kind": "retry"},
        )
        for kwargs in scenarios:
            with self.subTest(kwargs=kwargs):
                self._write_approved_baseline()
                before = self.ledger_path.read_bytes()
                opener = unittest.mock.Mock(side_effect=AssertionError("must not send"))
                with patch.object(runner, "RESULTS_DIR", self.results_dir):
                    with self.assertRaises(runner.EvaluationError):
                        self._run(opener=opener, **kwargs)
                opener.assert_not_called()
                self.assertEqual(before, self.ledger_path.read_bytes())

    def test_wrong_or_reused_ledger_states_are_rejected_without_mutation(self):
        mutations = (
            lambda data: data.update(request_count=1),
            lambda data: data.update(limited_exception_request_count=0),
            lambda data: data.update(unknown_spend=False),
            lambda data: data["request_records"][1].update(http_status=500),
            lambda data: data["request_records"][1].update(model="wrong-model"),
            lambda data: data["request_records"][1].update(fixture_id="MM-AI-03"),
            lambda data: data["fixture_attempts"]["MM-AI-01"].update(retry=0),
            lambda data: data.setdefault("fixture_attempts", {}).setdefault(
                "MM-AI-02", {"initial": 0, "retry": 0, "mini": 0}).update(initial=1),
            lambda data: data.update(provisional_reserved_usd_total="0"),
        )
        for mutate in mutations:
            with self.subTest(mutation=mutate.__code__.co_firstlineno):
                self._write_approved_baseline()
                ledger = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                mutate(ledger)
                runner._write_json_atomic(self.ledger_path, ledger)
                before = self.ledger_path.read_bytes()
                opener = unittest.mock.Mock(side_effect=AssertionError("must not send"))
                with patch.object(runner, "RESULTS_DIR", self.results_dir):
                    with self.assertRaises(runner.EvaluationError):
                        self._run(opener=opener)
                opener.assert_not_called()
                self.assertEqual(before, self.ledger_path.read_bytes())

    def test_existing_cost_and_fresh_usage_guards_still_block(self):
        for amount in ("4.00", "5.00"):
            with self.subTest(project_mtd=amount):
                self._write_approved_baseline()
                opener = unittest.mock.Mock(side_effect=AssertionError("budget guard must block"))
                before = self.ledger_path.read_bytes()
                with patch.object(runner, "RESULTS_DIR", self.results_dir):
                    with self.assertRaises(runner.EvaluationError):
                        self._run(opener=opener, platform_mtd=amount)
                opener.assert_not_called()
                self.assertEqual(before, self.ledger_path.read_bytes())

        self._write_approved_baseline()
        opener = unittest.mock.Mock(side_effect=AssertionError("stale Usage check must block"))
        stale = (self.now - timedelta(minutes=11)).isoformat()
        before = self.ledger_path.read_bytes()
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "no more than 10 minutes"):
                self._run(opener=opener, usage_checked_at=stale)
        opener.assert_not_called()
        self.assertEqual(before, self.ledger_path.read_bytes())

    def test_cli_requires_both_flags_and_passes_the_specific_one_shot_scope(self):
        common = ["--execute", "--fixture-id", "MM-AI-02", "--attempt-kind", "initial",
                  "--platform-mtd-usd", "0", "--usage-checked-at", self.now.isoformat(),
                  "--budget-hard-limit-verified", "--model-access-verified"]
        error_output = io.StringIO()
        with contextlib.redirect_stderr(error_output):
            self.assertEqual(2, runner.main(common + ["--mm-ai-02-one-shot-after-failed-retry"]))
        self.assertIn("also requires --limited-unknown-spend-exception", error_output.getvalue())
        error_output = io.StringIO()
        with contextlib.redirect_stderr(error_output):
            self.assertEqual(2, runner.main([
                "--fixture-id", "MM-AI-02", "--attempt-kind", "initial",
                "--limited-unknown-spend-exception", "--mm-ai-02-one-shot-after-failed-retry",
            ]))
        self.assertIn("valid only with --execute", error_output.getvalue())

        mock_result = {"fixture_id": "MM-AI-02", "model": "gpt-6-luna", "metrics": {},
                       "estimated_api_cost_usd": "0.01", "attempt_number_for_kind": 1}
        run_mock = unittest.mock.Mock(return_value=(mock_result, None))
        output = io.StringIO()
        with patch.object(runner, "run_one", run_mock), patch.dict(os.environ, {
            "OPENAI_API_KEY": "dummy-key", "OPENAI_PROJECT_ID": "dummy-project",
        }), contextlib.redirect_stdout(output):
            self.assertEqual(0, runner.main(common + [
                "--limited-unknown-spend-exception", "--mm-ai-02-one-shot-after-failed-retry",
            ]))
        self.assertTrue(run_mock.call_args.kwargs["limited_exception"])
        self.assertTrue(run_mock.call_args.kwargs["mm_ai_02_one_shot_after_failed_retry"])
        self.assertEqual("MM-AI-02", run_mock.call_args.kwargs["fixture_id"])
        self.assertNotIn("dummy-key", output.getvalue())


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
                       "provisional_reserved_usd_total": "0.022726",
                       "fixture_attempts": {"MM-AI-01": {"initial": 1, "retry": 0, "mini": 0}},
                       "request_records": [json.loads(json.dumps(self.request))]})
        runner._write_json_atomic(self.ledger_path, ledger)

    def tearDown(self):
        self.temporary.cleanup()

    def test_limited_exception_first_retry_keeps_original_failure_and_reserved_amount(self):
        original = json.loads(json.dumps(self.request))
        gold = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]["MM-AI-01"]["records"]
        opener = unittest.mock.Mock(return_value=FakeResponse(response_for(gold)))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            result, _warning = runner.run_one(
                fixture_id="MM-AI-01", attempt_kind="retry", platform_mtd=Decimal("0"),
                usage_checked_at=self.now.isoformat(), budget_hard_limit_verified=True,
                model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                opener=opener, now=self.now, limited_exception=True,
            )
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual("recovery_reference", result["evaluation_class"])
        self.assertEqual(1, opener.call_count)
        self.assertTrue(after["unknown_spend"])
        self.assertEqual(2, after["request_count"])
        self.assertEqual(1, after["limited_exception_request_count"])
        self.assertEqual(original, after["request_records"][0])
        self.assertEqual("completed", after["request_records"][1]["status"])
        self.assertTrue(after["request_records"][1]["limited_exception"])
        self.assertEqual("0.022726", after["provisional_reserved_usd_total"])

    def test_limited_exception_sequence_advances_only_after_success_and_stops_after_three(self):
        opener = unittest.mock.Mock()
        golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["fixtures"]
        now = self.now
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            first, _ = runner.run_one(
                fixture_id="MM-AI-01", attempt_kind="retry", platform_mtd=Decimal("0"),
                usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                opener=unittest.mock.Mock(return_value=FakeResponse(response_for(golden["MM-AI-01"]["records"]))),
                now=now, limited_exception=True,
            )
            second, _ = runner.run_one(
                fixture_id="MM-AI-02", attempt_kind="initial", platform_mtd=Decimal("0"),
                usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                opener=unittest.mock.Mock(return_value=FakeResponse(response_for(golden["MM-AI-02"]["records"]))),
                now=now, limited_exception=True,
            )
        self.assertEqual("recovery_reference", first["evaluation_class"])
        self.assertEqual("formal_initial", second["evaluation_class"])
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertTrue(after["unknown_spend"])
        self.assertEqual(3, after["request_count"])
        self.assertEqual(2, after["limited_exception_request_count"])
        self.assertEqual("0.022726", after["provisional_reserved_usd_total"])

        after["request_records"].append({
            "fixture_id": "MM-AI-03", "attempt_kind": "initial", "model": runner.MODEL_FOR_KIND["initial"],
            "status": "completed", "limited_exception": True,
        })
        after["limited_exception_request_count"] = 3
        runner._write_json_atomic(self.ledger_path, after)
        third_opener = unittest.mock.Mock(side_effect=AssertionError("must not send a fourth request"))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "three-request exception limit"):
                runner.run_one(
                    fixture_id="MM-AI-03", attempt_kind="initial", platform_mtd=Decimal("0"),
                    usage_checked_at=now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                    opener=third_opener, now=now, limited_exception=True,
                )
        third_opener.assert_not_called()

    def test_limited_exception_rejects_wrong_sequence_before_request_or_ledger_change(self):
        before = self.ledger_path.read_bytes()
        opener = unittest.mock.Mock(side_effect=AssertionError("must not send"))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "request 1 must be MM-AI-01 retry"):
                runner.run_one(
                    fixture_id="MM-AI-02", attempt_kind="initial", platform_mtd=Decimal("0"),
                    usage_checked_at=self.now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                    opener=opener, now=self.now, limited_exception=True,
                )
        self.assertEqual(before, self.ledger_path.read_bytes())
        opener.assert_not_called()

    def test_missing_credentials_blocks_limited_exception_without_ledger_change(self):
        before = self.ledger_path.read_bytes()
        opener = unittest.mock.Mock(side_effect=AssertionError("must not send"))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "OPENAI_API_KEY and OPENAI_PROJECT_ID"):
                runner.run_one(
                    fixture_id="MM-AI-01", attempt_kind="retry", platform_mtd=Decimal("0"),
                    usage_checked_at=self.now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key=None, project_id=None,
                    opener=opener, now=self.now, limited_exception=True,
                )
        self.assertEqual(before, self.ledger_path.read_bytes())
        opener.assert_not_called()

    def test_failed_limited_exception_stays_unknown_and_blocks_followup(self):
        error_body = json.dumps({"error": {"type": "invalid_request_error", "code": "unsupported_file"}}).encode()
        headers = Message()
        headers["x-request-id"] = "req_mock_failed"
        http_error = urllib.error.HTTPError(
            runner.API_ENDPOINT, 400, "Bad Request", headers, BytesIO(error_body)
        )
        opener = unittest.mock.Mock(side_effect=http_error)
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "Responses API failed: status=400"):
                runner.run_one(
                    fixture_id="MM-AI-01", attempt_kind="retry", platform_mtd=Decimal("0"),
                    usage_checked_at=self.now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                    opener=opener, now=self.now, limited_exception=True,
                )
        after = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(1, opener.call_count)
        self.assertTrue(after["unknown_spend"])
        self.assertEqual(2, after["request_count"])
        self.assertEqual(1, after["limited_exception_request_count"])
        self.assertEqual(2, len([row for row in after["request_records"] if row["status"] == "unknown_spend"]))
        next_opener = unittest.mock.Mock(side_effect=AssertionError("must not resend"))
        with patch.object(runner, "RESULTS_DIR", self.results_dir):
            with self.assertRaisesRegex(runner.EvaluationError, "unresolved outcome"):
                runner.run_one(
                    fixture_id="MM-AI-02", attempt_kind="initial", platform_mtd=Decimal("0"),
                    usage_checked_at=self.now.isoformat(), budget_hard_limit_verified=True,
                    model_access_verified=True, api_key="dummy-secret", project_id="proj_dummy",
                    opener=next_opener, now=self.now, limited_exception=True,
                )
        next_opener.assert_not_called()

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
        self.assertEqual("error_object", failed["response_error_structure"])
        self.assertEqual("success", failed["response_json_parse"])
        self.assertTrue(failed["request_id_present"])
        self.assertTrue(failed["request_id_valid"])
        self.assertNotIn("private-body-marker", serialized)
        self.assertNotIn("dummy-api-secret", serialized)
        self.assertNotIn("req_mock_400", str(raised.exception))
        self.assertEqual([], result_files)


if __name__ == "__main__":
    unittest.main()
