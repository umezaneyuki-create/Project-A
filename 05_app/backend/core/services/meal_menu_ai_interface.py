"""Contract for a future meal-menu reader; AI processing is intentionally absent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Literal


MealMenuSourceFormat = Literal["pdf", "jpeg", "png"]
MealType = Literal["朝食", "昼食", "夕食", "おやつ"]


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
    meal_type: MealType
    menu_content: str | None
    notes: str | None
    review: MealMenuReviewInfo


@dataclass(frozen=True)
class MealMenuReadResult:
    """Candidate result shape reserved for future implementation."""

    candidates: tuple[MealMenuCandidate, ...]


class MealMenuAIUnavailable(NotImplementedError):
    """Raised while the meal-menu AI interface has no implementation."""


def read_meal_menu(_request: MealMenuReadRequest) -> MealMenuReadResult:
    """Fail explicitly; this stub performs no reading, API call, or database write."""

    raise MealMenuAIUnavailable("献立表AI読取は未実装です。")
