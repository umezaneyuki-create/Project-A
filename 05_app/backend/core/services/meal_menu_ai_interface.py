"""Contract for a future meal-menu reader; AI processing is intentionally absent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re
from typing import Iterable, Literal


MealMenuSourceFormat = Literal["pdf", "jpeg", "png"]
MealType = Literal["朝食", "昼食", "夕食", "おやつ"]
MealMenuCandidateStatus = Literal["確認可能", "要確認", "重複要確認"]

_MEAL_TYPE_VALUES = frozenset(("朝食", "昼食", "夕食", "おやつ"))


@dataclass(frozen=True)
class MealMenuReadRequest:
    """In-memory input contract for a future reader; it is not persisted here."""

    original_bytes: bytes = field(repr=False)
    filename: str
    file_format: MealMenuSourceFormat
    target_month: str  # YYYY-MM.


@dataclass(frozen=True)
class MealMenuReviewInfo:
    """Why a candidate field or row needs staff attention."""

    required: bool
    reason: str | None = None


@dataclass(frozen=True)
class MealMenuCandidate:
    """A future, non-persistent candidate; never an approved MealMenu record."""

    target_date: date | None
    meal_type: MealType | None
    menu_content: str | None
    notes: str | None
    review: MealMenuReviewInfo


@dataclass(frozen=True)
class MealMenuCandidateCheck:
    """Offline validation result; it is not a persisted or confirmed menu."""

    candidate: MealMenuCandidate
    status: MealMenuCandidateStatus
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class MealMenuReadResult:
    """Candidate result shape reserved for future implementation."""

    candidates: tuple[MealMenuCandidate, ...]


class MealMenuAIUnavailable(NotImplementedError):
    """Raised while the meal-menu AI interface has no implementation."""


def validate_meal_menu_candidates(
    candidates: Iterable[MealMenuCandidate],
    *,
    target_month: str,
    existing_keys: Iterable[tuple[date, MealType]] = (),
) -> tuple[MealMenuCandidateCheck, ...]:
    """Classify candidates without mutation, database access, or inference."""

    if not isinstance(target_month, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", target_month):
        raise ValueError("対象年月はYYYY-MM形式で指定してください。")
    month_start = date.fromisoformat(f"{target_month}-01")
    if month_start.month == 12:
        month_end = date(month_start.year + 1, 1, 1)
    else:
        month_end = date(month_start.year, month_start.month + 1, 1)

    candidate_rows = tuple(candidates)
    existing_key_set = frozenset(existing_keys)
    keys: list[tuple[date, str] | None] = []
    reasons_by_candidate: list[list[str]] = []
    input_key_counts: dict[tuple[date, str], int] = {}

    for candidate in candidate_rows:
        reasons: list[str] = []
        target_date = candidate.target_date
        meal_type = candidate.meal_type

        if not isinstance(target_date, date):
            reasons.append("対象日を読み取れません。")
        elif target_date < month_start or target_date >= month_end:
            reasons.append("対象日が指定対象月の範囲外です。")

        if not isinstance(meal_type, str) or meal_type not in _MEAL_TYPE_VALUES:
            reasons.append("食事区分を読み取れないか、値を確認できません。")

        if not isinstance(candidate.menu_content, str) or not candidate.menu_content.strip():
            reasons.append("料理名・内容を読み取れません。")
        if candidate.review.required:
            reasons.append(candidate.review.reason or "AI候補に確認事項があります。")

        key = (target_date, meal_type) if isinstance(target_date, date) and isinstance(meal_type, str) and meal_type in _MEAL_TYPE_VALUES else None
        keys.append(key)
        reasons_by_candidate.append(reasons)
        if key is not None:
            input_key_counts[key] = input_key_counts.get(key, 0) + 1

    results: list[MealMenuCandidateCheck] = []
    for candidate, key, reasons in zip(candidate_rows, keys, reasons_by_candidate):
        has_required_issue = bool(reasons)
        duplicate_found = False
        if key is not None and key in existing_key_set:
            reasons.append("対象日×食事区分が既存メニューと重複しています。")
            duplicate_found = True
        if key is not None and input_key_counts[key] > 1:
            reasons.append("入力候補内で対象日×食事区分が重複しています。")
            duplicate_found = True

        if has_required_issue:
            status: MealMenuCandidateStatus = "要確認"
        elif duplicate_found:
            status = "重複要確認"
        else:
            status = "確認可能"
        results.append(MealMenuCandidateCheck(candidate, status, tuple(reasons)))

    return tuple(results)


def read_meal_menu(
    request: MealMenuReadRequest,
    *,
    response_provider=None,
) -> MealMenuReadResult:
    """Read through an explicitly injected offline provider; no default network path exists."""

    if response_provider is None:
        raise MealMenuAIUnavailable("献立表AI読取は未実装です。")

    from core.services.meal_menu_ai_reader import read_with_mock_provider

    return read_with_mock_provider(request, response_provider)
