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
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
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
MODEL_FOR_KIND = {
    "initial": "gpt-5.6-luna",
    "retry": "gpt-5.6-luna",
    "mini": "gpt-5.4-mini",
}
PRICES_USD_PER_MILLION = {
    # Standard text-token rates checked against official OpenAI model pages on 2026-11-11.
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
    def __init__(self, status, category, request_id=None):
        self.status = status
        self.category = category
        self.request_id = request_id
        super().__init__(f"Responses API failed: status={status}, category={category}")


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


def _ledger_path(now=None):
    return RESULTS_DIR / f"usage-{_month_key(now)}.json"


def _default_ledger(now=None):
    return {
        "month_utc": _month_key(now),
        "request_count": 0,
        "estimated_usd": "0",
        "estimated_since_dashboard_check_usd": "0",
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
    if data.get("month_utc") != month:
        return _default_ledger(now)
    if data.get("unknown_spend"):
        raise EvaluationError("A previous request has unverified spend. Reconcile it in the Usage dashboard before continuing.")
    return data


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


def _extract_api_error_category(body):
    try:
        value = json.loads(body.decode("utf-8"))
        error = value.get("error") or {}
        return str(error.get("code") or error.get("type") or "api_error")[:80]
    except Exception:
        return "api_error"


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
        return parsed, headers.get("x-request-id"), int((time.monotonic() - started) * 1000)
    except urllib.error.HTTPError as exc:
        category = _extract_api_error_category(exc.read(8192))
        raise ResponseFailure(exc.code, category, exc.headers.get("x-request-id")) from None
    except urllib.error.URLError as exc:
        # Do not retry. The request might have reached OpenAI before the connection failed.
        reason = type(exc.reason).__name__ if exc.reason is not None else "network_error"
        raise ResponseFailure("unknown", reason) from None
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
            "fixture_id": fixture_id,
            "attempt_kind": attempt_kind,
            "model": model,
            "reserved_estimate_usd": str(reserve),
            "checked_at_utc": checked_at.isoformat(),
            "status": "in_progress",
        }
        ledger["request_count"] += 1
        ledger["request_records"].append(request_record)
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
            request_record.update({"status": "unknown_spend", "error_type": type(exc).__name__})
            _write_json_atomic(ledger_path, ledger)
            if isinstance(exc, EvaluationError):
                raise
            raise EvaluationError("Request outcome could not be verified; stop and reconcile usage before any retry.") from None

        ledger["estimated_usd"] = str(Decimal(ledger.get("estimated_usd", "0")) + actual_estimate)
        ledger["estimated_since_dashboard_check_usd"] = str(
            Decimal(ledger.get("estimated_since_dashboard_check_usd", "0")) + actual_estimate
        )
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
    luna_reserve = sum(estimate_worst_case_usd("gpt-5.6-luna", item["size_bytes"])[0] for item in manifest["fixtures"])
    mini_reserve = sum(estimate_worst_case_usd("gpt-5.4-mini", item["size_bytes"])[0] for item in manifest["fixtures"])
    return {
        "fixture_count": len(manifest["fixtures"]),
        "category_counts": manifest["category_counts"],
        "total_bytes": total_bytes,
        "max_file_bytes": max(item["size_bytes"] for item in manifest["fixtures"]),
        "pdf_max_pages": max(item["page_count"] or 0 for item in manifest["fixtures"]),
        "luna_first_pass_worst_case_reserve_usd": str(_money(luna_reserve)),
        "mini_all_fixtures_worst_case_reserve_usd": str(_money(mini_reserve)),
        "network_used": False,
        "api_requests": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Send exactly one paid Responses API request. Default mode is offline.")
    parser.add_argument("--fixture-id", help="One fixed fixture ID; required for an explicit single-request run.")
    parser.add_argument("--attempt-kind", choices=tuple(MODEL_FOR_KIND), default="initial")
    parser.add_argument("--reason", help="Required explanation for a retry or Mini comparison.")
    parser.add_argument("--platform-mtd-usd", help="Current project month-to-date spend read from the Usage dashboard.")
    parser.add_argument("--usage-checked-at", help="UTC ISO-8601 timestamp for that dashboard check.")
    parser.add_argument("--budget-hard-limit-verified", action="store_true", help="Assert the dedicated project has $5/month and Enforce a hard limit enabled.")
    parser.add_argument("--model-access-verified", action="store_true", help="Assert the dedicated project currently permits the requested model.")
    args = parser.parse_args(argv)
    try:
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
    except EvaluationError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
