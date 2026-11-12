"""Read-only access to persisted No.39/40 holiday data."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from core.models import HolidayDetail, HolidayYear


@dataclass(frozen=True)
class HolidayYearData:
    """A year's registered state and ordered detail rows, if it exists."""

    target_year: int
    year_record: HolidayYear | None
    details: tuple[HolidayDetail, ...]

    @property
    def confirmation_status(self) -> str:
        if self.year_record is None:
            return HolidayYear.ConfirmationStatus.UNCONFIRMED
        return self.year_record.confirmation_status


def get_holiday_year_data(target_year: int) -> HolidayYearData:
    """Return a year record and its details without creating missing data."""
    if not isinstance(target_year, int) or isinstance(target_year, bool) or not 1 <= target_year <= 9999:
        raise ValueError("対象年は1〜9999の整数で指定してください。")

    year_record = HolidayYear.objects.filter(target_year=target_year).first()
    if year_record is None:
        return HolidayYearData(target_year=target_year, year_record=None, details=())

    details = tuple(
        HolidayDetail.objects.filter(holiday_year=year_record).order_by("target_date", "pk")
    )
    return HolidayYearData(target_year=target_year, year_record=year_record, details=details)


def get_holiday_for_date(target_date: date) -> HolidayDetail | None:
    """Return the registered holiday for a date, or None when there is none."""
    if not isinstance(target_date, date):
        raise TypeError("対象日はdatetime.dateで指定してください。")
    return (
        HolidayDetail.objects.select_related("holiday_year")
        .filter(target_date=target_date, holiday_year__target_year=target_date.year)
        .first()
    )
