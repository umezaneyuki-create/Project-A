"""Offline unit tests for the isolated meal-menu reader evaluation."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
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
        body = runner.build_request_body("gpt-5.6-luna", fixture, path)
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
        image_body = runner.build_request_body("gpt-5.6-luna", image_fixture,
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


class CostAndGuardTests(unittest.TestCase):
    def test_cost_estimates_are_explicit_and_model_rates_differ(self):
        luna, _tokens = runner.estimate_worst_case_usd("gpt-5.6-luna", 10000)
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
                self.assertEqual("gpt-5.6-luna", result["model"])
                self.assertEqual(12, result["metrics"]["field_correct"] + result["metrics"]["field_not_comparable"])
                self.assertEqual(1, opener.call_count)
                request = opener.call_args.args[0]
                self.assertEqual(runner.API_ENDPOINT, request.full_url)
                self.assertIn("proj_dummy", request.get_header("Openai-project"))
                outputs = list(Path(temporary).glob("**/MM-AI-01-*.json"))
                result_path = next(path for path in outputs if not path.name.startswith("usage-"))
                saved = result_path.read_text(encoding="utf-8")
                self.assertNotIn("dummy-secret", saved)
                self.assertNotIn("output_text", saved)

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


if __name__ == "__main__":
    unittest.main()
