"""Offline adapter from a mock AI JSON response to the existing review contract.

This module does not read files, call an AI service, persist candidates, or save the
original document. The original request remains attached to the returned handoff.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from typing import Any, Iterable

from django.core.files.uploadedfile import SimpleUploadedFile

from core.services.meal_menu_ai_interface import (
    MealMenuCandidate,
    MealMenuCandidateCheck,
    MealMenuReadRequest,
    MealMenuReviewInfo,
    validate_meal_menu_candidates,
)


_MEAL_TYPE_VALUES = frozenset(("朝食", "昼食", "夕食", "おやつ"))
_RECORD_KEYS = frozenset((
    "target_date", "meal_type", "menu_content", "notes", "needs_review", "review_reason",
))


class MealMenuAIAdapterError(ValueError):
    """A mock AI response cannot safely be represented as meal-menu candidates."""


@dataclass(frozen=True)
class MealMenuAIReviewPreparation:
    """In-memory handoff retaining the source bytes and B-1/B-2 review data."""

    source_request: MealMenuReadRequest
    candidates: tuple[MealMenuCandidate, ...]
    checks: tuple[MealMenuCandidateCheck, ...]
    review: Any


def _parse_response(payload: str | bytes | bytearray | dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload, (str, bytes, bytearray)):
        try:
            payload = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            raise MealMenuAIAdapterError("模擬AI応答をJSONとして読み取れません。") from exc
    if not isinstance(payload, dict) or set(payload) != {"records"}:
        raise MealMenuAIAdapterError("模擬AI応答の最上位形式が不正です。")
    if not isinstance(payload["records"], list):
        raise MealMenuAIAdapterError("模擬AI応答のrecordsは配列で指定してください。")
    return payload


def _date_value(value: object, row_number: int) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise MealMenuAIAdapterError(f"候補{row_number}の対象日は文字列またはnullで指定してください。")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise MealMenuAIAdapterError(f"候補{row_number}の対象日がISO形式の日付ではありません。") from exc
    if parsed.isoformat() != value:
        raise MealMenuAIAdapterError(f"候補{row_number}の対象日はYYYY-MM-DD形式で指定してください。")
    return parsed


def _review_reason(value: object, row_number: int) -> str | None:
    if isinstance(value, str):
        return value or None
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        joined = "\n".join(value)
        return joined or None
    raise MealMenuAIAdapterError(f"候補{row_number}のreview_reasonは文字列または文字列配列で指定してください。")


def adapt_ai_response(payload: str | bytes | bytearray | dict[str, Any], *,
                      source_request: MealMenuReadRequest) -> tuple[MealMenuCandidate, ...]:
    """Convert the runner-shaped mock JSON into existing candidates without inference."""
    if not isinstance(source_request, MealMenuReadRequest):
        raise MealMenuAIAdapterError("既存のMealMenuReadRequestが必要です。")
    if not isinstance(source_request.original_bytes, bytes):
        raise MealMenuAIAdapterError("原本データはbytesで保持してください。")
    if source_request.file_format not in ("pdf", "jpeg", "png"):
        raise MealMenuAIAdapterError("原本形式を確認できません。")

    response = _parse_response(payload)
    candidates: list[MealMenuCandidate] = []
    for index, row in enumerate(response["records"], start=1):
        if not isinstance(row, dict) or set(row) != _RECORD_KEYS:
            raise MealMenuAIAdapterError(f"候補{index}の項目構成が不正です。")

        target_date = _date_value(row["target_date"], index)
        meal_type = row["meal_type"]
        if meal_type is not None and (not isinstance(meal_type, str) or meal_type not in _MEAL_TYPE_VALUES):
            raise MealMenuAIAdapterError(f"候補{index}の食事区分が既存の値候補にありません。")
        menu_content = row["menu_content"]
        notes = row["notes"]
        if menu_content is not None and not isinstance(menu_content, str):
            raise MealMenuAIAdapterError(f"候補{index}の料理内容は文字列またはnullで指定してください。")
        if notes is not None and not isinstance(notes, str):
            raise MealMenuAIAdapterError(f"候補{index}の備考は文字列またはnullで指定してください。")
        needs_review = row["needs_review"]
        if not isinstance(needs_review, bool):
            raise MealMenuAIAdapterError(f"候補{index}のneeds_reviewはbooleanで指定してください。")
        reason = _review_reason(row["review_reason"], index)

        candidates.append(MealMenuCandidate(
            target_date=target_date,
            meal_type=meal_type,
            menu_content=menu_content,
            notes=notes,
            review=MealMenuReviewInfo(required=needs_review, reason=reason),
        ))
    return tuple(candidates)


def validate_ai_response(payload: str | bytes | bytearray | dict[str, Any], *,
                         source_request: MealMenuReadRequest,
                         existing_keys: Iterable[tuple[date, str]] = ()) -> tuple[
                             tuple[MealMenuCandidate, ...], tuple[MealMenuCandidateCheck, ...]
                         ]:
    """Adapt and run the existing B-1 validator; no candidate data is mutated."""
    candidates = adapt_ai_response(payload, source_request=source_request)
    checks = validate_meal_menu_candidates(
        candidates,
        target_month=source_request.target_month,
        existing_keys=existing_keys,
    )
    return candidates, checks


def prepare_ai_candidate_review(request, payload: str | bytes | bytearray | dict[str, Any], *,
                                source_request: MealMenuReadRequest) -> MealMenuAIReviewPreparation:
    """Hand adapted candidates to B-2, which reuses B-1 with current DB duplicate keys."""
    candidates = adapt_ai_response(payload, source_request=source_request)
    from core.services.meal_menu_ai_review import prepare_candidate_review

    review = prepare_candidate_review(
        request,
        candidates,
        target_month=source_request.target_month,
    )
    checks = tuple(row.check for row in review.rows)
    return MealMenuAIReviewPreparation(
        source_request=source_request,
        candidates=candidates,
        checks=checks,
        review=review,
    )


def original_upload_for_review(preparation: MealMenuAIReviewPreparation) -> SimpleUploadedFile:
    """Recreate an in-memory upload for a later B-2 finalizer call; does not save it."""
    request = preparation.source_request
    content_types = {"pdf": "application/pdf", "jpeg": "image/jpeg", "png": "image/png"}
    return SimpleUploadedFile(
        request.filename,
        request.original_bytes,
        content_type=content_types[request.file_format],
    )
