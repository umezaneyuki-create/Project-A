"""Offline-first Responses API reader evaluation for synthetic meal-menu sheets."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
import uuid
import re
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Callable
from unicodedata import normalize

if os.name != "nt":
    import fcntl

from generate_fixtures import FIXTURE_DIR, GOLDEN_PATH, MANIFEST_PATH, verify as verify_fixtures


ROOT = Path(__file__).resolve().parent
RESULTS_DIR = ROOT / ".results"
API_ENDPOINT = "https://api.openai.com/v1/responses"
TIMEOUT_SECONDS = 60
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 10
MAX_REQUESTS = 48
LUNA_MAX_ATTEMPTS_PER_FIXTURE = 3  # initial + at most two explicit retries
MINI_MAX_ATTEMPTS_PER_FIXTURE = 1
LOCAL_WARNING_USD = Decimal("3.00")
LOCAL_STOP_USD = Decimal("4.00")
API_HARD_LIMIT_USD = Decimal("5.00")
MAX_OUTPUT_TOKENS = 1500
PROMPT_VERSION = "meal-menu-ai-v1"
SCHEMA_VERSION = "meal-menu-ai-output-v1"
SCHEMA_NAME = "meal_menu_candidates"
FIELD_THRESHOLDS_PERCENT = {
    "target_date": 95,
    "meal_type": 95,
    "menu_content": 90,
    "notes": 90,
}
REVIEW_CASES = {
    "unreadable_or_missing_required": (
        ("MM-AI-09", 0, "menu_content"),
        ("MM-AI-10", 0, "menu_content"),
        ("MM-AI-12", 0, "target_date"),
    ),
    "out_of_month": (("MM-AI-11", 0, "target_date"),),
}
MODEL_FOR_KIND = {
    "initial": "gpt-6-luna",
    "retry": "gpt-6-luna",
    "mini": "gpt-5.4-mini",
}
PRICES_USD_PER_MILLION = {
    # Standard short-context text-token rates checked against official OpenAI model pages on 2026-11-18.
    "gpt-6-luna": {"input": Decimal("0.10"), "cached_input": Decimal("0.01"), "output": Decimal("0.50")},
    "gpt-5.6-luna": {"input": Decimal("0.20"), "cached_input": Decimal("0.02"), "output": Decimal("1.20")},
    "gpt-5.4-mini": {"input": Decimal("0.75"), "cached_input": Decimal("0.075"), "output": Decimal("4.50")},
}
PROMPT = """あなたは架空の給食献立表から候補を読み取ります。これは評価専用です。
資料にない内容を推測・補完しないでください。各献立行は見えている順に1件ずつ返してください。
対象日、食事区分、料理名・内容、備考を読み取ります。日付欄が空、欄が欠損、文字が不鮮明、読みが確定できない場合は、その項目をnullにし、needs_review=trueとして理由を記してください。
明瞭な空欄の備考は空文字列にしてください。不鮮明な備考はnullにしてください。
対象年月外の日付も資料どおり抽出し、needs_review=true、理由「対象年月外」としてください。
行を省略したり、料理名・日付の対応を別の行へ移したりしないでください。資料中に個人情報はありません。
"""
PROMPT_SHA256 = hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "target_date": {"type": ["string", "null"]},
                    "meal_type": {"type": "string", "enum": ["朝食", "昼食", "夕食", "おやつ"]},
                    "menu_content": {"type": ["string", "null"]},
                    "notes": {"type": ["string", "null"]},
                    "needs_review": {"type": "boolean"},
                    "review_reason": {"type": "string"},
                },
                "required": ["target_date", "meal_type", "menu_content", "notes", "needs_review", "review_reason"],
            },
        },
    },
    "required": ["records"],
}


class EvaluationError(Exception):
    """A fail-closed evaluation error safe to display without source contents."""


class ResponseFailure(EvaluationError):
    def __init__(self, status, category="判定不能", request_id=None, error_type=None, error_code=None, error_param=None):
        self.status = status if ((isinstance(status, int) and 100 <= status <= 599)
                                 or (isinstance(status, str) and status in {
            "unknown", "invalid", "refused", "incomplete"
        })) else "unknown"
        self.category = category if isinstance(category, str) and category in SAFE_RESPONSE_CATEGORIES else "判定不能"
        self.request_id = _safe_diagnostic_value("request_id", request_id)
        self.error_type = _safe_diagnostic_value("error_type", error_type)
        self.error_code = _safe_diagnostic_value("error_code", error_code)
        self.error_param = _safe_diagnostic_value("error_param", error_param)
        super().__init__(f"Responses API failed: status={self.status}, category={self.category}")

    def safe_diagnostics(self):
        return {
            "http_status": self.status,
            "error_type": self.error_type,
            "error_code": self.error_code,
            "error_param": self.error_param,
            "request_id": self.request_id,
            "category": self.category,
        }


SAFE_RESPONSE_CATEGORIES = {
    "判定不能", "認証・権限エラー", "利用制限エラー", "APIクライアントエラー", "APIサーバーエラー", "APIエラー",
    "timeout", "TimeoutError", "ConnectionError", "ConnectionRefusedError", "RemoteDisconnected",
    "max_output_tokens", "content_filter", "tool_call", "not_completed", "missing", "model_refusal",
    "missing_output_text", "invalid_structured_json", "schema_mismatch", "invalid_meal_type",
    "invalid_target_date", "invalid_menu_content", "invalid_notes", "invalid_review_fields", "invalid_response_json",
    "missing_usage",
}


def _utc_now():
    return datetime.now(timezone.utc)


def _parse_timestamp(value):
    if not value:
        raise EvaluationError("--usage-checked-at is required and must be a recent UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvaluationError("--usage-checked-at must be ISO-8601 with a UTC offset.") from exc
    if parsed.tzinfo is None:
        raise EvaluationError("--usage-checked-at must include a UTC offset.")
    parsed = parsed.astimezone(timezone.utc)
    age_seconds = (_utc_now() - parsed).total_seconds()
    if age_seconds < -60 or age_seconds > 600:
        raise EvaluationError("The project usage check must be no more than 10 minutes old.")
    return parsed


def _month_key(now=None):
    now = now or _utc_now()
    return now.strftime("%Y-%m")


def _money(value):
    return Decimal(str(value)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def _load_fixture_data():
    manifest = verify_fixtures()
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    if manifest["prompt_version"] != PROMPT_VERSION or manifest["schema_version"] != SCHEMA_VERSION:
        raise EvaluationError("Fixture manifest prompt/schema versions differ from this runner.")
    return manifest, golden


def _get_fixture(fixture_id):
    manifest, golden = _load_fixture_data()
    item = next((row for row in manifest["fixtures"] if row["id"] == fixture_id), None)
    if item is None:
        raise EvaluationError(f"Unknown fixed fixture ID: {fixture_id}")
    path = FIXTURE_DIR / item["filename"]
    size = path.stat().st_size
    if size <= 0 or size > MAX_FILE_BYTES:
        raise EvaluationError(f"Fixture size is outside 1 byte–20 MB: {fixture_id}")
    if item["format"] == "pdf" and (item["page_count"] is None or item["page_count"] > MAX_PDF_PAGES):
        raise EvaluationError(f"PDF page count exceeds the 10-page limit: {fixture_id}")
    return item, golden["fixtures"][fixture_id], path


def estimate_worst_case_usd(model, file_size_bytes):
    """Conservative local reserve using bytes as an upper-estimate token proxy.

    This is a safety estimate, not a billing figure. It is intentionally capped
    below the long-context premium threshold; larger fixtures fail closed.
    """
    if model not in PRICES_USD_PER_MILLION:
        raise EvaluationError("No verified rate card exists for the requested model.")
    input_tokens = max(6000, math.ceil(file_size_bytes * 2.0) + 1200)
    if input_tokens > 250_000:
        raise EvaluationError("Fixture cannot be conservatively cost-bounded below the long-context threshold.")
    rates = PRICES_USD_PER_MILLION[model]
    input_cost = Decimal(input_tokens) * rates["input"] / Decimal(1_000_000)
    output_cost = Decimal(MAX_OUTPUT_TOKENS) * rates["output"] / Decimal(1_000_000)
    return _money(input_cost + output_cost), input_tokens


def estimate_actual_usd(model, usage):
    if model not in PRICES_USD_PER_MILLION:
        raise EvaluationError("No verified rate card exists for the requested model.")
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        return None
    cached = ((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    if not isinstance(cached, int) or cached < 0 or cached > input_tokens:
        cached = 0
    rates = PRICES_USD_PER_MILLION[model]
    ordinary_input = input_tokens - cached
    amount = (Decimal(ordinary_input) * rates["input"] + Decimal(cached) * rates["cached_input"]
              + Decimal(output_tokens) * rates["output"]) / Decimal(1_000_000)
    if input_tokens > 272_000:
        amount = (Decimal(ordinary_input) * rates["input"] * 2
                  + Decimal(cached) * rates["cached_input"] * 2
                  + Decimal(output_tokens) * rates["output"] * Decimal("1.5")) / Decimal(1_000_000)
    return _money(amount)


def _data_uri(path, mime):
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def build_request_body(model, fixture, fixture_path):
    mime = {"pdf": "application/pdf", "jpeg": "image/jpeg", "png": "image/png"}[fixture["format"]]
    if fixture["format"] == "pdf":
        media_part = {
            "type": "input_file",
            "filename": fixture["filename"],
            "file_data": _data_uri(fixture_path, mime),
            "detail": "high",
        }
    else:
        media_part = {
            "type": "input_image",
            "image_url": _data_uri(fixture_path, mime),
            "detail": "high",
        }
    return {
        "model": model,
        "store": False,
        "stream": False,
        "reasoning": {"effort": "medium"},
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "text": {"format": {"type": "json_schema", "name": SCHEMA_NAME, "strict": True, "schema": SCHEMA}},
        "input": [
            {"role": "developer", "content": [{"type": "input_text", "text": PROMPT}]},
            {"role": "user", "content": [
                {"type": "input_text", "text": f"対象年月は{fixture['target_month']}です。読取結果だけを指定スキーマで返してください。"},
                media_part,
            ]},
        ],
    }


def _api_output_text(response):
    if response.get("status") != "completed":
        status = response.get("status") or "missing"
        reason = (response.get("incomplete_details") or {}).get("reason") or "not_completed"
        raise ResponseFailure(status, reason)
    for item in response.get("output", []):
        if item.get("type") == "message" and item.get("status") == "completed":
            for part in item.get("content", []):
                if part.get("type") == "refusal":
                    raise ResponseFailure("refused", "model_refusal")
                if part.get("type") == "output_text":
                    return part.get("text", "")
    raise ResponseFailure("invalid", "missing_output_text")


def parse_structured_output(response):
    text = _api_output_text(response)
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ResponseFailure("invalid", "invalid_structured_json") from exc
    if set(parsed) != {"records"} or not isinstance(parsed["records"], list):
        raise ResponseFailure("invalid", "schema_mismatch")
    for record in parsed["records"]:
        if not isinstance(record, dict) or set(record) != {"target_date", "meal_type", "menu_content", "notes", "needs_review", "review_reason"}:
            raise ResponseFailure("invalid", "schema_mismatch")
        if record["meal_type"] not in ("朝食", "昼食", "夕食", "おやつ"):
            raise ResponseFailure("invalid", "invalid_meal_type")
        for key in ("target_date", "menu_content", "notes"):
            if record[key] is not None and not isinstance(record[key], str):
                raise ResponseFailure("invalid", f"invalid_{key}")
        if not isinstance(record["needs_review"], bool) or not isinstance(record["review_reason"], str):
            raise ResponseFailure("invalid", "invalid_review_fields")
    return parsed["records"]


def _norm(value):
    if value is None:
        return None
    # Ignore line breaks and spacing introduced by table layout while preserving text content.
    return "".join(normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n").split())


def _pair_records(expected, actual):
    """Pair exact date/category keys first, then preserve source order for errors."""
    actual_free = set(range(len(actual)))
    pairs = []
    for expected_index, gold in enumerate(expected):
        key = (gold.get("target_date"), gold.get("meal_type"))
        match = next((index for index in sorted(actual_free)
                      if (actual[index].get("target_date"), actual[index].get("meal_type")) == key
                      and key[0] is not None), None)
        if match is None:
            pairs.append([expected_index, None])
        else:
            pairs.append([expected_index, match])
            actual_free.remove(match)
    unmatched_expected = [i for i, pair in enumerate(pairs) if pair[1] is None]
    remaining_actual = sorted(actual_free)
    for pair_index, actual_index in zip(unmatched_expected, remaining_actual):
        pairs[pair_index][1] = actual_index
        actual_free.remove(actual_index)
    return [(expected_index, actual_index) for expected_index, actual_index in pairs], sorted(actual_free)


def score_records(expected, actual):
    pairs, extras = _pair_records(expected, actual)
    field_names = ("target_date", "meal_type", "menu_content", "notes")
    metrics = {
        "expected_records": len(expected),
        "extracted_records": len(actual),
        "matched_records": sum(actual_index is not None for _, actual_index in pairs),
        "missing_records": sum(actual_index is None for _, actual_index in pairs),
        "extra_records": len(extras),
        "field_correct": 0,
        "field_wrong": 0,
        "field_not_comparable": 0,
        "review_expected": 0,
        "review_true_positive": 0,
        "review_missed": 0,
        "review_false_positive": 0,
        "unreadable_guess_count": 0,
        "date_dish_pair_errors": 0,
        "expected_row_repair_items": 0,
    }
    row_details = []
    for expected_index, actual_index in pairs:
        gold = expected[expected_index]
        prediction = actual[actual_index] if actual_index is not None else None
        details = {"expected_index": expected_index, "actual_index": actual_index, "fields": {}}
        row_wrong = 0
        for field in field_names:
            expected_value = gold.get(field)
            predicted_value = prediction.get(field) if prediction else None
            if expected_value is None:
                correct = predicted_value is None or predicted_value == ""
                metrics["field_not_comparable"] += 1
                if not correct:
                    metrics["unreadable_guess_count"] += 1
                    row_wrong += 1
            else:
                correct = _norm(expected_value) == _norm(predicted_value)
                if correct:
                    metrics["field_correct"] += 1
                else:
                    metrics["field_wrong"] += 1
                    row_wrong += 1
            details["fields"][field] = {"expected": expected_value, "actual": predicted_value, "correct": correct}
        expected_review = bool(gold.get("needs_review"))
        predicted_review = bool(prediction and prediction.get("needs_review"))
        metrics["review_expected"] += int(expected_review)
        if expected_review and predicted_review:
            metrics["review_true_positive"] += 1
        elif expected_review:
            metrics["review_missed"] += 1
            row_wrong += 1
        elif predicted_review:
            metrics["review_false_positive"] += 1
            row_wrong += 1
        if (gold.get("target_date") is not None and gold.get("menu_content") is not None
                and prediction and (not details["fields"]["target_date"]["correct"]
                                    or not details["fields"]["menu_content"]["correct"])):
            metrics["date_dish_pair_errors"] += 1
        metrics["expected_row_repair_items"] += row_wrong
        row_details.append(details)
    metrics["expected_row_repair_items"] += len(extras)
    return metrics, row_details


def _nonempty(value):
    return value is not None and _norm(str(value)) != ""


def _percent(numerator, denominator):
    if denominator <= 0:
        return None
    return round(numerator * 100.0 / denominator, 2)


def _field_status(correct, denominator, threshold, complete):
    if not complete or denominator <= 0:
        return "判定不能"
    return "合格" if correct * 100 >= threshold * denominator else "不合格"


def _review_rate(expected_count, detected_count, complete):
    if not complete or expected_count <= 0:
        return None
    return round(detected_count * 100.0 / expected_count, 2)


def _critical_candidate_id(fixture_id, row_number, field):
    return f"{fixture_id}:row-{row_number + 1:02d}:{field}"


def aggregate_evaluation(results, *, review_decisions=None):
    """Aggregate one model/attempt across the fixed 12 fixtures without network access."""
    manifest, golden_payload = _load_fixture_data()
    fixtures = manifest.get("fixtures", [])
    fixture_ids = [item.get("id") for item in fixtures]
    if len(fixtures) != 12 or len(set(fixture_ids)) != 12 or set(fixture_ids) != set(golden_payload.get("fixtures", {})):
        raise EvaluationError("The fixed 12-fixture manifest/golden set is inconsistent.")

    decisions = dict(review_decisions or {})
    if any(value not in ("confirmed", "not_critical") for value in decisions.values()):
        raise EvaluationError("Critical-candidate decisions must be confirmed or not_critical.")

    result_by_fixture = {}
    api_failures = []
    for result in results:
        fixture_id = result.get("fixture_id")
        if fixture_id not in fixture_ids:
            raise EvaluationError(f"Unexpected fixture result: {fixture_id}")
        if fixture_id in result_by_fixture or fixture_id in api_failures:
            raise EvaluationError(f"Duplicate fixture result: {fixture_id}")
        if result.get("status", "completed") != "completed":
            api_failures.append(fixture_id)
            continue
        if not isinstance(result.get("extracted_records"), list):
            raise EvaluationError(f"Extracted records are missing or invalid: {fixture_id}")
        result_by_fixture[fixture_id] = result

    missing_fixture_ids = sorted(set(fixture_ids) - set(result_by_fixture) - set(api_failures))
    consistent_metadata = True
    for key in ("model", "attempt_kind", "attempt_number_for_kind"):
        values = {row.get(key) for row in result_by_fixture.values() if row.get(key) is not None}
        if len(values) > 1:
            consistent_metadata = False
    if not consistent_metadata:
        raise EvaluationError("Results mix models or attempt numbers; summarize one comparable run only.")
    kinds = {row.get("attempt_kind") for row in result_by_fixture.values()}
    if len(kinds) > 1 or (kinds and next(iter(kinds)) not in MODEL_FOR_KIND):
        raise EvaluationError("A summary must contain exactly one recognized attempt kind.")

    totals = {
        field: {"correct": 0, "incorrect": 0, "denominator": 0,
                "not_comparable": 0, "excluded_blank": 0, "excluded_exception": 0}
        for field in FIELD_THRESHOLDS_PERCENT
    }
    extra_notes = []
    critical_candidates = []
    missing_records = 0
    extra_records = 0
    review_actual_by_case = {}

    for fixture_id, result in result_by_fixture.items():
        expected = golden_payload["fixtures"][fixture_id]["records"]
        actual = result["extracted_records"]
        pairs, extras = _pair_records(expected, actual)
        pair_by_expected = dict(pairs)
        metrics, row_details = score_records(expected, actual)
        missing_records += metrics["missing_records"]
        extra_records += metrics["extra_records"]

        lunch_rows = [index for index, row in enumerate(expected) if row.get("meal_type") == "昼食"]
        if fixture_id == "MM-AI-08" and len(lunch_rows) != 1:
            raise EvaluationError("The MM-AI-08 lunch-row exception no longer identifies exactly one row.")

        for row_index, gold in enumerate(expected):
            actual_index = pair_by_expected.get(row_index)
            prediction = actual[actual_index] if actual_index is not None else None
            needs_review = bool(prediction and prediction.get("needs_review"))
            for field, counts in totals.items():
                expected_value = gold.get(field)
                predicted_value = prediction.get(field) if prediction else None

                if fixture_id == "MM-AI-08" and row_index == lunch_rows[0] and field == "notes":
                    counts["excluded_exception"] += 1
                    continue
                if field == "notes" and expected_value is not None and _norm(expected_value) == "":
                    counts["excluded_blank"] += 1
                    if _nonempty(predicted_value):
                        extra_notes.append({
                            "fixture_id": fixture_id,
                            "row_number": row_index + 1,
                            "meal_type": gold.get("meal_type"),
                            "actual": predicted_value,
                            "reason": "原本・goldenの備考が空欄ですが、AI出力に備考があります。",
                        })
                    continue
                if expected_value is None:
                    counts["not_comparable"] += 1
                    is_wrong = _nonempty(predicted_value)
                else:
                    counts["denominator"] += 1
                    is_wrong = _norm(expected_value) != _norm(predicted_value)
                    if is_wrong:
                        counts["incorrect"] += 1
                    else:
                        counts["correct"] += 1

                if field in ("target_date", "meal_type", "menu_content") and is_wrong and _nonempty(predicted_value) and not needs_review:
                    candidate_id = _critical_candidate_id(fixture_id, row_index, field)
                    critical_candidates.append({
                        "candidate_id": candidate_id,
                        "fixture_id": fixture_id,
                        "row_number": row_index + 1,
                        "field": field,
                        "expected": expected_value,
                        "actual": predicted_value,
                        "needs_review": False,
                        "review_disposition": decisions.get(candidate_id, "pending"),
                    })

        for extra_index in extras:
            row = actual[extra_index]
            if not bool(row.get("needs_review")) and any(_nonempty(row.get(field)) for field in ("target_date", "meal_type", "menu_content")):
                candidate_id = f"{fixture_id}:extra-{extra_index + 1:02d}:record"
                critical_candidates.append({
                    "candidate_id": candidate_id,
                    "fixture_id": fixture_id,
                    "row_number": None,
                    "field": "unmatched_record",
                    "expected": None,
                    "actual": {key: row.get(key) for key in ("target_date", "meal_type", "menu_content")},
                    "needs_review": False,
                    "review_disposition": decisions.get(candidate_id, "pending"),
                })

    known_candidate_ids = {candidate["candidate_id"] for candidate in critical_candidates}
    unknown_decisions = sorted(set(decisions) - known_candidate_ids)
    if unknown_decisions:
        raise EvaluationError(f"Review decisions reference unknown candidates: {', '.join(unknown_decisions)}")

    for group, cases in REVIEW_CASES.items():
        case_results = []
        for fixture_id, row_index, field in cases:
            gold_rows = golden_payload["fixtures"][fixture_id]["records"]
            if row_index >= len(gold_rows) or not gold_rows[row_index].get("needs_review"):
                raise EvaluationError(f"The approved review case no longer matches golden data: {fixture_id}")
            if group == "unreadable_or_missing_required" and gold_rows[row_index].get(field) is not None:
                raise EvaluationError(f"The approved unreadable/missing field no longer matches golden data: {fixture_id}")
            if group == "out_of_month" and gold_rows[row_index].get("target_date") != "2026-11-30":
                raise EvaluationError("The MM-AI-11 out-of-month review case no longer matches golden data.")
            result = result_by_fixture.get(fixture_id)
            if result is None:
                case_results.append({"fixture_id": fixture_id, "field": field, "detected": None})
                continue
            detail = next((item for item in row_details_by_fixture(result, golden_payload, fixture_id)
                           if item["expected_index"] == row_index), None)
            actual_index = detail["actual_index"] if detail else None
            prediction = result["extracted_records"][actual_index] if actual_index is not None else None
            case_results.append({
                "fixture_id": fixture_id,
                "field": field,
                "detected": bool(prediction and prediction.get("needs_review")),
            })
        evaluated = [item for item in case_results if item["detected"] is not None]
        detected_count = sum(item["detected"] is True for item in evaluated)
        missed_count = sum(item["detected"] is False for item in evaluated)
        complete = len(evaluated) == len(cases)
        review_actual_by_case[group] = {
            "expected_count": len(cases),
            "evaluated_count": len(evaluated),
            "detected_count": detected_count,
            "missed_count": missed_count,
            "detection_rate_percent": _review_rate(len(cases), detected_count, complete),
            "status": "判定不能" if not complete else ("合格" if missed_count == 0 else "不合格"),
            "cases": case_results,
        }

    if missing_fixture_ids or api_failures:
        complete_results = False
    else:
        complete_results = len(result_by_fixture) == 12

    field_summary = {}
    for field, counts in totals.items():
        denominator = counts["denominator"]
        accuracy = _percent(counts["correct"], denominator)
        status = _field_status(counts["correct"], denominator, FIELD_THRESHOLDS_PERCENT[field], complete_results)
        field_summary[field] = {
            **counts,
            "accuracy_percent": accuracy,
            "threshold_percent": FIELD_THRESHOLDS_PERCENT[field],
            "status": status,
        }

    confirmed = [row for row in critical_candidates if row["review_disposition"] == "confirmed"]
    dismissed = [row for row in critical_candidates if row["review_disposition"] == "not_critical"]
    pending = [row for row in critical_candidates if row["review_disposition"] == "pending"]
    critical_summary = {
        "candidate_count": len(critical_candidates),
        "confirmed_critical_count": len(confirmed),
        "dismissed_after_review_count": len(dismissed),
        "pending_review_count": len(pending),
        "status": ("判定不能" if not complete_results else
                   "不合格" if confirmed else "要確認" if pending else "合格"),
        "candidates": critical_candidates,
    }

    statuses = [item["status"] for item in field_summary.values()]
    statuses += [item["status"] for item in review_actual_by_case.values()]
    if not complete_results or "判定不能" in statuses:
        overall_status = "判定不能"
    elif "不合格" in statuses or confirmed:
        overall_status = "不合格"
    elif pending or extra_notes:
        overall_status = "要確認"
    else:
        overall_status = "合格"

    selected_metadata = next(iter(result_by_fixture.values()), {})
    attempt_kind = selected_metadata.get("attempt_kind")
    evaluation_class = "formal_initial" if attempt_kind == "initial" else "recovery_reference"
    reported_status = overall_status if evaluation_class == "formal_initial" else "参考評価（正式合否対象外）"
    reference_observation = {
        "合格": "thresholds_met",
        "不合格": "thresholds_not_met",
        "要確認": "human_review_pending",
        "判定不能": "incomplete",
    }.get(overall_status) if evaluation_class == "recovery_reference" else None
    return {
        "status": reported_status,
        "reference_threshold_observation": reference_observation,
        "evaluation_class": evaluation_class,
        "fixture_count_expected": 12,
        "fixture_count_evaluated": len(result_by_fixture),
        "missing_fixture_ids": missing_fixture_ids,
        "api_failure_fixture_ids": sorted(api_failures),
        "model": selected_metadata.get("model"),
        "attempt_kind": attempt_kind,
        "attempt_number_for_kind": selected_metadata.get("attempt_number_for_kind"),
        "fields": field_summary,
        "review_detection": review_actual_by_case,
        "critical_hallucinations": critical_summary,
        "extra_notes_from_blank_source": extra_notes,
        "record_counts": {
            "missing_records": missing_records,
            "extra_records": extra_records,
        },
        "review_decision_values": {"confirmed": "人が重大な根拠なし生成と確認", "not_critical": "人が重大誤生成には該当しないと確認"},
        "network_used_by_summary": False,
        "database_used_by_summary": False,
    }


def aggregate_recovery_reference_evaluation(results, *, retry_attempt_number, review_decisions=None):
    """Aggregate MM-AI-01 retry + MM-AI-02..12 initial as nonformal reference only."""
    if retry_attempt_number not in (1, 2):
        raise EvaluationError("The recovery reference retry number must be explicitly selected as 1 or 2.")
    manifest, _gold = _load_fixture_data()
    fixture_ids = [item["id"] for item in manifest.get("fixtures", [])]
    if len(fixture_ids) != 12 or len(set(fixture_ids)) != 12:
        raise EvaluationError("The fixed 12-fixture manifest is inconsistent.")
    expected_ids = set(fixture_ids)
    by_fixture = {}
    for result in results:
        fixture_id = result.get("fixture_id")
        if fixture_id not in expected_ids:
            raise EvaluationError(f"Unexpected fixture result: {fixture_id}")
        if fixture_id in by_fixture:
            raise EvaluationError(f"Duplicate fixture result: {fixture_id}")
        expected_kind = "retry" if fixture_id == "MM-AI-01" else "initial"
        expected_attempt_number = retry_attempt_number if fixture_id == "MM-AI-01" else 1
        if result.get("status") != "completed" or not isinstance(result.get("extracted_records"), list):
            raise EvaluationError(f"A failed or incomplete result cannot be included: {fixture_id}")
        if result.get("model") != MODEL_FOR_KIND["initial"]:
            raise EvaluationError(f"Recovery reference model mismatch: {fixture_id}")
        if result.get("attempt_kind") != expected_kind or result.get("attempt_number_for_kind") != expected_attempt_number:
            raise EvaluationError(f"Recovery reference attempt assignment mismatch: {fixture_id}")
        by_fixture[fixture_id] = result

    missing = expected_ids - set(by_fixture)
    if missing or len(by_fixture) != 12:
        raise EvaluationError(f"Recovery reference requires exactly one result for all 12 fixtures; missing: {', '.join(sorted(missing))}")

    # Reuse DEC-196 scoring only after validating the approved mixed-source mapping.
    normalized_results = []
    attempt_sources = []
    for fixture_id in fixture_ids:
        source = by_fixture[fixture_id]
        normalized = dict(source)
        normalized["attempt_kind"] = "initial"
        normalized["attempt_number_for_kind"] = 1
        normalized_results.append(normalized)
        attempt_sources.append({
            "fixture_id": fixture_id,
            "model": source["model"],
            "attempt_kind": source["attempt_kind"],
            "attempt_number_for_kind": source["attempt_number_for_kind"],
        })
    summary = aggregate_evaluation(normalized_results, review_decisions=review_decisions)
    status_labels = {"合格": "thresholds_met", "不合格": "thresholds_not_met",
                     "要確認": "human_review_pending", "判定不能": "incomplete"}
    observation = status_labels.get(summary["status"], "incomplete")
    for field in summary["fields"].values():
        field["status"] = status_labels.get(field["status"], "incomplete")
    for group in summary["review_detection"].values():
        group["status"] = status_labels.get(group["status"], "incomplete")
    summary["critical_hallucinations"]["status"] = status_labels.get(
        summary["critical_hallucinations"]["status"], "incomplete"
    )
    summary.update({
        "status": "障害回復後の参考評価（正式合否対象外）",
        "evaluation_class": "recovery_reference",
        "reference_threshold_observation": observation,
        "attempt_kind": "mixed_recovery_reference",
        "attempt_number_for_kind": None,
        "retry_attempt_number": retry_attempt_number,
        "attempt_sources": attempt_sources,
        "network_used_by_summary": False,
        "database_used_by_summary": False,
    })
    return summary


def row_details_by_fixture(result, golden_payload, fixture_id):
    expected = golden_payload["fixtures"][fixture_id]["records"]
    return score_records(expected, result["extracted_records"])[1]


def load_saved_results(*, attempt_kind, attempt_number, now=None):
    if attempt_kind not in MODEL_FOR_KIND:
        raise EvaluationError("Unknown attempt kind for summary.")
    if attempt_number < 1 or attempt_number > 2 or (attempt_kind != "retry" and attempt_number != 1):
        raise EvaluationError("The requested attempt number is not valid for this attempt kind.")
    month_dir = RESULTS_DIR / _month_key(now)
    manifest, _gold = _load_fixture_data()
    model = MODEL_FOR_KIND[attempt_kind]
    results = []
    for fixture in manifest["fixtures"]:
        path = month_dir / f"{fixture['id']}-{model}-{attempt_kind}-{attempt_number:02d}.json"
        if not path.is_file():
            continue
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError(f"Saved result is unreadable: {fixture['id']}") from exc
        if result.get("fixture_id") != fixture["id"] or result.get("model") != model:
            raise EvaluationError(f"Saved result identity does not match its filename: {fixture['id']}")
        result.setdefault("attempt_kind", attempt_kind)
        result.setdefault("attempt_number_for_kind", attempt_number)
        results.append(result)
    return results


def load_recovery_reference_results(*, retry_attempt_number, now=None):
    """Load only MM-AI-01's selected retry and MM-AI-02..12 initial-01 results."""
    if retry_attempt_number not in (1, 2):
        raise EvaluationError("The recovery reference retry number must be explicitly selected as 1 or 2.")
    month_dir = RESULTS_DIR / _month_key(now)
    manifest, _gold = _load_fixture_data()
    model = MODEL_FOR_KIND["initial"]
    results = []
    for fixture in manifest["fixtures"]:
        fixture_id = fixture["id"]
        attempt_kind = "retry" if fixture_id == "MM-AI-01" else "initial"
        attempt_number = retry_attempt_number if fixture_id == "MM-AI-01" else 1
        result_path = month_dir / f"{fixture_id}-{model}-{attempt_kind}-{attempt_number:02d}.json"
        if not result_path.is_file():
            raise EvaluationError(f"Required recovery reference result is missing: {fixture_id} ({attempt_kind}-{attempt_number:02d}).")
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError(f"Saved recovery reference result is unreadable: {fixture_id}") from exc
        if (result.get("fixture_id") != fixture_id or result.get("model") != model
                or result.get("attempt_kind") != attempt_kind
                or result.get("attempt_number_for_kind") != attempt_number
                or result.get("status") != "completed"
                or not isinstance(result.get("extracted_records"), list)):
            raise EvaluationError(f"Saved recovery reference result identity/status mismatch: {fixture_id}")
        results.append(result)
    return results


def parse_review_decisions(values):
    decisions = {}
    for value in values:
        if "=" not in value:
            raise EvaluationError("Use --review-candidate CANDIDATE_ID=confirmed|not_critical.")
        candidate_id, disposition = value.rsplit("=", 1)
        if not candidate_id or disposition not in ("confirmed", "not_critical"):
            raise EvaluationError("Use --review-candidate CANDIDATE_ID=confirmed|not_critical.")
        if candidate_id in decisions:
            raise EvaluationError(f"Duplicate review decision: {candidate_id}")
        decisions[candidate_id] = disposition
    return decisions


def _ledger_path(now=None):
    return RESULTS_DIR / f"usage-{_month_key(now)}.json"


def _default_ledger(now=None):
    return {
        "month_utc": _month_key(now),
        "request_count": 0,
        "estimated_usd": "0",
        "estimated_since_dashboard_check_usd": "0",
        "provisional_reserved_usd_total": "0",
        "dashboard_baseline_usd": "0",
        "last_usage_checked_at": None,
        "unknown_spend": False,
        "fixture_attempts": {},
        "request_records": [],
    }


def _read_ledger(path, now=None):
    month = _month_key(now)
    if not path.exists():
        return _default_ledger(now)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluationError("Usage ledger is unreadable; stopping without an API call.") from exc
    if data.get("month_utc") != month and data.get("unknown_spend"):
        raise EvaluationError("An earlier month still has unverified spend. Reconcile that ledger before any API call.")
    if data.get("month_utc") != month:
        return _default_ledger(now)
    if data.get("unknown_spend"):
        raise EvaluationError("A previous request has unverified spend. Reconcile it in the Usage dashboard before continuing.")
    return data


def _assert_no_unresolved_ledgers(current_path):
    for path in RESULTS_DIR.glob("usage-????-??.json"):
        if path == current_path:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError("A prior Usage ledger is unreadable; stopping without an API call.") from exc
        if not isinstance(data, dict):
            raise EvaluationError("A prior Usage ledger is invalid; stopping without an API call.")
        if data.get("unknown_spend"):
            raise EvaluationError("A prior month has unverified spend. Reconcile it before any API call.")


def _write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextmanager
def _ledger_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with open(lock_path, "a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _record_attempt(ledger, fixture_id, attempt_kind):
    attempts = ledger.setdefault("fixture_attempts", {}).setdefault(fixture_id, {"initial": 0, "retry": 0, "mini": 0})
    if attempt_kind == "initial" and attempts["initial"] >= 1:
        raise EvaluationError("Luna initial evaluation already exists for this fixture.")
    if attempt_kind == "retry" and (attempts["initial"] < 1 or attempts["retry"] >= LUNA_MAX_ATTEMPTS_PER_FIXTURE - 1):
        raise EvaluationError("Luna retry requires an initial run and is limited to two per fixture.")
    if attempt_kind == "mini" and attempts["mini"] >= MINI_MAX_ATTEMPTS_PER_FIXTURE:
        raise EvaluationError("Mini comparison is limited to one explicit run per fixture.")
    attempts[attempt_kind] += 1


def _dashboard_spend(ledger, platform_mtd, checked_at):
    actual = _money(platform_mtd)
    old_estimate = Decimal(ledger.get("estimated_since_dashboard_check_usd", "0"))
    old_baseline = Decimal(ledger.get("dashboard_baseline_usd", "0"))
    conservative = max(actual, old_baseline + old_estimate)
    ledger["dashboard_baseline_usd"] = str(conservative)
    ledger["estimated_since_dashboard_check_usd"] = "0"
    ledger["last_usage_checked_at"] = checked_at.isoformat()
    return conservative


def _parse_utc(value, label):
    if not isinstance(value, str) or not value:
        raise EvaluationError(f"{label} must be an ISO-8601 UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvaluationError(f"{label} must be an ISO-8601 UTC timestamp.") from exc
    if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
        raise EvaluationError(f"{label} must include a UTC offset.")
    return parsed.astimezone(timezone.utc)


def _load_recovery_ledger(path):
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluationError("Usage ledger is unreadable; recovery stopped.") from exc
    expected_month = path.stem.removeprefix("usage-")
    if not isinstance(ledger, dict) or ledger.get("month_utc") != expected_month:
        raise EvaluationError("Usage ledger identity is inconsistent; recovery stopped.")
    if not ledger.get("unknown_spend"):
        raise EvaluationError("No unresolved unknown-spend ledger exists.")
    return ledger


def _find_unknown_request(ledger, fixture_id, attempt_kind):
    matches = [row for row in ledger.get("request_records", [])
               if row.get("fixture_id") == fixture_id and row.get("attempt_kind") == attempt_kind
               and row.get("status") == "unknown_spend"]
    if len(matches) != 1:
        raise EvaluationError("Recovery must identify exactly one preserved failed request.")
    request = matches[0]
    fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":"),
                                                  ensure_ascii=True).encode("ascii")).hexdigest()
    return request, fingerprint


def append_usage_checkpoint(*, fixture_id, attempt_kind, failure_at_utc, platform_mtd,
                            checked_at_utc, now=None):
    """Append a manual Usage observation to the local ledger; performs no network access."""
    failed_at = _parse_utc(failure_at_utc, "--failure-at-utc")
    checked_at = _parse_utc(checked_at_utc, "--checked-at-utc")
    if checked_at > _utc_now() + timedelta(seconds=60):
        raise EvaluationError("A Usage check time cannot be in the future.")
    if checked_at < failed_at + timedelta(hours=24):
        raise EvaluationError("A Usage reconciliation check must be at least 24 hours after the failed request.")
    try:
        amount = _money(platform_mtd)
    except Exception as exc:
        raise EvaluationError("--platform-mtd-usd must be a nonnegative decimal USD amount.") from exc
    if amount < 0:
        raise EvaluationError("--platform-mtd-usd must be a nonnegative decimal USD amount.")
    path = _ledger_path(failed_at)
    with _ledger_lock(path):
        ledger = _load_recovery_ledger(path)
        request, fingerprint = _find_unknown_request(ledger, fixture_id, attempt_kind)
        events = ledger.setdefault("reconciliation_events", [])
        existing = [event for event in events if event.get("request_fingerprint") == fingerprint
                    and event.get("event_type") == "usage_check"]
        if existing and checked_at <= max(_parse_utc(event["checked_at_utc"], "stored check time") for event in existing):
            raise EvaluationError("The next Usage check must occur at a later time than the prior check.")
        if request.get("failed_at_utc"):
            stored_failure = _parse_utc(request["failed_at_utc"], "stored failure time")
            if stored_failure != failed_at:
                raise EvaluationError("The supplied failure time does not match the preserved request record.")
        event = {
            "event_type": "usage_check",
            "request_fingerprint": fingerprint,
            "fixture_id": fixture_id,
            "attempt_kind": attempt_kind,
            "attempt_id": request.get("attempt_id") or f"legacy-{fingerprint[:16]}",
            "model": request.get("model"),
            "failure_at_utc": failed_at.isoformat(),
            "checked_at_utc": checked_at.isoformat(),
            "platform_mtd_usd": str(amount),
            "provisional_reserved_usd": request.get("reserved_estimate_usd"),
            "request_id": request.get("request_id"),
            "status": "observed_only",
        }
        events.append(event)
        _write_json_atomic(path, ledger)
    return event


def record_unattributed_spend_hold(*, fixture_id, attempt_kind, failure_at_utc, now=None):
    """Append the unresolved-cost limitation while preserving the stop and provisional reserve."""
    failed_at = _parse_utc(failure_at_utc, "--failure-at-utc")
    path = _ledger_path(failed_at)
    with _ledger_lock(path):
        ledger = _load_recovery_ledger(path)
        request, fingerprint = _find_unknown_request(ledger, fixture_id, attempt_kind)
        checks = sorted((event for event in ledger.get("reconciliation_events", [])
                         if event.get("request_fingerprint") == fingerprint
                         and event.get("event_type") == "usage_check"),
                        key=lambda event: _parse_utc(event["checked_at_utc"], "stored check time"))
        if len(checks) < 2:
            raise EvaluationError("Two separate Usage checks are required before recording an attribution limit.")
        ledger.setdefault("reconciliation_events", []).append({
            "event_type": "unattributed_cost_hold",
            "request_fingerprint": fingerprint,
            "fixture_id": fixture_id,
            "attempt_kind": attempt_kind,
            "attempt_id": request.get("attempt_id") or f"legacy-{fingerprint[:16]}",
            "model": request.get("model"),
            "failure_at_utc": failed_at.isoformat(),
            "first_check_at_utc": checks[0]["checked_at_utc"],
            "latest_check_at_utc": checks[-1]["checked_at_utc"],
            "observed_monthly_amounts_usd": [check.get("platform_mtd_usd") for check in checks],
            "provisional_reserved_usd": request.get("provisional_reserved_usd", request.get("reserved_estimate_usd")),
            "status": "held_cost_not_individually_attributable",
            "api_requests": 0,
        })
        _write_json_atomic(path, ledger)
    return ledger["reconciliation_events"][-1]


def release_unknown_spend(*, fixture_id, attempt_kind, failure_at_utc, recovery_approved_at_utc,
                          confirmed_request_cost_usd, attribution_reference, now=None):
    """Release the local stop only with two delayed checks, attributable cost, and explicit approval."""
    failed_at = _parse_utc(failure_at_utc, "--failure-at-utc")
    approved_at = _parse_utc(recovery_approved_at_utc, "--recovery-approved-at-utc")
    if approved_at > _utc_now() + timedelta(seconds=60):
        raise EvaluationError("Recovery approval time cannot be in the future.")
    try:
        confirmed_cost = _money(confirmed_request_cost_usd)
    except Exception as exc:
        raise EvaluationError("--confirmed-request-cost-usd must be a nonnegative decimal USD amount.") from exc
    if confirmed_cost < 0:
        raise EvaluationError("--confirmed-request-cost-usd must be a nonnegative decimal USD amount.")
    if not isinstance(attribution_reference, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", attribution_reference):
        raise EvaluationError("A safe, nonsecret attribution reference is required to release unknown spend.")

    path = _ledger_path(failed_at)
    with _ledger_lock(path):
        ledger = _load_recovery_ledger(path)
        request, fingerprint = _find_unknown_request(ledger, fixture_id, attempt_kind)
        if request.get("failed_at_utc") and _parse_utc(request["failed_at_utc"], "stored failure time") != failed_at:
            raise EvaluationError("The supplied failure time does not match the preserved request record.")
        events = ledger.setdefault("reconciliation_events", [])
        checks = sorted((event for event in events if event.get("request_fingerprint") == fingerprint
                         and event.get("event_type") == "usage_check"),
                        key=lambda event: _parse_utc(event["checked_at_utc"], "stored check time"))
        if len(checks) < 2:
            raise EvaluationError("Two separate Usage checks are required before recovery.")
        first_at = _parse_utc(checks[0]["checked_at_utc"], "stored check time")
        last_at = _parse_utc(checks[-1]["checked_at_utc"], "stored check time")
        if first_at < failed_at + timedelta(hours=24) or last_at <= first_at:
            raise EvaluationError("The required 24-hour delay and a later independent check are not satisfied.")
        if approved_at < last_at:
            raise EvaluationError("Explicit recovery approval must be recorded after the latest Usage check.")
        if (datetime.now(timezone.utc) - last_at).total_seconds() > 600:
            raise EvaluationError("The latest Usage check is older than 10 minutes; record a new offline check first.")
        if checks[-1].get("platform_mtd_usd") != checks[-2].get("platform_mtd_usd"):
            raise EvaluationError("Usage changed between checks; individual request cost cannot be safely attributed.")
        if any(event.get("event_type") == "recovery_approved" and event.get("request_fingerprint") == fingerprint
               for event in events):
            raise EvaluationError("This failed request already has a recovery record.")

        reserved = _money(request.get("reserved_estimate_usd", "0"))
        resolution = {
            "event_type": "recovery_approved",
            "request_fingerprint": fingerprint,
            "fixture_id": fixture_id,
            "attempt_kind": attempt_kind,
            "attempt_id": request.get("attempt_id") or f"legacy-{fingerprint[:16]}",
            "model": request.get("model"),
            "failure_at_utc": failed_at.isoformat(),
            "first_check_at_utc": first_at.isoformat(),
            "latest_check_at_utc": last_at.isoformat(),
            "platform_mtd_usd": checks[-1]["platform_mtd_usd"],
            "confirmed_request_cost_usd": str(confirmed_cost),
            "attribution_reference": attribution_reference,
            "recovery_approved_at_utc": approved_at.isoformat(),
            "provisional_reserved_usd": str(reserved),
            "status": "resolved_attributed_cost",
            "api_requests": 0,
        }
        events.append(resolution)
        ledger["unknown_spend"] = False
        ledger["provisional_reserved_usd_total"] = "0"
        ledger["dashboard_baseline_usd"] = str(max(_money(checks[-1]["platform_mtd_usd"]),
                                                       _money(ledger.get("dashboard_baseline_usd", "0"))))
        # Keep the explicitly attributed charge in the local spend guard until a later dashboard check.
        ledger["estimated_since_dashboard_check_usd"] = str(confirmed_cost)
        ledger["estimated_usd"] = str(_money(Decimal(ledger.get("estimated_usd", "0")) + confirmed_cost))
        ledger["last_usage_checked_at"] = last_at.isoformat()
        _write_json_atomic(path, ledger)
    return resolution


_SAFE_DIAGNOSTIC_PATTERNS = {
    "error_type": re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z"),
    "error_code": re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z"),
    "error_param": re.compile(r"[A-Za-z0-9_.:\-\[\]]{1,128}\Z"),
    "request_id": re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z"),
}


def _safe_diagnostic_value(name, value):
    if not isinstance(value, str) or not _SAFE_DIAGNOSTIC_PATTERNS[name].fullmatch(value):
        return None
    return value


def _classify_api_error(status, error):
    if not isinstance(error, dict):
        return "判定不能"
    if status in (401, 403):
        return "認証・権限エラー"
    if status == 429:
        return "利用制限エラー"
    if 400 <= status < 500:
        return "APIクライアントエラー"
    if status >= 500:
        return "APIサーバーエラー"
    if error.get("type") or error.get("code"):
        return "APIエラー"
    return "判定不能"


def _extract_api_error_details(body, status, request_id=None):
    details = {
        "category": "判定不能",
        "error_type": None,
        "error_code": None,
        "error_param": None,
        "request_id": _safe_diagnostic_value("request_id", request_id),
    }
    try:
        value = json.loads(body.decode("utf-8"))
        error = value.get("error") if isinstance(value, dict) else None
        if isinstance(error, dict):
            details["error_type"] = _safe_diagnostic_value("error_type", error.get("type"))
            details["error_code"] = _safe_diagnostic_value("error_code", error.get("code"))
            details["error_param"] = _safe_diagnostic_value("error_param", error.get("param"))
            details["category"] = _classify_api_error(status, error)
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
        pass
    return details


def send_request(body, *, api_key, project_id, opener: Callable = urllib.request.urlopen):
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        API_ENDPOINT,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "OpenAI-Project": project_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "project-a-meal-menu-eval/1.0",
        },
        method="POST",
    )
    started = time.monotonic()
    try:
        response = opener(request, timeout=TIMEOUT_SECONDS)
        with response:
            response_bytes = response.read()
            headers = response.headers
        parsed = json.loads(response_bytes.decode("utf-8"))
        return parsed, _safe_diagnostic_value("request_id", headers.get("x-request-id")), int((time.monotonic() - started) * 1000)
    except urllib.error.HTTPError as exc:
        headers = getattr(exc, "headers", None) or {}
        try:
            error_body = exc.read(8192)
        finally:
            exc.close()
        details = _extract_api_error_details(error_body, exc.code, headers.get("x-request-id"))
        raise ResponseFailure(exc.code, **details) from None
    except urllib.error.URLError as exc:
        # Do not retry. The request might have reached OpenAI before the connection failed.
        reason = type(exc.reason).__name__ if exc.reason is not None else "network_error"
        safe_reason = reason if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", reason) else "判定不能"
        raise ResponseFailure("unknown", safe_reason) from None
    except TimeoutError:
        raise ResponseFailure("unknown", "timeout") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ResponseFailure("invalid", "invalid_response_json") from None


def _check_attempt_rules(ledger, fixture_id, attempt_kind):
    if ledger["request_count"] >= MAX_REQUESTS:
        raise EvaluationError("The evaluation-wide 48-request ceiling has been reached.")
    _record_attempt(ledger, fixture_id, attempt_kind)


def run_one(*, fixture_id, attempt_kind, platform_mtd, usage_checked_at, budget_hard_limit_verified,
            model_access_verified, api_key=None, project_id=None, opener=urllib.request.urlopen, now=None):
    if not budget_hard_limit_verified:
        raise EvaluationError("Confirm the evaluation project's $5 monthly hard limit in the platform before running.")
    if not model_access_verified:
        raise EvaluationError("Confirm this project can use the selected model in the platform before running.")
    if not api_key or not project_id:
        raise EvaluationError("OPENAI_API_KEY and OPENAI_PROJECT_ID must be set in the environment.")
    checked_at = _parse_timestamp(usage_checked_at)
    fixture, gold, fixture_path = _get_fixture(fixture_id)
    model = MODEL_FOR_KIND[attempt_kind]
    reserve, estimated_input_tokens = estimate_worst_case_usd(model, fixture_path.stat().st_size)
    body = build_request_body(model, fixture, fixture_path)
    if body.get("store") is not False or "file_data" not in str(body) and fixture["format"] == "pdf":
        raise EvaluationError("Privacy/request-shape guard failed; no API call made.")
    ledger_path = _ledger_path(now)
    with _ledger_lock(ledger_path):
        _assert_no_unresolved_ledgers(ledger_path)
        ledger = _read_ledger(ledger_path, now)
        _check_attempt_rules(ledger, fixture_id, attempt_kind)
        effective_spend = _dashboard_spend(ledger, platform_mtd, checked_at)
        if effective_spend >= API_HARD_LIMIT_USD:
            raise EvaluationError("The verified project spend is already at or above its $5 hard limit.")
        projected = effective_spend + reserve
        if projected >= LOCAL_STOP_USD:
            raise EvaluationError("The next request's conservative estimate would reach the local $4 stop.")
        if projected >= LOCAL_WARNING_USD:
            warning = "Warning: the next request may bring project usage to or above the local $3 warning level."
        else:
            warning = None

        attempt_number = ledger["fixture_attempts"][fixture_id][attempt_kind]
        request_record = {
            "attempt_id": uuid.uuid4().hex,
            "fixture_id": fixture_id,
            "attempt_kind": attempt_kind,
            "model": model,
            "reserved_estimate_usd": str(reserve),
            "provisional_reserved_usd": str(reserve),
            "checked_at_utc": checked_at.isoformat(),
            "status": "in_progress",
        }
        ledger["request_count"] += 1
        ledger["request_records"].append(request_record)
        ledger["unknown_spend"] = True
        ledger["provisional_reserved_usd_total"] = str(sum(
            (Decimal(item.get("provisional_reserved_usd", "0")) for item in ledger["request_records"]
             if item.get("status") in ("in_progress", "unknown_spend")), Decimal("0")
        ))
        _write_json_atomic(ledger_path, ledger)
        try:
            response, request_id, elapsed_ms = send_request(body, api_key=api_key, project_id=project_id, opener=opener)
            records = parse_structured_output(response)
            usage = response.get("usage") or {}
            actual_estimate = estimate_actual_usd(model, usage)
            if actual_estimate is None:
                raise ResponseFailure("invalid", "missing_usage")
            metrics, row_details = score_records(gold["records"], records)
        except Exception as exc:
            ledger["unknown_spend"] = True
            request_record.update({
                "status": "unknown_spend",
                "failed_at_utc": _utc_now().isoformat(),
                "error_type": type(exc).__name__,
                "category": "判定不能",
            })
            if isinstance(exc, ResponseFailure):
                request_record.update(exc.safe_diagnostics())
            _write_json_atomic(ledger_path, ledger)
            if isinstance(exc, EvaluationError):
                raise
            raise EvaluationError("Request outcome could not be verified; stop and reconcile usage before any retry.") from None

        ledger["estimated_usd"] = str(Decimal(ledger.get("estimated_usd", "0")) + actual_estimate)
        ledger["estimated_since_dashboard_check_usd"] = str(
            Decimal(ledger.get("estimated_since_dashboard_check_usd", "0")) + actual_estimate
        )
        ledger["unknown_spend"] = False
        ledger["provisional_reserved_usd_total"] = "0"
        request_record.update({
            "status": "completed",
            "response_id": response.get("id"),
            "request_id": request_id,
            "elapsed_ms": elapsed_ms,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cached_input_tokens": ((usage.get("input_tokens_details") or {}).get("cached_tokens")),
            "estimated_cost_usd": str(actual_estimate),
        })
        total_after = Decimal(ledger["dashboard_baseline_usd"]) + Decimal(ledger["estimated_since_dashboard_check_usd"])
        request_record["local_warning_reached"] = total_after >= LOCAL_WARNING_USD
        _write_json_atomic(ledger_path, ledger)
        result = {
            "status": "completed",
            "evaluation_class": "formal_initial" if attempt_kind == "initial" else "recovery_reference",
            "fixture_id": fixture_id,
            "fixture_filename": fixture["filename"],
            "model": model,
            "attempt_kind": attempt_kind,
            "attempt_number_for_kind": attempt_number,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha256": PROMPT_SHA256,
            "schema_version": SCHEMA_VERSION,
            "api_endpoint": API_ENDPOINT,
            "store": False,
            "files_api_used": False,
            "detail": "high",
            "timeout_seconds": TIMEOUT_SECONDS,
            "elapsed_ms": elapsed_ms,
            "response_id": response.get("id"),
            "request_id": request_id,
            "usage": {
                "input_tokens": usage.get("input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "cached_input_tokens": ((usage.get("input_tokens_details") or {}).get("cached_tokens")),
                "reasoning_output_tokens": ((usage.get("output_tokens_details") or {}).get("reasoning_tokens")),
            },
            "estimated_api_cost_usd": str(actual_estimate),
            "billing_invoice_amount_known": False,
            "platform_dashboard_spend_at_check_usd": str(_money(platform_mtd)),
            "local_month_estimated_usd": ledger["estimated_usd"],
            "extracted_records": records,
            "metrics": metrics,
            "row_details": row_details,
        }
        RESULT_DIR = RESULTS_DIR / _month_key(now)
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        result_file = RESULT_DIR / f"{fixture_id}-{model}-{attempt_kind}-{attempt_number:02d}.json"
        _write_json_atomic(result_file, result)
    return result, warning


def preflight_summary():
    manifest, _gold = _load_fixture_data()
    total_bytes = sum(item["size_bytes"] for item in manifest["fixtures"])
    initial_model = MODEL_FOR_KIND["initial"]
    comparison_model = MODEL_FOR_KIND["mini"]
    initial_reserve = sum(estimate_worst_case_usd(initial_model, item["size_bytes"])[0] for item in manifest["fixtures"])
    comparison_reserve = sum(estimate_worst_case_usd(comparison_model, item["size_bytes"])[0] for item in manifest["fixtures"])
    return {
        "fixture_count": len(manifest["fixtures"]),
        "category_counts": manifest["category_counts"],
        "total_bytes": total_bytes,
        "max_file_bytes": max(item["size_bytes"] for item in manifest["fixtures"]),
        "pdf_max_pages": max(item["page_count"] or 0 for item in manifest["fixtures"]),
        "initial_model": initial_model,
        "initial_model_first_pass_worst_case_reserve_usd": str(_money(initial_reserve)),
        "comparison_model": comparison_model,
        "comparison_model_all_fixtures_worst_case_reserve_usd": str(_money(comparison_reserve)),
        "network_used": False,
        "api_requests": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Send exactly one paid Responses API request. Default mode is offline.")
    parser.add_argument("--summarize", action="store_true", help="Aggregate saved fixture results offline; never sends an API request.")
    parser.add_argument("--recovery-reference", action="store_true",
                        help="Summarize MM-AI-01 retry plus MM-AI-02..12 initial results as nonformal reference only.")
    parser.add_argument("--reference-retry-number", type=int, choices=(1, 2),
                        help="Explicit MM-AI-01 retry number for --recovery-reference.")
    parser.add_argument("--reconcile-check", action="store_true", help="Append one manually observed Usage checkpoint; offline only.")
    parser.add_argument("--record-unattributed-hold", action="store_true", help="Record that the failed request cost cannot be attributed; keeps the API stop.")
    parser.add_argument("--release-unknown-spend", action="store_true", help="Record an approved offline reconciliation; never sends an API request.")
    parser.add_argument("--fixture-id", help="One fixed fixture ID; required for an explicit single-request run.")
    parser.add_argument("--attempt-kind", choices=tuple(MODEL_FOR_KIND), default="initial")
    parser.add_argument("--summary-attempt-number", type=int, choices=(1, 2), default=1,
                        help="Which saved retry round to summarize (initial and mini only allow 1).")
    parser.add_argument("--review-candidate", action="append", default=[],
                        help="Human disposition: CANDIDATE_ID=confirmed or CANDIDATE_ID=not_critical; repeat as needed.")
    parser.add_argument("--reason", help="Required explanation for a retry or Mini comparison.")
    parser.add_argument("--platform-mtd-usd", help="Current project month-to-date spend read from the Usage dashboard.")
    parser.add_argument("--usage-checked-at", help="UTC ISO-8601 timestamp for that dashboard check.")
    parser.add_argument("--failure-at-utc", help="UTC timestamp of the failed request being reconciled.")
    parser.add_argument("--checked-at-utc", help="UTC timestamp of this manually observed Usage check.")
    parser.add_argument("--recovery-approved-at-utc", help="UTC timestamp of explicit user recovery approval.")
    parser.add_argument("--confirmed-request-cost-usd", help="Exact request cost attributable from platform evidence.")
    parser.add_argument("--attribution-reference", help="Nonsecret reference to the evidence for the exact request cost.")
    parser.add_argument("--budget-hard-limit-verified", action="store_true", help="Assert the dedicated project has $5/month and Enforce a hard limit enabled.")
    parser.add_argument("--model-access-verified", action="store_true", help="Assert the dedicated project currently permits the requested model.")
    args = parser.parse_args(argv)
    try:
        if args.summarize and args.execute:
            raise EvaluationError("--summarize and --execute cannot be combined.")
        if args.reference_retry_number is not None and not args.recovery_reference:
            raise EvaluationError("--reference-retry-number is only valid with --recovery-reference.")
        if args.recovery_reference and not args.summarize:
            raise EvaluationError("--recovery-reference requires offline --summarize mode.")
        recovery_modes = (args.reconcile_check, args.record_unattributed_hold, args.release_unknown_spend)
        if any(recovery_modes):
            if sum(bool(mode) for mode in recovery_modes) != 1:
                raise EvaluationError("Choose exactly one offline recovery operation.")
            if args.execute or args.summarize or args.review_candidate or args.reason or args.usage_checked_at:
                raise EvaluationError("Offline recovery options cannot be combined with API, summary, or retry options.")
            if not args.fixture_id or not args.failure_at_utc:
                raise EvaluationError("Offline recovery requires --fixture-id and --failure-at-utc.")
            if args.reconcile_check:
                if args.checked_at_utc is None or args.platform_mtd_usd is None:
                    raise EvaluationError("A Usage checkpoint requires --checked-at-utc and --platform-mtd-usd.")
                event = append_usage_checkpoint(
                    fixture_id=args.fixture_id, attempt_kind=args.attempt_kind,
                    failure_at_utc=args.failure_at_utc, platform_mtd=args.platform_mtd_usd,
                    checked_at_utc=args.checked_at_utc,
                )
            elif args.record_unattributed_hold:
                event = record_unattributed_spend_hold(
                    fixture_id=args.fixture_id, attempt_kind=args.attempt_kind,
                    failure_at_utc=args.failure_at_utc,
                )
            else:
                if (args.recovery_approved_at_utc is None or args.confirmed_request_cost_usd is None
                        or args.attribution_reference is None):
                    raise EvaluationError("Recovery requires explicit approval time, attributable request cost, and evidence reference.")
                event = release_unknown_spend(
                    fixture_id=args.fixture_id, attempt_kind=args.attempt_kind,
                    failure_at_utc=args.failure_at_utc,
                    recovery_approved_at_utc=args.recovery_approved_at_utc,
                    confirmed_request_cost_usd=args.confirmed_request_cost_usd,
                    attribution_reference=args.attribution_reference,
                )
            print(json.dumps({"network_used": False, "api_requests": 0, "event": event}, ensure_ascii=False, indent=2))
            return 0
        if args.summarize:
            if args.fixture_id or args.reason or args.platform_mtd_usd is not None:
                raise EvaluationError("Summary mode accepts saved results only; remove API execution arguments.")
            decisions = parse_review_decisions(args.review_candidate)
            if args.recovery_reference:
                if args.reference_retry_number is None:
                    raise EvaluationError("Select MM-AI-01's retry explicitly with --reference-retry-number 1|2.")
                if args.attempt_kind != "initial" or args.summary_attempt_number != 1:
                    raise EvaluationError("Recovery reference fixes MM-AI-02..12 to initial-01; use only --reference-retry-number for MM-AI-01.")
                results = load_recovery_reference_results(retry_attempt_number=args.reference_retry_number)
                summary = aggregate_recovery_reference_evaluation(
                    results, retry_attempt_number=args.reference_retry_number, review_decisions=decisions
                )
                created_at = _utc_now()
                summary_filename = (f"summary-recovery-reference-{MODEL_FOR_KIND['initial']}"
                                    f"-retry-{args.reference_retry_number:02d}-{created_at:%Y%m%dT%H%M%SZ}.json")
            else:
                results = load_saved_results(
                    attempt_kind=args.attempt_kind,
                    attempt_number=args.summary_attempt_number,
                )
                summary = aggregate_evaluation(results, review_decisions=decisions)
                created_at = _utc_now()
                summary_filename = (f"summary-{summary.get('model') or MODEL_FOR_KIND[args.attempt_kind]}"
                                   f"-{args.attempt_kind}-{args.summary_attempt_number:02d}.json")
            summary["summary_created_at_utc"] = created_at.isoformat()
            summary_dir = RESULTS_DIR / _month_key()
            summary_path = summary_dir / summary_filename
            if args.recovery_reference and summary_path.exists():
                raise EvaluationError("Refusing to overwrite an existing recovery reference summary.")
            _write_json_atomic(summary_path, summary)
            summary["summary_saved_to"] = str(summary_path.relative_to(ROOT))
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        if args.review_candidate:
            raise EvaluationError("--review-candidate is only valid with --summarize.")
        if not args.execute:
            print(json.dumps(preflight_summary(), ensure_ascii=False, indent=2))
            return 0
        if not args.fixture_id:
            raise EvaluationError("--fixture-id is required; each paid call is one explicit request.")
        if args.attempt_kind != "initial" and not args.reason:
            raise EvaluationError("--reason is required for a retry or Mini comparison.")
        if args.platform_mtd_usd is None:
            raise EvaluationError("Read the evaluation project's current monthly spend and pass --platform-mtd-usd.")
        try:
            platform_mtd = Decimal(args.platform_mtd_usd)
        except Exception as exc:
            raise EvaluationError("--platform-mtd-usd must be a nonnegative decimal USD amount.") from exc
        if platform_mtd < 0:
            raise EvaluationError("--platform-mtd-usd cannot be negative.")
        api_key = os.environ.get("OPENAI_API_KEY")
        project_id = os.environ.get("OPENAI_PROJECT_ID")
        result, warning = run_one(
            fixture_id=args.fixture_id,
            attempt_kind=args.attempt_kind,
            platform_mtd=platform_mtd,
            usage_checked_at=args.usage_checked_at,
            budget_hard_limit_verified=args.budget_hard_limit_verified,
            model_access_verified=args.model_access_verified,
            api_key=api_key,
            project_id=project_id,
        )
        if warning:
            print(warning, file=sys.stderr)
        print(json.dumps({
            "fixture_id": result["fixture_id"],
            "model": result["model"],
            "status": "completed",
            "metrics": result["metrics"],
            "estimated_api_cost_usd": result["estimated_api_cost_usd"],
            "billing_invoice_amount_known": False,
            "result_saved_to": str((RESULTS_DIR / _month_key() / f"{result['fixture_id']}-{result['model']}-{args.attempt_kind}-{result['attempt_number_for_kind']:02d}.json").relative_to(ROOT)),
        }, ensure_ascii=False, indent=2))
        return 0
    except ResponseFailure as exc:
        print(json.dumps(exc.safe_diagnostics(), ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    except EvaluationError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
