"""Business Responses API contract and permanently disabled transmission boundary.

This module deliberately contains no HTTP client, socket use, key lookup, or
network-capable transport. Request construction and response handling are pure
operations so they can be checked offline before a separately approved send path.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import re
from typing import Any

from core.services.meal_menu_ai_adapter import MealMenuAIAdapterError
from core.services.meal_menu_ai_interface import (
    MealMenuReadRequest,
    MealMenuReadResult,
    read_meal_menu,
)
from core.services.meal_menu_ai_reader import (
    MealMenuAIReadFailure,
    prepare_mock_candidate_review,
)


OUTPUT_SCHEMA_NAME = "meal_menu_business_candidates"
BUSINESS_OUTPUT_SCHEMA = {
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
                    "meal_type": {
                        "type": ["string", "null"],
                        "enum": ["朝食", "昼食", "夕食", "おやつ", None],
                    },
                    "menu_content": {"type": ["string", "null"]},
                    "notes": {"type": ["string", "null"]},
                    "needs_review": {"type": "boolean"},
                    "review_reason": {"type": "string"},
                },
                "required": [
                    "target_date", "meal_type", "menu_content", "notes", "needs_review", "review_reason",
                ],
            },
        },
    },
    "required": ["records"],
}

_MIME_TYPES = {"pdf": "application/pdf", "jpeg": "image/jpeg", "png": "image/png"}
_MEAL_TYPES = frozenset(("朝食", "昼食", "夕食", "おやつ"))


class MealMenuAIAPIError(RuntimeError):
    """Sanitized API-contract error; never contains raw response or source text."""

    def __init__(self, category: str, *, http_status: int | None = None, spend_state: str = "unknown"):
        self.category = category
        self.http_status = http_status
        self.spend_state = spend_state
        super().__init__(category)


class MealMenuAITransmissionDisabled(MealMenuAIAPIError):
    """Raised on every attempted transmission in this implementation phase."""


@dataclass(frozen=True)
class MealMenuAISendPolicy:
    """Evidence required for a future send path; fields cannot enable one here."""

    model_id: str | None = None
    model_approved: bool = False
    business_budget_usd: Decimal | str | None = None
    business_budget_approved: bool = False
    unknown_spend: bool = True
    usage_amount_usd: Decimal | str | None = None
    usage_known: bool = False
    price_card_defined: bool = False


def build_responses_request(request: MealMenuReadRequest, *, model_id: str) -> dict[str, Any]:
    """Build a Responses API request body without opening a connection or mutating input."""

    if not isinstance(request, MealMenuReadRequest):
        raise MealMenuAIAPIError("invalid_read_request")
    if not isinstance(request.original_bytes, bytes) or not request.original_bytes:
        raise MealMenuAIAPIError("missing_original_bytes")
    if request.file_format not in _MIME_TYPES:
        raise MealMenuAIAPIError("unsupported_file_format")
    if not isinstance(request.filename, str) or not request.filename.strip():
        raise MealMenuAIAPIError("invalid_filename")
    if not isinstance(request.target_month, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", request.target_month):
        raise MealMenuAIAPIError("invalid_target_month")
    if not isinstance(model_id, str) or not model_id.strip():
        raise MealMenuAIAPIError("model_id_required")

    mime_type = _MIME_TYPES[request.file_format]
    data_uri = f"data:{mime_type};base64," + base64.b64encode(request.original_bytes).decode("ascii")
    if request.file_format == "pdf":
        media = {"type": "input_file", "filename": request.filename, "file_data": data_uri}
    else:
        media = {"type": "input_image", "image_url": data_uri, "detail": "high"}

    return {
        "model": model_id,
        "store": False,
        "input": [
            {
                "role": "developer",
                "content": [{
                    "type": "input_text",
                    "text": (
                        "献立表の原本から確認できる内容だけを候補として抽出してください。"
                        "推測で補完せず、判読困難または必須情報が不明な候補はneeds_reviewをtrueにし、"
                        "review_reasonに確認理由を記してください。複数理由は改行で区切ってください。"
                    ),
                }],
            },
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": f"対象年月は{request.target_month}です。"},
                    media,
                ],
            },
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": OUTPUT_SCHEMA_NAME,
                "strict": True,
                "schema": BUSINESS_OUTPUT_SCHEMA,
            },
        },
    }


def _policy_decimal(value: Decimal | str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() and result >= 0 else None


def assert_send_policy(
    policy: MealMenuAISendPolicy,
    *,
    explicit_send_approval: bool,
) -> None:
    """Fail closed for missing evidence, then unconditionally enforce this phase's no-send rule."""

    if not isinstance(policy, MealMenuAISendPolicy):
        raise MealMenuAIAPIError("send_policy_required")
    if policy.unknown_spend:
        raise MealMenuAIAPIError("unknown_spend_stop")
    if not policy.model_id or not policy.model_approved:
        raise MealMenuAIAPIError("model_not_approved")
    budget = _policy_decimal(policy.business_budget_usd)
    if budget is None or budget <= 0 or not policy.business_budget_approved:
        raise MealMenuAIAPIError("business_budget_not_approved")
    if not policy.usage_known or _policy_decimal(policy.usage_amount_usd) is None:
        raise MealMenuAIAPIError("usage_unknown")
    if not policy.price_card_defined:
        raise MealMenuAIAPIError("price_card_undefined")
    if not explicit_send_approval:
        raise MealMenuAIAPIError("explicit_send_approval_required")
    # Deliberately unconditional: no configuration, environment variable, or
    # caller-supplied transport can turn on sending in this release.
    raise MealMenuAITransmissionDisabled("transmission_disabled_in_offline_phase")


def send_responses_request(*, policy: MealMenuAISendPolicy, explicit_send_approval: bool) -> None:
    """The send boundary is intentionally inert and has no network implementation."""

    assert_send_policy(policy, explicit_send_approval=explicit_send_approval)


def _validate_records(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != {"records"} or not isinstance(payload["records"], list):
        raise MealMenuAIAPIError("invalid_json_structure")
    required = {
        "target_date", "meal_type", "menu_content", "notes", "needs_review", "review_reason",
    }
    for row in payload["records"]:
        if not isinstance(row, dict) or set(row) != required:
            raise MealMenuAIAPIError("invalid_candidate_structure")
        if row["target_date"] is not None and not isinstance(row["target_date"], str):
            raise MealMenuAIAPIError("invalid_target_date")
        if row["meal_type"] is not None and (
            not isinstance(row["meal_type"], str) or row["meal_type"] not in _MEAL_TYPES
        ):
            raise MealMenuAIAPIError("invalid_meal_type")
        if any(row[field] is not None and not isinstance(row[field], str) for field in ("menu_content", "notes")):
            raise MealMenuAIAPIError("invalid_candidate_text")
        if not isinstance(row["needs_review"], bool) or not isinstance(row["review_reason"], str):
            raise MealMenuAIAPIError("invalid_review_fields")
    return payload


def parse_responses_output(
    response: Any = None,
    *,
    http_status: int = 200,
    timed_out: bool = False,
    response_known: bool = True,
) -> dict[str, Any]:
    """Parse a simulated Responses API envelope; all failures retain unknown spend state."""

    if timed_out:
        raise MealMenuAIAPIError("timeout", spend_state="unknown")
    if not response_known:
        raise MealMenuAIAPIError("response_unknown", spend_state="unknown")
    if not isinstance(http_status, int) or not 200 <= http_status < 300:
        raise MealMenuAIAPIError("http_error", http_status=http_status if isinstance(http_status, int) else None)
    if not isinstance(response, dict):
        raise MealMenuAIAPIError("invalid_response_envelope")
    if response.get("status") == "incomplete":
        raise MealMenuAIAPIError("incomplete_output")
    if response.get("status") != "completed":
        raise MealMenuAIAPIError("response_not_completed")

    output = response.get("output")
    if not isinstance(output, list):
        raise MealMenuAIAPIError("invalid_response_envelope")
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        if item.get("status") != "completed":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            raise MealMenuAIAPIError("invalid_response_envelope")
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "refusal":
                raise MealMenuAIAPIError("refusal")
            if part.get("type") == "output_text":
                try:
                    payload = json.loads(part.get("text"))
                except (TypeError, json.JSONDecodeError):
                    raise MealMenuAIAPIError("invalid_output_json") from None
                return _validate_records(payload)
    raise MealMenuAIAPIError("missing_output_text")


def read_result_from_mock_response(
    request: MealMenuReadRequest,
    response: Any = None,
    *,
    http_status: int = 200,
    timed_out: bool = False,
    response_known: bool = True,
) -> MealMenuReadResult:
    """Feed a simulated API envelope through the existing interface and B-3A adapter."""

    payload = parse_responses_output(
        response,
        http_status=http_status,
        timed_out=timed_out,
        response_known=response_known,
    )
    try:
        return read_meal_menu(request, response_provider=lambda _request: payload)
    except MealMenuAIReadFailure:
        raise MealMenuAIAPIError("invalid_candidate_value") from None
    except MealMenuAIAdapterError:
        raise MealMenuAIAPIError("invalid_candidate_value") from None


def prepare_review_from_mock_response(
    source_request: MealMenuReadRequest,
    *,
    review_request,
    response: Any = None,
    http_status: int = 200,
    timed_out: bool = False,
    response_known: bool = True,
):
    """Pass a simulated API response into B-3A, B-1, and B-2 without finalization."""

    payload = parse_responses_output(
        response,
        http_status=http_status,
        timed_out=timed_out,
        response_known=response_known,
    )
    try:
        return prepare_mock_candidate_review(
            source_request,
            review_request=review_request,
            response_provider=lambda _request: payload,
        )
    except MealMenuAIReadFailure:
        raise MealMenuAIAPIError("invalid_candidate_value") from None
    except MealMenuAIAdapterError:
        raise MealMenuAIAPIError("invalid_candidate_value") from None
