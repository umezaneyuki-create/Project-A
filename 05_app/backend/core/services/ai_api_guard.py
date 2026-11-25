"""Shared offline-first cost and persistence guards for AI request flows.

Meal-menu evaluation remains the owner of fixture scoring. This module contains
only cross-flow spend primitives and atomic ledger mechanics.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

if os.name != "nt":
    import fcntl


PRICES_USD_PER_MILLION = {
    "gpt-6-luna": {"input": Decimal("0.10"), "cached_input": Decimal("0.01"), "output": Decimal("0.50")},
    "gpt-5.6-luna": {"input": Decimal("0.20"), "cached_input": Decimal("0.02"), "output": Decimal("1.20")},
    "gpt-5.4-mini": {"input": Decimal("0.75"), "cached_input": Decimal("0.075"), "output": Decimal("4.50")},
}
MAX_ERROR_BODY_BYTES = 8192


class EvaluationError(Exception):
    """Fail-closed guard error with no secret or source data."""


def money(value):
    return Decimal(str(value)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def parse_timestamp(value, now=None):
    if not value:
        raise EvaluationError("--usage-checked-at is required and must be a recent UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise EvaluationError("--usage-checked-at must be ISO-8601 with a UTC offset.") from exc
    if parsed.tzinfo is None:
        raise EvaluationError("--usage-checked-at must include a UTC offset.")
    parsed = parsed.astimezone(timezone.utc)
    now = now or datetime.now(timezone.utc)
    age_seconds = (now.astimezone(timezone.utc) - parsed).total_seconds()
    if age_seconds < -60 or age_seconds > 600:
        raise EvaluationError("The project usage check must be no more than 10 minutes old.")
    return parsed


def unresolved_reserve_total(ledger):
    try:
        total = Decimal("0")
        records = ledger.get("request_records", [])
        if not isinstance(records, list):
            raise ValueError
        for item in records:
            if item.get("status") in ("in_progress", "unknown_spend"):
                reserve = Decimal(str(item.get("provisional_reserved_usd", item.get("reserved_estimate_usd", "0"))))
                if not reserve.is_finite() or reserve < 0:
                    raise ValueError
                total += reserve
        return total
    except Exception as exc:
        raise EvaluationError("The unresolved-spend reserve is invalid; stopping without an API call.") from exc


def estimate_actual_usd(model, usage):
    if model not in PRICES_USD_PER_MILLION:
        raise EvaluationError("No verified rate card exists for the requested model.")
    if not isinstance(usage, dict):
        return None
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    # bool is an int subclass; reject it explicitly. Invalid usage is unknown.
    if type(input_tokens) is not int or type(output_tokens) is not int or input_tokens < 0 or output_tokens < 0:
        return None
    details = usage.get("input_tokens_details") or {}
    if not isinstance(details, dict):
        return None
    cached = details.get("cached_tokens", 0)
    if type(cached) is not int or cached < 0 or cached > input_tokens:
        return None
    rates = PRICES_USD_PER_MILLION[model]
    ordinary = input_tokens - cached
    amount = (Decimal(ordinary) * rates["input"] + Decimal(cached) * rates["cached_input"]
              + Decimal(output_tokens) * rates["output"]) / Decimal(1_000_000)
    if input_tokens > 272_000:
        amount = (Decimal(ordinary) * rates["input"] * 2 + Decimal(cached) * rates["cached_input"] * 2
                  + Decimal(output_tokens) * rates["output"] * Decimal("1.5")) / Decimal(1_000_000)
    return money(amount)


def dashboard_spend(ledger, platform_mtd, checked_at):
    actual = money(platform_mtd)
    old_estimate = Decimal(ledger.get("estimated_since_dashboard_check_usd", "0"))
    old_baseline = Decimal(ledger.get("dashboard_baseline_usd", "0"))
    conservative = max(actual, old_baseline + old_estimate)
    ledger["dashboard_baseline_usd"] = str(conservative)
    ledger["estimated_since_dashboard_check_usd"] = "0"
    ledger["last_usage_checked_at"] = checked_at.isoformat()
    return conservative


def write_json_atomic(path, data):
    path = Path(path)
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
def ledger_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with open(lock_path, "a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0, os.SEEK_END)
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


def assert_no_unresolved_ledgers(results_dir, current_path):
    for path in Path(results_dir).glob("usage-????-??.json"):
        if path == Path(current_path):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError("A prior Usage ledger is unreadable; stopping without an API call.") from exc
        if not isinstance(data, dict):
            raise EvaluationError("A prior Usage ledger is invalid; stopping without an API call.")
        if data.get("unknown_spend"):
            raise EvaluationError("A prior month has unverified spend. Reconcile it before any API call.")


def validate_notebook_initial_ledger(ledger):
    """Require the exact DEC-199 state approved for the separate notebook exception."""
    records = ledger.get("request_records")
    if (not isinstance(records, list) or ledger.get("request_count") != 4
            or len(records) != 4 or ledger.get("unknown_spend") is not True
            or ledger.get("limited_exception_request_count") != 2):
        raise EvaluationError("The preserved DEC-199 ledger does not match the approved one-shot starting state.")
    unresolved = [row for row in records if isinstance(row, dict)
                  and row.get("status") in ("in_progress", "unknown_spend")]
    if len(unresolved) != 3 or any(row.get("status") != "unknown_spend" for row in unresolved):
        raise EvaluationError("The preserved unknown-spend records differ from the approved state.")
    initial = [row for row in records if row.get("fixture_id") == "MM-AI-01"
               and row.get("attempt_kind") == "initial" and not row.get("round_id")]
    retry = [row for row in records if row.get("fixture_id") == "MM-AI-01"
             and row.get("attempt_kind") == "retry"]
    r2 = [row for row in records if row.get("round_id") == "DEC196-R2"]
    mm02 = [row for row in records if row.get("fixture_id") == "MM-AI-02"
            and row.get("attempt_kind") == "initial"]
    if (len(initial) != 1 or initial[0].get("status") != "unknown_spend"
            or initial[0].get("model") != "gpt-6-luna" or initial[0].get("limited_exception") is True):
        raise EvaluationError("The preserved MM-AI-01 initial failure record differs from the approved state.")
    if (len(retry) != 1 or retry[0].get("status") != "unknown_spend"
            or retry[0].get("model") != "gpt-6-luna" or retry[0].get("http_status") != 400
            or retry[0].get("limited_exception") is not True or retry[0].get("limited_exception_sequence") != 1):
        raise EvaluationError("The preserved MM-AI-01 retry failure record differs from the approved state.")
    if (len(r2) != 1 or r2[0].get("fixture_id") != "MM-AI-01"
            or r2[0].get("status") != "unknown_spend" or r2[0].get("model") != "gpt-6-luna"):
        raise EvaluationError("The preserved DEC196-R2 unknown-spend record differs from the approved state.")
    if (len(mm02) != 1 or mm02[0].get("status") != "completed"
            or mm02[0].get("model") != "gpt-6-luna" or mm02[0].get("limited_exception") is not True
            or mm02[0].get("limited_exception_sequence") != 2):
        raise EvaluationError("The preserved MM-AI-02 success record is missing.")
    try:
        actual = unresolved_reserve_total(ledger)
        recorded = Decimal(str(ledger.get("provisional_reserved_usd_total")))
        if not recorded.is_finite() or actual != recorded or recorded != Decimal("0.068178"):
            raise ValueError
    except Exception as exc:
        raise EvaluationError("The preserved reserve does not match the approved DEC-199 state.") from exc
    return ledger


def validate_step_f_initial_ledger(ledger):
    """Accept only the preserved DEC-199 history plus the completed STEP E request."""
    records = ledger.get("request_records")
    if not isinstance(records, list) or len(records) != 5 or ledger.get("request_count") != 5:
        raise EvaluationError("STEP F requires the exact five-record starting state.")
    previous = dict(ledger, request_count=4, request_records=records[:4])
    validate_notebook_initial_ledger(previous)
    expected = {"flow": "notebook_once", "one_time_approval_id": "NB-AI-20261125-01",
                "status": "completed", "api_outcome": "completed", "db_outcome": "created_private_draft",
                "api_requests": 1, "actual_usd": "0.000042", "model": "gpt-6-luna",
                "actor_id": "2", "facility_user_id": "1", "target_date": "2026-11-07"}
    row = records[4]
    if not isinstance(row, dict) or any(row.get(k) != v for k, v in expected.items()):
        raise EvaluationError("STEP E completion record does not match the approved state.")
    try:
        if (Decimal(str(row.get("provisional_reserved_usd"))) != 0
                or Decimal(str(ledger.get("estimated_usd"))) != Decimal("0.000361")
                or Decimal(str(ledger.get("estimated_since_dashboard_check_usd"))) != Decimal("0.000042")
                or Decimal(str(ledger.get("dashboard_baseline_usd"))) != Decimal("0.000319")):
            raise ValueError
    except Exception as exc:
        raise EvaluationError("STEP F ledger totals do not match the approved state.") from exc
    return ledger


def reserve_notebook_request(path, *, context, now=None):
    """Persist the one-time approval and conservative reserve before any network call."""
    try:
        reserve = money(context["estimated_usd"])
        mtd = money(context["platform_mtd_usd"])
        usage_at = parse_timestamp(context["usage_checked_at"], now=now)
    except (KeyError, TypeError, ValueError) as exc:
        raise EvaluationError("One-time preflight values are incomplete or invalid.") from exc
    if not reserve.is_finite() or reserve <= 0 or reserve > Decimal("0.05"):
        raise EvaluationError("The request estimate must be positive and no more than $0.05.")
    if not mtd.is_finite() or mtd < 0:
        raise EvaluationError("The verified Project Usage amount is invalid.")
    if context.get("hard_limit_verified") is not True or context.get("model_access_verified") is not True:
        raise EvaluationError("Project hard limit and model access must be verified before the request.")
    if context.get("project_id_match") is not True:
        raise EvaluationError("The configured Project ID does not match the approved evaluation Project.")
    if context.get("model") != "gpt-6-luna":
        raise EvaluationError("The one-time request is fixed to the approved gpt-6-luna model.")
    approval_id = context.get("approval_id")
    if not isinstance(approval_id, str) or not (8 <= len(approval_id) <= 128):
        raise EvaluationError("A one-time approval identifier is required.")
    if not context.get("actor_id") or not context.get("facility_user_id"):
        raise EvaluationError("An authorized staff actor and synthetic user are required.")

    with ledger_lock(path):
        try:
            ledger = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError("The shared Usage ledger is unreadable; no API call was made.") from exc
        if context.get("step_f") is True:
            if (str(context.get("actor_id")) != "2" or str(context.get("facility_user_id")) != "6"
                    or str(context.get("target_date")) != "2026-11-25"
                    or context.get("isolated_step_f_verified") is not True):
                raise EvaluationError("STEP F target does not match the approved isolated environment.")
            validate_step_f_initial_ledger(ledger)
        else:
            validate_notebook_initial_ledger(ledger)
        if ledger.get("month_utc") != usage_at.strftime("%Y-%m"):
            raise EvaluationError("The one-time authorization cannot cross a Usage-ledger month boundary.")
        if ledger.get("request_count", 0) >= 48:
            raise EvaluationError("The cumulative evaluation request limit of 48 has been reached.")
        if any(row.get("one_time_approval_id") == approval_id for row in ledger["request_records"]):
            raise EvaluationError("This one-time approval has already been consumed.")
        if any(row.get("flow") == "notebook_once" and row.get("status") in ("in_progress", "unknown_spend")
               for row in ledger["request_records"]):
            raise EvaluationError("A prior notebook request has an unresolved outcome.")
        baseline = max(mtd, money(ledger.get("dashboard_baseline_usd", "0"))
                       + money(ledger.get("estimated_since_dashboard_check_usd", "0")))
        aggregate = baseline + unresolved_reserve_total(ledger) + reserve
        if aggregate >= Decimal("4.00"):
            raise EvaluationError("The local $4 stop threshold would be reached; no API call was made.")
        record = {
            "flow": "notebook_once", "one_time_approval_id": approval_id,
            "actor_id": str(context["actor_id"]), "facility_user_id": str(context["facility_user_id"]),
            "target_date": str(context["target_date"]), "model": "gpt-6-luna",
            "status": "in_progress", "requested_at_utc": (now or datetime.now(timezone.utc)).isoformat(),
            "usage_checked_at_utc": usage_at.isoformat(), "platform_mtd_usd": str(mtd),
            "estimated_usd": str(reserve), "provisional_reserved_usd": str(reserve),
            "api_requests": 1, "three_dollar_warning": aggregate >= Decimal("3.00"),
        }
        if context.get("step_f") is True:
            record["step_f"] = True
        ledger["request_records"].append(record)
        ledger["request_count"] += 1
        ledger["provisional_reserved_usd_total"] = str(unresolved_reserve_total(ledger))
        write_json_atomic(path, ledger)
        return record


def finalize_notebook_request(path, *, approval_id, usage, api_outcome, db_outcome="not_attempted"):
    """Record only bounded usage/status metadata; preserve historical unknown spend."""
    with ledger_lock(path):
        try:
            ledger = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvaluationError("The reserved Usage record is unreadable; do not retry or save a draft.") from exc
        rows = ledger.get("request_records")
        matches = [row for row in rows or [] if row.get("one_time_approval_id") == approval_id]
        if len(matches) != 1 or matches[0].get("status") != "in_progress":
            raise EvaluationError("The one-time Usage reservation is not uniquely in progress.")
        row = matches[0]
        actual = estimate_actual_usd("gpt-6-luna", usage)
        if actual is None or api_outcome != "completed":
            row.update(status="unknown_spend", api_outcome=api_outcome, db_outcome=db_outcome)
        else:
            row.update(status="completed", api_outcome="completed", db_outcome=db_outcome,
                       actual_usd=str(actual), provisional_reserved_usd="0")
            ledger["estimated_usd"] = str(money(ledger.get("estimated_usd", "0")) + actual)
            ledger["estimated_since_dashboard_check_usd"] = str(
                money(ledger.get("estimated_since_dashboard_check_usd", "0")) + actual)
        # The DEC-199 stop is deliberately not cleared, even after this request succeeds.
        ledger["unknown_spend"] = True
        ledger["provisional_reserved_usd_total"] = str(unresolved_reserve_total(ledger))
        write_json_atomic(path, ledger)
        return row


_SAFE_DIAGNOSTIC_PATTERNS = {
    "error_type": __import__("re").compile(r"[A-Za-z0-9_.:-]{1,64}\Z"),
    "error_code": __import__("re").compile(r"[A-Za-z0-9_.:-]{1,64}\Z"),
    "error_param": __import__("re").compile(r"[A-Za-z0-9_.:\-\[\]]{1,128}\Z"),
    "request_id": __import__("re").compile(r"[A-Za-z0-9_.:-]{1,128}\Z"),
}
_SAFE_HTTP_DIAGNOSTIC_ENUMS = {
    "response_content_type": {"json", "html", "text", "other", "missing"},
    "response_body_state": {"empty", "non_empty"},
    "response_utf8_decode": {"success", "failed"},
    "response_json_parse": {"success", "failed", "not_attempted"},
    "response_error_structure": {"error_object", "other_json", "not_json"},
}


def safe_diagnostic_value(name, value):
    pattern = _SAFE_DIAGNOSTIC_PATTERNS.get(name)
    return value if pattern is not None and isinstance(value, str) and pattern.fullmatch(value) else None


def safe_http_diagnostics(values):
    values = values if isinstance(values, dict) else {}
    safe = {}
    for name, allowed in _SAFE_HTTP_DIAGNOSTIC_ENUMS.items():
        value = values.get(name)
        safe[name] = value if isinstance(value, str) and value in allowed else (
            "not_attempted" if name == "response_json_parse" else
            "not_json" if name == "response_error_structure" else
            "missing" if name == "response_content_type" else None
        )
    count = values.get("response_body_bytes_observed")
    safe["response_body_bytes_observed"] = count if type(count) is int and 0 <= count <= MAX_ERROR_BODY_BYTES + 1 else 0
    safe["response_body_size_capped"] = values.get("response_body_size_capped") is True
    safe["request_id_present"] = values.get("request_id_present") is True
    safe["request_id_valid"] = values.get("request_id_valid") is True
    return safe
