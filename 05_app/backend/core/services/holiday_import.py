"""Download, validate, preview, and atomically import Cabinet Office holidays."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable
from urllib.parse import urlparse
from uuid import uuid4

from django.core import signing
from django.db import connection, transaction
from django.db.models import Count
from django.utils import timezone

from core.models import (
    BathPlan,
    FacilityCalendar,
    FacilityOperationVersion,
    HolidayDetail,
    HolidayYear,
    OperationHistory,
    SystemLog,
    SystemUser,
    VisitPlanChange,
)
from core.services.staff_permissions import has_staff_permission


OFFICIAL_CSV_URL = "https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv"
OFFICIAL_CSV_HEADER = ("国民の祝日・休日月日", "国民の祝日・休日名称")
MAX_CSV_BYTES = 256 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 15
PREVIEW_TTL_SECONDS = 15 * 60
HOLIDAY_IMPORT_LOCK_ID = 0x50524A4100000008
PREVIEW_SIGNER = signing.TimestampSigner(salt="project-a-holiday-import-preview-v1")
logger = logging.getLogger(__name__)


class HolidayImportError(Exception):
    """A holiday CSV operation cannot safely be completed."""


@dataclass(frozen=True)
class OfficialHoliday:
    target_date: date
    holiday_name: str


@dataclass(frozen=True)
class HolidayImportPlan:
    as_of: date
    published_years: tuple[int, ...]
    changes: tuple[dict, ...]
    no31_warnings: tuple[dict, ...]
    schedule_warnings: tuple[dict, ...]
    source_sha256: str
    snapshot_sha256: str
    plan_sha256: str

    @property
    def counts(self):
        return {
            action: sum(change["action"] == action for change in self.changes)
            for action in ("追加", "変更", "削除")
        }


def fetch_official_csv() -> bytes:
    """Fetch only the fixed HTTPS Cabinet Office source, with tight bounds."""
    request = urllib.request.Request(
        OFFICIAL_CSV_URL,
        headers={"User-Agent": "Project-A holiday-data importer"},
    )
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            final_url = urlparse(response.geturl())
            if final_url.scheme != "https" or final_url.hostname != "www8.cao.go.jp":
                raise HolidayImportError("祝日CSVの取得先が公式サイトではありません。")
            if getattr(response, "status", 200) != 200:
                raise HolidayImportError("内閣府公式祝日CSVを取得できませんでした。")
            payload = response.read(MAX_CSV_BYTES + 1)
    except HolidayImportError:
        raise
    except Exception as exc:
        raise HolidayImportError("内閣府公式祝日CSVを取得できませんでした。") from exc
    if not payload or len(payload) > MAX_CSV_BYTES:
        raise HolidayImportError("祝日CSVが空、または許容サイズを超えています。")
    return payload


def _decode_official_csv(payload: bytes) -> str:
    if not isinstance(payload, bytes) or not payload or len(payload) > MAX_CSV_BYTES:
        raise HolidayImportError("祝日CSVが空、または許容サイズを超えています。")
    decoders = ("cp932", "utf-8-sig")
    for encoding in decoders:
        try:
            content = payload.decode(encoding, errors="strict")
        except UnicodeDecodeError:
            continue
        try:
            header = next(csv.reader(io.StringIO(content, newline=""), strict=True))
        except (csv.Error, StopIteration):
            continue
        if tuple(header) == OFFICIAL_CSV_HEADER:
            return content
    raise HolidayImportError("祝日CSVの文字コードまたは列見出しが公式形式と一致しません。")


_DATE_PATTERN = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")


def parse_official_csv(payload: bytes) -> tuple[OfficialHoliday, ...]:
    """Parse the official two-column CSV without correcting any input values."""
    content = _decode_official_csv(payload)
    reader = csv.reader(io.StringIO(content, newline=""), strict=True)
    try:
        header = next(reader)
    except (csv.Error, StopIteration) as exc:
        raise HolidayImportError("祝日CSVにヘッダーがありません。") from exc
    if tuple(header) != OFFICIAL_CSV_HEADER:
        raise HolidayImportError("祝日CSVの列見出しが公式形式と一致しません。")

    parsed: list[OfficialHoliday] = []
    seen: set[date] = set()
    try:
        for row_number, row in enumerate(reader, start=2):
            if len(row) != 2:
                raise HolidayImportError(f"祝日CSVの{row_number}行目は2列ではありません。")
            date_match = _DATE_PATTERN.fullmatch(row[0])
            if date_match is None:
                raise HolidayImportError(f"祝日CSVの{row_number}行目の日付形式が不正です。")
            try:
                target_date = date(*(int(part) for part in date_match.groups()))
            except ValueError as exc:
                raise HolidayImportError(f"祝日CSVの{row_number}行目に実在しない日付があります。") from exc
            holiday_name = row[1]
            if not holiday_name or not holiday_name.strip():
                raise HolidayImportError(f"祝日CSVの{row_number}行目の名称が空欄または空白のみです。")
            if len(holiday_name) > 100:
                raise HolidayImportError(f"祝日CSVの{row_number}行目の名称が100文字を超えています。")
            if target_date in seen:
                raise HolidayImportError(f"祝日CSVに日付の重複があります（{target_date.isoformat()}）。")
            seen.add(target_date)
            parsed.append(OfficialHoliday(target_date, holiday_name))
    except csv.Error as exc:
        raise HolidayImportError("祝日CSVの形式を解析できませんでした。") from exc
    if not parsed:
        raise HolidayImportError("祝日CSVに祝日・休日データがありません。")
    return tuple(parsed)


def _canonical_hash(value) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _db_snapshot(*, lock=False, affected_dates: Iterable[date] = ()) -> tuple[str, list[dict], list[dict]]:
    years_qs = HolidayYear.objects.order_by("target_year", "pk")
    details_qs = HolidayDetail.objects.select_related("holiday_year").order_by("target_date", "pk")
    if lock:
        years_qs = years_qs.select_for_update()
        details_qs = details_qs.select_for_update()
    years = list(years_qs)
    details = list(details_qs)
    dates = tuple(sorted(set(affected_dates)))
    calendars = list(
        FacilityCalendar.objects.filter(target_date__in=dates)
        .order_by("target_date")
        .values("target_date", "day_type", "name_reason", "remarks")
    ) if dates else []
    visit_changes = list(
        VisitPlanChange.objects.filter(target_date__in=dates, is_active=True)
        .order_by("target_date", "pk")
        .values_list("target_date", "pk")
    ) if dates else []
    bath_plans = list(
        BathPlan.objects.filter(target_date__in=dates)
        .order_by("target_date", "pk")
        .values_list("target_date", "pk")
    ) if dates else []

    snapshot = {
        "years": [
            {
                "id": row.pk,
                "target_year": row.target_year,
                "confirmation_status": row.confirmation_status,
                "last_confirmed_at": row.last_confirmed_at.isoformat() if row.last_confirmed_at else None,
                "import_source": row.import_source,
            }
            for row in years
        ],
        "details": [
            {"id": row.pk, "year_id": row.holiday_year_id, "date": row.target_date.isoformat(), "name": row.holiday_name}
            for row in details
        ],
        "calendar": [
            {**item, "target_date": item["target_date"].isoformat()}
            for item in calendars
        ],
        "visit_changes": [(day.isoformat(), row_id) for day, row_id in visit_changes],
        "bath_plans": [(day.isoformat(), row_id) for day, row_id in bath_plans],
    }
    return _canonical_hash(snapshot), years, details


def _calculate_changes(rows: tuple[OfficialHoliday, ...], as_of: date, *, initial: bool) -> tuple[tuple[int, ...], list[dict]]:
    by_year: dict[int, list[OfficialHoliday]] = defaultdict(list)
    for row in rows:
        if row.target_date.year >= as_of.year:
            by_year[row.target_date.year].append(row)
    published_years = tuple(sorted(year for year, values in by_year.items() if values))
    cutoff = as_of if initial else as_of + timedelta(days=1)
    details = list(
        HolidayDetail.objects.select_related("holiday_year")
        .filter(holiday_year__target_year__in=published_years)
        .order_by("target_date", "pk")
    ) if published_years else []
    existing_by_year: dict[int, dict[date, HolidayDetail]] = defaultdict(dict)
    for detail in details:
        if detail.target_date >= cutoff:
            existing_by_year[detail.holiday_year.target_year][detail.target_date] = detail

    changes: list[dict] = []
    for year in published_years:
        incoming = {
            row.target_date: row.holiday_name
            for row in by_year[year]
            if row.target_date >= cutoff
        }
        current = existing_by_year.get(year, {})
        for target_date, new_name in sorted(incoming.items()):
            old = current.get(target_date)
            if old is None:
                changes.append({"action": "追加", "year": year, "date": target_date.isoformat(), "old_name": None, "new_name": new_name})
            elif old.holiday_name != new_name and not initial:
                changes.append({"action": "変更", "year": year, "date": target_date.isoformat(), "old_name": old.holiday_name, "new_name": new_name})
            # Initial import merges with any manual completion already present.
        if not initial:
            for target_date, old in sorted(current.items()):
                if target_date not in incoming:
                    changes.append({"action": "削除", "year": year, "date": target_date.isoformat(), "old_name": old.holiday_name, "new_name": None})
    changes.sort(key=lambda item: (item["date"], item["action"], item["year"]))
    return published_years, changes


def _impact_warnings(changes: list[dict]) -> tuple[list[dict], list[dict]]:
    changed_dates = sorted({date.fromisoformat(change["date"]) for change in changes})
    if not changed_dates:
        return [], []
    calendar_by_date = {
        row["target_date"]: row
        for row in FacilityCalendar.objects.filter(target_date__in=changed_dates)
        .values("target_date", "day_type", "name_reason")
    }
    no31_warnings = [
        {"date": day.isoformat(), "day_type": row["day_type"], "name_reason": row["name_reason"]}
        for day, row in sorted(calendar_by_date.items())
    ]
    visit_dates = set(
        VisitPlanChange.objects.filter(target_date__in=changed_dates, is_active=True)
        .values_list("target_date", flat=True).distinct()
    )
    bath_dates = set(
        BathPlan.objects.filter(target_date__in=changed_dates)
        .values_list("target_date", flat=True).distinct()
    )
    schedule_warnings = [
        {"date": day.isoformat(), "visit_plan": day in visit_dates, "bath_plan": day in bath_dates}
        for day in changed_dates if day in visit_dates or day in bath_dates
    ]
    return no31_warnings, schedule_warnings


def _make_plan(rows: tuple[OfficialHoliday, ...], payload: bytes, *, as_of: date, initial: bool, lock_snapshot=False) -> HolidayImportPlan:
    published_years, changes = _calculate_changes(rows, as_of, initial=initial)
    no31_warnings, schedule_warnings = _impact_warnings(changes)
    affected = [date.fromisoformat(item["date"]) for item in changes]
    snapshot_sha256, _years, _details = _db_snapshot(lock=lock_snapshot, affected_dates=affected)
    source_hash = hashlib.sha256(payload).hexdigest()
    plan_content = {
        "as_of": as_of.isoformat(),
        "published_years": published_years,
        "changes": changes,
        "no31_warnings": no31_warnings,
        "schedule_warnings": schedule_warnings,
    }
    return HolidayImportPlan(
        as_of=as_of,
        published_years=published_years,
        changes=tuple(changes),
        no31_warnings=tuple(no31_warnings),
        schedule_warnings=tuple(schedule_warnings),
        source_sha256=source_hash,
        snapshot_sha256=snapshot_sha256,
        plan_sha256=_canonical_hash(plan_content),
    )


def _year_metadata(year: HolidayYear) -> dict:
    return {
        "対象年": year.target_year,
        "確認状態": year.confirmation_status,
        "最終確認日時": year.last_confirmed_at.isoformat() if year.last_confirmed_at else None,
        "取込元": year.import_source,
    }


def _record_history(*, entity: str, record_id: int, operation: str, before, after, actor, run_id: str, target_year: int) -> None:
    OperationHistory.objects.create(
        target_entity=entity,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={
            "before": before,
            "after": after,
            "holiday_import_run_id": run_id,
            "target_year": target_year,
        },
    )


def _apply_plan(plan: HolidayImportPlan, rows: tuple[OfficialHoliday, ...], *, actor, run_id: str) -> dict:
    now = timezone.now()
    year_records: dict[int, HolidayYear] = {}
    for target_year in plan.published_years:
        year = HolidayYear.objects.select_for_update().filter(target_year=target_year).first()
        if year is None:
            year = HolidayYear(
                target_year=target_year,
                confirmation_status=HolidayYear.ConfirmationStatus.CONFIRMED,
                last_confirmed_at=now,
                import_source=HolidayYear.ImportSource.OFFICIAL_CSV,
            )
            year.save()
            _record_history(
                entity="No.39", record_id=year.pk, operation=OperationHistory.OperationType.CREATE,
                before=None, after=_year_metadata(year), actor=actor, run_id=run_id, target_year=target_year,
            )
        else:
            before = _year_metadata(year)
            year.confirmation_status = HolidayYear.ConfirmationStatus.CONFIRMED
            year.last_confirmed_at = now
            year.import_source = HolidayYear.ImportSource.OFFICIAL_CSV
            year.save(update_fields=("confirmation_status", "last_confirmed_at", "import_source"))
            operation = (
                OperationHistory.OperationType.STATUS_CHANGE
                if before["確認状態"] != year.confirmation_status
                else OperationHistory.OperationType.UPDATE
            )
            _record_history(
                entity="No.39", record_id=year.pk, operation=operation,
                before=before, after=_year_metadata(year), actor=actor, run_id=run_id, target_year=target_year,
            )
        year_records[target_year] = year

    details_by_year_and_date = {
        (detail.holiday_year.target_year, detail.target_date): detail
        for detail in HolidayDetail.objects.select_for_update()
        .select_related("holiday_year")
        .filter(holiday_year__target_year__in=plan.published_years)
    } if plan.published_years else {}

    for change in plan.changes:
        target_year = change["year"]
        target_date = date.fromisoformat(change["date"])
        existing = details_by_year_and_date.get((target_year, target_date))
        if change["action"] == "追加":
            if existing is not None:
                raise HolidayImportError("確定直前に祝日明細が変更されました。差分を再確認してください。")
            detail = HolidayDetail.objects.create(
                holiday_year=year_records[target_year], target_date=target_date, holiday_name=change["new_name"],
            )
            _record_history(
                entity="No.40", record_id=detail.pk, operation=OperationHistory.OperationType.CREATE,
                before=None, after={"対象日": target_date.isoformat(), "名称": detail.holiday_name},
                actor=actor, run_id=run_id, target_year=target_year,
            )
        elif change["action"] == "変更":
            if existing is None or existing.holiday_name != change["old_name"]:
                raise HolidayImportError("確定直前に祝日明細が変更されました。差分を再確認してください。")
            before = {"対象日": target_date.isoformat(), "名称": existing.holiday_name}
            existing.holiday_name = change["new_name"]
            existing.save(update_fields=("holiday_name",))
            _record_history(
                entity="No.40", record_id=existing.pk, operation=OperationHistory.OperationType.UPDATE,
                before=before, after={"対象日": target_date.isoformat(), "名称": existing.holiday_name},
                actor=actor, run_id=run_id, target_year=target_year,
            )
        elif change["action"] == "削除":
            if existing is None or existing.holiday_name != change["old_name"]:
                raise HolidayImportError("確定直前に祝日明細が変更されました。差分を再確認してください。")
            before = {"対象日": target_date.isoformat(), "名称": existing.holiday_name}
            record_id = existing.pk
            existing.delete()
            _record_history(
                entity="No.40", record_id=record_id, operation=OperationHistory.OperationType.DELETE,
                before=before, after=None, actor=actor, run_id=run_id, target_year=target_year,
            )

    return {"years": len(plan.published_years), "changes": plan.counts, "run_id": run_id}


def _write_log(level, event: str, *, run_id: str, related: dict, error: Exception | None = None) -> None:
    try:
        SystemLog.objects.create(
            occurred_at=timezone.now(),
            log_level=level,
            source="No.39・40公式祝日CSV取込",
            event_details=event[:1000],
            related_info={"holiday_import_run_id": run_id, **related},
            error_info=(
                {"error_type": type(error).__name__, "message": str(error)[:1000]}
                if error is not None else None
            ),
        )
    except Exception:
        logger.exception("祝日CSV処理のNo.30ログ記録に失敗しました。run_id=%s", run_id)


def _authorized_actor(request):
    if not has_staff_permission(request, "FACILITY_OPERATION_SETTING", "manage"):
        raise HolidayImportError("この操作を実行する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise HolidayImportError("操作者を確認できません。") from exc


def run_initial_official_import(request) -> dict:
    """Automatically merge official rows after No.38 is committed."""
    run_id = str(uuid4())
    actor = _authorized_actor(request)
    try:
        payload = fetch_official_csv()
        rows = parse_official_csv(payload)
        as_of = timezone.localdate()
        published, _changes = _calculate_changes(rows, as_of, initial=True)
        if connection.vendor != "postgresql":
            raise HolidayImportError("祝日データの排他制御を利用できません。")
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [HOLIDAY_IMPORT_LOCK_ID])
            if not FacilityOperationVersion.objects.filter(
                version_status=FacilityOperationVersion.VersionStatus.REGISTERED
            ).exists():
                raise HolidayImportError("No.38初回登録を確認できません。")
            plan = _make_plan(rows, payload, as_of=as_of, initial=True, lock_snapshot=True)
            result = _apply_plan(plan, rows, actor=actor, run_id=run_id)
        _write_log(
            SystemLog.LogLevel.INFO,
            "No.38初回登録後の祝日CSV自動取込が完了しました。",
            run_id=run_id,
            related={"published_years": list(published), "source_sha256": plan.source_sha256, **result},
        )
        return result
    except Exception as exc:
        _write_log(
            SystemLog.LogLevel.ERROR,
            "No.38登録後の祝日CSV自動取込に失敗しました。No.38登録は維持しています。",
            run_id=run_id,
            related={"phase": "initial"},
            error=exc,
        )
        if isinstance(exc, HolidayImportError):
            raise
        raise HolidayImportError("祝日CSVの自動取込に失敗しました。No.38登録は維持されています。") from exc


def prepare_reimport_preview(request) -> tuple[HolidayImportPlan, str]:
    """Fetch and prepare a signed, short-lived re-import confirmation."""
    run_id = str(uuid4())
    actor = _authorized_actor(request)
    try:
        payload = fetch_official_csv()
        rows = parse_official_csv(payload)
        as_of = timezone.localdate()
        plan = _make_plan(rows, payload, as_of=as_of, initial=False)
        state = {
            "user_id": actor.pk,
            "as_of": as_of.isoformat(),
            "source_sha256": plan.source_sha256,
            "snapshot_sha256": plan.snapshot_sha256,
            "plan_sha256": plan.plan_sha256,
        }
        token = PREVIEW_SIGNER.sign_object(state, compress=True)
        _write_log(
            SystemLog.LogLevel.INFO,
            "祝日CSV再取込の差分プレビューを作成しました。",
            run_id=run_id,
            related={"published_years": list(plan.published_years), "counts": plan.counts, "source_sha256": plan.source_sha256},
        )
        return plan, token
    except Exception as exc:
        _write_log(
            SystemLog.LogLevel.ERROR,
            "祝日CSV再取込の差分プレビューに失敗しました。",
            run_id=run_id,
            related={"phase": "preview"},
            error=exc,
        )
        if isinstance(exc, HolidayImportError):
            raise
        raise HolidayImportError("祝日CSVの差分確認に失敗しました。") from exc


def confirm_reimport(request, token: str) -> dict:
    """Re-fetch the source and reject stale previews before atomic persistence."""
    run_id = str(uuid4())
    actor = _authorized_actor(request)
    try:
        try:
            state = PREVIEW_SIGNER.unsign_object(token, max_age=PREVIEW_TTL_SECONDS)
        except signing.BadSignature as exc:
            raise HolidayImportError("差分確認の有効期限が切れたか、確認情報が無効です。再取得してください。") from exc
        if state.get("user_id") != actor.pk:
            raise HolidayImportError("差分を確認した操作者と一致しません。再取得してください。")

        payload = fetch_official_csv()
        rows = parse_official_csv(payload)
        as_of = timezone.localdate()
        if state.get("as_of") != as_of.isoformat() or state.get("source_sha256") != hashlib.sha256(payload).hexdigest():
            raise HolidayImportError("公式CSVまたは対象日がプレビュー後に変わりました。差分を再取得してください。")

        if connection.vendor != "postgresql":
            raise HolidayImportError("祝日データの排他制御を利用できません。")
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [HOLIDAY_IMPORT_LOCK_ID])
            plan = _make_plan(rows, payload, as_of=as_of, initial=False, lock_snapshot=True)
            if (
                state.get("snapshot_sha256") != plan.snapshot_sha256
                or state.get("plan_sha256") != plan.plan_sha256
            ):
                raise HolidayImportError("祝日データまたは影響対象がプレビュー後に変更されました。差分を再確認してください。")
            result = _apply_plan(plan, rows, actor=actor, run_id=run_id)
        _write_log(
            SystemLog.LogLevel.INFO,
            "祝日CSV再取込を管理者が確定しました。",
            run_id=run_id,
            related={"published_years": list(plan.published_years), "source_sha256": plan.source_sha256, **result},
        )
        return result
    except Exception as exc:
        _write_log(
            SystemLog.LogLevel.ERROR,
            "祝日CSV再取込を確定できませんでした。既存No.39・40は維持されています。",
            run_id=run_id,
            related={"phase": "confirm"},
            error=exc,
        )
        if isinstance(exc, HolidayImportError):
            raise
        raise HolidayImportError("祝日CSV再取込に失敗しました。既存データは維持されています。") from exc


def published_year_detail_counts() -> dict[int, int]:
    """Return detail counts for the existing No.39 records shown on the settings page."""
    return {
        row["holiday_year__target_year"]: row["count"]
        for row in HolidayDetail.objects.values("holiday_year__target_year").annotate(count=Count("pk"))
    }
