"""Offline-only reader bridge from an injected mock response to B-3A/B-2."""

from __future__ import annotations

from typing import Any, Callable

from core.services.meal_menu_ai_adapter import (
    MealMenuAIAdapterError,
    MealMenuAIReviewPreparation,
    adapt_ai_response,
)
from core.services.meal_menu_ai_interface import (
    MealMenuReadRequest,
    MealMenuReadResult,
)


class MealMenuAIReadFailure(RuntimeError):
    """Safe, fixed-category failure for an explicitly injected offline reader."""

    def __init__(self, category: str, *, status_code: int | None = None):
        self.category = category
        self.status_code = status_code
        super().__init__(category)


class MealMenuAIHTTPFailure(MealMenuAIReadFailure):
    """A simulated HTTP failure; this class does not perform HTTP requests."""

    def __init__(self, status_code: int):
        if not isinstance(status_code, int) or not 400 <= status_code <= 599:
            raise ValueError("status_code must be an HTTP error status from 400 through 599")
        super().__init__("http_error", status_code=status_code)


def read_with_mock_provider(
    request: MealMenuReadRequest,
    response_provider: Callable[[MealMenuReadRequest], Any],
) -> MealMenuReadResult:
    """Obtain a mock payload, adapt it using B-3A, and return the existing result type."""

    if not isinstance(request, MealMenuReadRequest):
        raise TypeError("MealMenuReadRequest is required")
    if not callable(response_provider):
        raise TypeError("An explicit mock response provider is required")

    try:
        payload = response_provider(request)
    except MealMenuAIHTTPFailure:
        raise
    except TimeoutError:
        raise MealMenuAIReadFailure("timeout") from None
    except Exception:
        # Do not expose arbitrary provider details; this path remains offline-only.
        raise MealMenuAIReadFailure("provider_error") from None

    try:
        candidates = adapt_ai_response(payload, source_request=request)
    except (MealMenuAIAdapterError, TypeError, ValueError):
        raise MealMenuAIReadFailure("invalid_response") from None
    return MealMenuReadResult(candidates=candidates)


def prepare_mock_candidate_review(
    source_request: MealMenuReadRequest,
    *,
    review_request,
    response_provider: Callable[[MealMenuReadRequest], Any],
) -> MealMenuAIReviewPreparation:
    """Pass mock-read candidates through the existing B-2 preparation (which calls B-1)."""

    from core.services.meal_menu_ai_interface import read_meal_menu
    from core.services.meal_menu_ai_review import prepare_candidate_review

    read_result = read_meal_menu(source_request, response_provider=response_provider)
    review = prepare_candidate_review(
        review_request,
        read_result.candidates,
        target_month=source_request.target_month,
    )
    checks = tuple(row.check for row in review.rows)
    return MealMenuAIReviewPreparation(
        source_request=source_request,
        candidates=read_result.candidates,
        checks=checks,
        review=review,
    )
