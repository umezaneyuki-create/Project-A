"""Minimal, fail-closed operations for No.31, 32, 37 and 38."""

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Max, Q
from django.utils import timezone

from core.models import (
    ActivityObservationRecord,
    ActivityPlan,
    ActivityRecord,
    BathPlan,
    BathRecord,
    FacilityCalendar,
    FacilityOperationVersion,
    HealthMeasurementRecord,
    HealthRecord,
    MealRecord,
    OperationHistory,
    OtherRecord,
    Photo,
    PhotoFacilityUserRelation,
    SystemLog,
    SystemSetting,
    SystemUser,
    VisitPlanChange,
    WeeklyPlanVersion,
    WaterRecord,
)
from core.services.staff_permissions import has_staff_permission
from core.services.system_log_reader import make_safe_error_info


WATER_CUP_ML_CODE = "WATER_CUP_STANDARD_ML"
OPERATION_SETTING_LOCK_ID = 0x50524A4100000005
WATER_SETTING_LOCK_ID = 0x50524A4100000006
HEALTH_THRESHOLD_LOCK_ID = 0x50524A4100000007
HEALTH_THRESHOLD_FIELDS = {
    "temperature_lower": ("健康_体温_下限", "体温下限", "℃", "数値"),
    "temperature_upper": ("健康_体温_上限", "体温上限", "℃", "数値"),
    "systolic_lower": ("健康_収縮期血圧_下限", "収縮期血圧下限", "mmHg", "整数"),
    "systolic_upper": ("健康_収縮期血圧_上限", "収縮期血圧上限", "mmHg", "整数"),
    "diastolic_lower": ("健康_拡張期血圧_下限", "拡張期血圧下限", "mmHg", "整数"),
    "diastolic_upper": ("健康_拡張期血圧_上限", "拡張期血圧上限", "mmHg", "整数"),
    "pulse_lower": ("健康_脈拍_下限", "脈拍下限", "回/分", "整数"),
    "pulse_upper": ("健康_脈拍_上限", "脈拍上限", "回/分", "整数"),
    "oxygen_saturation_lower": ("健康_SpO2_下限", "SpO₂下限", "%", "整数"),
}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_INDEX = {0: "monday", 1: "tuesday", 2: "wednesday", 3: "thursday", 4: "friday", 5: "saturday", 6: "sunday"}
WEEKLY_FIELDS = tuple(f"attendance_{day}" for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")) + tuple(
    f"bathing_{day}" for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
)
OPERATION_FIELDS = tuple(WEEKDAY_INDEX.values())
OPERATION_CHANGE_FIELDS = (*OPERATION_FIELDS, "holiday_policy")
_DATABASE_OPERATION = object()
OPERATION_PREVIEW_SALT = "project-a-operation-version-preview-v1"
OPERATION_PREVIEW_TTL_SECONDS = 15 * 60
_SETTING_STATE_UNSET = object()
_SETTING_STATE_VERSION = 2
_SETTING_STATE_FIELDS = frozenset({
    "setting_code", "exists", "id", "is_active", "setting_value", "setting_name",
    "setting_category", "value_type", "unit", "display_order", "description",
    "latest_history_id",
})


class FacilityOperationError(Exception):
    """An operation cannot be completed without violating approved rules."""


class SettingStateConflict(FacilityOperationError):
    """A No.32 setting changed after its confirmation state was captured."""


def _setting_snapshot(row, code):
    if row is None:
        return {
            "setting_code": code, "exists": False, "id": None, "is_active": None,
            "setting_value": None, "setting_name": None, "setting_category": None,
            "value_type": None, "unit": None, "display_order": None, "description": None,
            "latest_history_id": None,
        }
    return {
        "setting_code": row.setting_code, "exists": True, "id": row.pk,
        "is_active": row.is_active, "setting_value": row.setting_value,
        "setting_name": row.setting_name, "setting_category": row.setting_category,
        "value_type": row.value_type, "unit": row.unit,
        "display_order": row.display_order, "description": row.description,
        "latest_history_id": None,
    }


def _latest_no32_history_ids(record_ids):
    if not record_ids:
        return {}
    try:
        return {
            item["target_record_id"]: item["latest_history_id"]
            for item in OperationHistory.objects.filter(
                target_entity="No.32", target_record_id__in=record_ids,
                operation_type__in=(
                    OperationHistory.OperationType.CREATE,
                    OperationHistory.OperationType.UPDATE,
                    OperationHistory.OperationType.DELETE,
                    OperationHistory.OperationType.STATUS_CHANGE,
                ),
            ).values("target_record_id").annotate(latest_history_id=Max("pk"))
        }
    except DatabaseError as exc:
        raise FacilityOperationError("設定変更履歴を確認できないため、操作を続行できません。") from exc


def _setting_state(rows, codes):
    record_ids = [str(row.pk) for row in rows.values()]
    history_ids = _latest_no32_history_ids(record_ids)
    snapshots = {code: _setting_snapshot(rows.get(code), code) for code in codes}
    for snapshot in snapshots.values():
        if snapshot["exists"]:
            snapshot["latest_history_id"] = history_ids.get(str(snapshot["id"]))
    return {
        "version": _SETTING_STATE_VERSION,
        "settings": snapshots,
    }


def _validate_setting_state(state, codes):
    """Reject malformed expected-state data; never downgrade to legacy save."""
    if (not isinstance(state, dict) or set(state) != {"version", "settings"}
            or type(state.get("version")) is not int or state["version"] != _SETTING_STATE_VERSION
            or not isinstance(state.get("settings"), dict) or set(state["settings"]) != set(codes)):
        raise FacilityOperationError("確認時の設定状態が不正です。設定を再確認してください。")
    for code in codes:
        item = state["settings"][code]
        if not isinstance(item, dict) or set(item) != _SETTING_STATE_FIELDS or item.get("setting_code") != code:
            raise FacilityOperationError("確認時の設定状態が不正です。設定を再確認してください。")
        if type(item.get("exists")) is not bool:
            raise FacilityOperationError("確認時の設定状態が不正です。設定を再確認してください。")
        if item["exists"]:
            if (type(item.get("id")) is not int or item["id"] < 1
                    or type(item.get("is_active")) is not bool
                    or (item.get("latest_history_id") is not None
                        and (type(item.get("latest_history_id")) is not int
                             or item["latest_history_id"] < 1))
                    or not isinstance(item.get("setting_value"), str)
                    or any(not isinstance(item.get(key), str) for key in (
                        "setting_name", "setting_category", "value_type", "unit", "description",
                    ))
                    or (item.get("display_order") is not None and type(item["display_order"]) is not int)):
                raise FacilityOperationError("確認時の設定状態が不正です。設定を再確認してください。")
        elif any(item.get(key) is not None for key in _SETTING_STATE_FIELDS - {"setting_code", "exists"}):
            raise FacilityOperationError("確認時の設定状態が不正です。設定を再確認してください。")


def _lock_setting_rows(lock_id, codes):
    if connection.vendor != "postgresql":
        raise FacilityOperationError("設定の排他制御を利用できません。")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])
    return {
        row.setting_code: row
        for row in SystemSetting.objects.select_for_update().filter(setting_code__in=codes)
    }


def _actor_for(request, function, operation):
    if not has_staff_permission(request, function, operation):
        raise FacilityOperationError("この操作を実行する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise FacilityOperationError("操作者を確認できません。") from exc


def _write_history(*, entity, record_id, operation, before, after, actor):
    OperationHistory.objects.create(
        target_entity=entity,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": before, "after": after},
    )


def register_weekly_plan(request, facility_user, values, *, initial_only=False):
    """Register a complete No.37 version; never edits or retracts old versions."""
    expected = {"effective_date", *WEEKLY_FIELDS}
    if set(values) != expected or any(values[field] not in WeeklyPlanVersion.DayValue.values for field in WEEKLY_FIELDS):
        raise FacilityOperationError("通所・入浴の14曜日をすべて選択してください。")
    effective_date = values.get("effective_date")
    if not isinstance(effective_date, date):
        raise FacilityOperationError("適用開始日を確認してください。")
    if initial_only and effective_date < timezone.localdate():
        raise FacilityOperationError("通常の初回登録では、適用開始日に本日または将来日を指定してください。")
    try:
        with transaction.atomic():
            actor = _actor_for(request, "BASIC_WEEKLY_PLAN", "create")
            facility_user = type(facility_user).objects.select_for_update().get(pk=facility_user.pk)
            if initial_only and facility_user.start_date is not None:
                raise FacilityOperationError("初回曜日設定は利用開始日前に登録してください。")
            if initial_only and WeeklyPlanVersion.objects.filter(facility_user=facility_user).exists():
                raise FacilityOperationError("基本利用曜日設定版がすでに登録されています。")
            payload = {key: value for key, value in values.items() if key != "effective_date"}
            obj = WeeklyPlanVersion.objects.create(facility_user=facility_user, effective_date=effective_date, **payload)
            _write_history(entity="No.37", record_id=obj.pk, operation=OperationHistory.OperationType.CREATE,
                           before=None, after={"facility_user_id": facility_user.pk, "effective_date": effective_date.isoformat(), **payload}, actor=actor)
            # No.37 confirmation, affected No.9 transitions, and their No.29 rows
            # share this transaction and the already-held No.4 row lock.
            from core.services.visit_schedule import (
                VisitScheduleOperationError,
                assert_insights_remain_visit_days,
                recheck_after_weekly_plan_registration,
            )
            recheck_after_weekly_plan_registration(facility_user, obj)
            next_weekly = WeeklyPlanVersion.objects.filter(
                facility_user=facility_user,
                version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
                effective_date__gt=obj.effective_date,
            ).exclude(pk=obj.pk).order_by("effective_date", "pk").first()
            affected_insight_dates = {
                timezone.localdate(record.created_at)
                for record in OtherRecord.objects.filter(facility_user=facility_user).only("created_at")
                if timezone.localdate(record.created_at) >= obj.effective_date
                and (next_weekly is None or timezone.localdate(record.created_at) < next_weekly.effective_date)
            }
            try:
                assert_insights_remain_visit_days(facility_user, affected_insight_dates)
            except VisitScheduleOperationError as exc:
                raise FacilityOperationError(str(exc)) from exc
            return obj
    except IntegrityError as exc:
        raise FacilityOperationError("同じ利用者・適用開始日の登録済み設定版が存在します。") from exc


def register_initial_operation_version(request, values):
    """Create the one initial No.38 version; later edits are not exposed here."""
    expected = {"effective_date", "holiday_policy", *OPERATION_FIELDS}
    if set(values) != expected:
        raise FacilityOperationError("営業曜日7項目、祝日営業区分、適用開始日を入力してください。")
    if not isinstance(values["effective_date"], date) or values["effective_date"] < timezone.localdate():
        raise FacilityOperationError("初回適用開始日は本日以降を指定してください。")
    if any(values[field] not in FacilityOperationVersion.DayValue.values for field in OPERATION_FIELDS):
        raise FacilityOperationError("基本営業曜日をすべて選択してください。")
    if values["holiday_policy"] not in FacilityOperationVersion.HolidayPolicy.values:
        raise FacilityOperationError("祝日営業区分を選択してください。")
    try:
        with transaction.atomic():
            actor = _actor_for(request, "FACILITY_OPERATION_SETTING", "manage")
            if connection.vendor != "postgresql":
                raise FacilityOperationError("施設営業設定の排他制御を利用できません。")
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [OPERATION_SETTING_LOCK_ID])
            if FacilityOperationVersion.objects.select_for_update().filter(version_status=FacilityOperationVersion.VersionStatus.REGISTERED).exists():
                raise FacilityOperationError("初回登録済みです。変更操作は後続工程で実装します。")
            obj = FacilityOperationVersion.objects.create(**values)
            _write_history(entity="No.38", record_id=obj.pk, operation=OperationHistory.OperationType.CREATE,
                           before=None, after={k: v.isoformat() if isinstance(v, date) else v for k, v in values.items()}, actor=actor)
            return obj
    except IntegrityError as exc:
        raise FacilityOperationError("同じ適用開始日の登録済み施設営業設定があります。") from exc


def import_initial_holidays_after_operation_registration(request):
    """Run the official holiday import only after No.38 has committed."""
    from core.services.holiday_import import run_initial_official_import

    return run_initial_official_import(request)


def _operation_snapshot(row):
    return {
        "id": row.pk,
        "effective_date": row.effective_date.isoformat(),
        "version_status": row.version_status,
        **{field: getattr(row, field) for field in OPERATION_CHANGE_FIELDS},
    }


def _operation_snapshots():
    return [_operation_snapshot(row) for row in FacilityOperationVersion.objects.order_by("effective_date", "pk")]


def _operation_from_snapshot(snapshot):
    return FacilityOperationVersion(
        id=snapshot.get("id"),
        effective_date=date.fromisoformat(snapshot["effective_date"]),
        version_status=snapshot["version_status"],
        **{field: snapshot[field] for field in OPERATION_CHANGE_FIELDS},
    )


def _registered_version_for(snapshots, target_date):
    eligible = [
        row for row in snapshots
        if row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
        and row["effective_date"] <= target_date.isoformat()
    ]
    if not eligible:
        return None
    return _operation_from_snapshot(max(eligible, key=lambda row: (row["effective_date"], row["id"] or 0)))


def _operation_impact_dates(start_date):
    calendars = set(FacilityCalendar.objects.filter(target_date__gte=start_date).values_list("target_date", flat=True))
    visits = set(VisitPlanChange.objects.filter(
        target_date__gte=start_date, is_active=True,
    ).values_list("target_date", flat=True))
    baths = set(BathPlan.objects.filter(target_date__gte=start_date).values_list("target_date", flat=True))
    return sorted(calendars | visits | baths), calendars, visits, baths


def _operation_plan_warnings(before_snapshots, after_snapshots, action, values):
    effective = date.fromisoformat(values["effective_date"]) if values.get("effective_date") else None
    version_id = values.get("version_id")
    if action in {"edit_future", "retract_future", "change_future_date"}:
        old = next((row for row in before_snapshots if row["id"] == version_id), None)
        if old is None:
            raise FacilityOperationError("対象の施設営業設定版がありません。")
        start = min(date.fromisoformat(old["effective_date"]), effective or date.fromisoformat(old["effective_date"]))
    else:
        start = effective or timezone.localdate()

    impact_dates, calendar_dates, visit_dates, bath_dates = _operation_impact_dates(start)
    schedule_warnings = []
    no31_warnings = []
    for target_date in impact_dates:
        before_version = _registered_version_for(before_snapshots, target_date)
        after_version = _registered_version_for(after_snapshots, target_date)
        if before_version is None and after_version is None:
            continue
        before = evaluate_facility_opening(target_date, operation_version=before_version, include_calendar=False)
        after = evaluate_facility_opening(target_date, operation_version=after_version, include_calendar=False)
        if target_date in calendar_dates:
            row = FacilityCalendar.objects.filter(target_date=target_date).first()
            target_open = row.day_type == FacilityCalendar.DayType.EXTRA_OPEN
            if after.in_scope and after.operating == target_open:
                no31_warnings.append({
                    "date": target_date.isoformat(), "day_type": row.day_type,
                    "reason": "設定変更後はNo.31例外と通常営業状態が同じになります。必要性を確認してください。",
                })
        if before.operating != after.operating and (target_date in visit_dates or target_date in bath_dates):
            schedule_warnings.append({
                "date": target_date.isoformat(),
                "before": "営業" if before.operating else "休業" if before.operating is False else "対象外",
                "after": "営業" if after.operating else "休業" if after.operating is False else "対象外",
                "visit": target_date in visit_dates, "bath": target_date in bath_dates,
            })
    return no31_warnings, schedule_warnings


def _correct_today_blockers(values):
    today = timezone.localdate()
    blockers = []
    if BathPlan.objects.filter(target_date=today).exists():
        blockers.append("当日のNo.10日別入浴予定が存在します。")
    if HealthRecord.objects.filter(target_date=today).exists():
        blockers.append("当日のNo.16健康記録が存在します。")
    if HealthMeasurementRecord.objects.filter(measured_at__date=today).exists():
        blockers.append("当日のNo.17健康測定記録が存在します。")
    if BathRecord.objects.filter(bath_plan__target_date=today).exists():
        blockers.append("当日のNo.18入浴記録が存在します。")
    if MealRecord.objects.filter(meal_menu__target_date=today).exists():
        blockers.append("当日のNo.19食事記録が存在します。")
    if WaterRecord.objects.filter(created_at__date=today).exists():
        blockers.append("当日のNo.20水分記録が存在します。")
    if ActivityRecord.objects.filter(Q(activity_plan__target_date=today) | Q(created_at__date=today)).exists():
        blockers.append("当日のNo.21活動記録が存在します。")
    if ActivityObservationRecord.objects.filter(created_at__date=today).exists():
        blockers.append("当日のNo.22活動観察記録が存在します。")
    if OtherRecord.objects.filter(Q(meal_menu__target_date=today) | Q(created_at__date=today)).exists():
        blockers.append("当日のNo.23その他記録が存在します。")
    if PhotoFacilityUserRelation.objects.filter(
        Q(photo__captured_at__date=today) | Q(photo__captured_at__isnull=True, photo__created_at__date=today)
    ).exists():
        blockers.append("当日撮影のNo.24写真にNo.25利用者タグがあります。")
    target_version = FacilityOperationVersion(
        effective_date=today, version_status=FacilityOperationVersion.VersionStatus.REGISTERED,
        **{field: values[field] for field in OPERATION_CHANGE_FIELDS},
    )
    no31 = FacilityCalendar.objects.filter(target_date=today, day_type=FacilityCalendar.DayType.CLOSED).first()
    if no31 and evaluate_facility_opening(today, operation_version=target_version, include_calendar=False).operating is True:
        blockers.append("No.31が当日休業ですが、訂正後のNo.38では営業扱いになります。")
    return blockers


def _validate_operation_change(action, values, snapshots):
    today = timezone.localdate()
    future_versions = [
        row for row in snapshots
        if row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
        and date.fromisoformat(row["effective_date"]) > today
    ]
    if len(future_versions) > 1:
        raise FacilityOperationError("登録済みの将来版が複数あるため、安全に変更できません。管理者へ連絡してください。")
    if action not in {"create", "edit_future", "retract_future", "change_future_date", "correct_today"}:
        raise FacilityOperationError("施設営業設定の操作を確認してください。")
    if action in {"create", "edit_future", "correct_today"}:
        if any(values.get(field) not in FacilityOperationVersion.DayValue.values for field in OPERATION_FIELDS):
            raise FacilityOperationError("基本営業曜日7項目を確認してください。")
        if values.get("holiday_policy") not in FacilityOperationVersion.HolidayPolicy.values:
            raise FacilityOperationError("祝日営業区分を確認してください。")
    date_value = date.fromisoformat(values["effective_date"]) if values.get("effective_date") else None
    if action in {"create", "change_future_date"} and (date_value is None or date_value <= today):
        raise FacilityOperationError("通常変更・適用開始日の変更は翌日以降を指定してください。")
    if action == "correct_today" and (date_value != today or not values.get("reason", "").strip()):
        raise FacilityOperationError("当日訂正は当日適用版を対象とし、理由を入力してください。")

    version_id = values.get("version_id")
    target = next((row for row in snapshots if row["id"] == version_id), None) if version_id else None
    if action in {"edit_future", "retract_future", "change_future_date"}:
        if target is None or target["version_status"] != FacilityOperationVersion.VersionStatus.REGISTERED:
            raise FacilityOperationError("対象の登録済み将来版を確認できません。")
        if date.fromisoformat(target["effective_date"]) <= today:
            raise FacilityOperationError("将来適用版以外は変更できません。")
        if len(future_versions) != 1 or future_versions[0]["id"] != target["id"]:
            raise FacilityOperationError("将来版の一意性を確認できないため、操作を中止しました。")
    if action == "correct_today":
        target = next((row for row in snapshots if row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
                       and row["effective_date"] == today.isoformat()), None)
        if target is None:
            raise FacilityOperationError("当日適用中のNo.38設定版がないため訂正できません。")

    if action == "create" and any(
        row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
        and date.fromisoformat(row["effective_date"]) > today for row in snapshots
    ):
        raise FacilityOperationError("将来適用版がすでにあります。既存の将来版を編集・取下げしてください。")
    if action == "create" and not any(
        row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
        and date.fromisoformat(row["effective_date"]) <= today for row in snapshots
    ):
        raise FacilityOperationError("初回登録前の通常変更はできません。初回登録を行ってください。")
    if action in {"create", "change_future_date"}:
        if any(row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
               and row["effective_date"] == date_value.isoformat()
               and row["id"] != (target["id"] if action == "change_future_date" else None)
               for row in snapshots):
            raise FacilityOperationError("同じ適用開始日の登録済みNo.38設定版があります。")
    return target


def _build_operation_change_plan(action, values, before_snapshots):
    target = _validate_operation_change(action, values, before_snapshots)
    after = [dict(row) for row in before_snapshots]
    next_id = max((row["id"] for row in after), default=0) + 1
    if action == "create":
        after.append({"id": next_id, "effective_date": values["effective_date"],
                      "version_status": FacilityOperationVersion.VersionStatus.REGISTERED,
                      **{field: values[field] for field in OPERATION_CHANGE_FIELDS}})
    elif action == "edit_future":
        for row in after:
            if row["id"] == target["id"]:
                row.update({field: values[field] for field in OPERATION_CHANGE_FIELDS})
    elif action == "retract_future":
        for row in after:
            if row["id"] == target["id"]:
                row["version_status"] = FacilityOperationVersion.VersionStatus.RETRACTED
    elif action == "change_future_date":
        replacement = dict(target)
        replacement.update({"id": next_id, "effective_date": values["effective_date"]})
        for row in after:
            if row["id"] == target["id"]:
                row["version_status"] = FacilityOperationVersion.VersionStatus.RETRACTED
        after.append(replacement)
    else:
        for row in after:
            if target and row["id"] == target["id"]:
                row["version_status"] = FacilityOperationVersion.VersionStatus.RETRACTED
        after.append({"id": next_id, "effective_date": values["effective_date"],
                      "version_status": FacilityOperationVersion.VersionStatus.REGISTERED,
                      **{field: values[field] for field in OPERATION_CHANGE_FIELDS}})

    no31_warnings, schedule_warnings = _operation_plan_warnings(before_snapshots, after, action, values)
    blockers = _correct_today_blockers(values) if action == "correct_today" else []
    plan = {
        "action": action, "values": values,
        "before": before_snapshots, "after": after,
        "no31_warnings": no31_warnings, "schedule_warnings": schedule_warnings,
        "blockers": blockers,
    }
    plan["plan_sha256"] = hashlib.sha256(
        json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return plan


def preview_operation_change(request, action, values):
    actor = _actor_for(request, "FACILITY_OPERATION_SETTING", "manage")
    normalized = {key: value for key, value in values.items() if key in {
        "version_id", "effective_date", "reason", *OPERATION_CHANGE_FIELDS,
    }}
    normalized["version_id"] = int(normalized["version_id"]) if normalized.get("version_id") else None
    normalized["effective_date"] = normalized["effective_date"].isoformat() if isinstance(normalized.get("effective_date"), date) else normalized.get("effective_date")
    normalized.setdefault("reason", "")
    snapshots = _operation_snapshots()
    plan = _build_operation_change_plan(action, normalized, snapshots)
    token = signing.dumps({
        "actor": actor.pk, "action": action, "values": normalized,
        "plan_sha256": plan["plan_sha256"],
    }, salt=OPERATION_PREVIEW_SALT, compress=True)
    return plan, token


def _operation_log(level, event, *, actor, data=None, error=None):
    try:
        SystemLog.objects.create(
            occurred_at=timezone.now(), log_level=level, source="No.38施設営業設定版管理",
            event_details=event[:1000], related_info={"actor_id": actor.pk, **(data or {})},
            error_info=make_safe_error_info("FACILITY_OPERATION_ERROR") if error else None,
        )
    except Exception:
        pass


def confirm_operation_change(request, token):
    actor = _actor_for(request, "FACILITY_OPERATION_SETTING", "manage")
    try:
        try:
            state = signing.loads(token, salt=OPERATION_PREVIEW_SALT, max_age=OPERATION_PREVIEW_TTL_SECONDS)
        except signing.BadSignature as exc:
            raise FacilityOperationError("変更プレビューの期限が切れたか無効です。再確認してください。") from exc
        if state.get("actor") != actor.pk:
            raise FacilityOperationError("プレビューを作成した操作者と一致しません。")
        action = state["action"]
        values = state["values"]
        if connection.vendor != "postgresql":
            raise FacilityOperationError("施設営業設定の排他制御を利用できません。")
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [OPERATION_SETTING_LOCK_ID])
            list(FacilityOperationVersion.objects.select_for_update().order_by("effective_date", "pk"))
            snapshots = _operation_snapshots()
            plan = _build_operation_change_plan(action, values, snapshots)
            if plan["blockers"]:
                raise FacilityOperationError("保存できません：" + "／".join(plan["blockers"]))
            if plan["plan_sha256"] != state.get("plan_sha256"):
                raise FacilityOperationError("No.38設定または影響対象がプレビュー後に変更されています。再確認してください。")
            target = _validate_operation_change(action, values, snapshots)
            before_id = target["id"] if target else None
            before_obj = FacilityOperationVersion.objects.select_for_update().filter(pk=before_id).first() if before_id else None
            before_data = _operation_snapshot(before_obj) if before_obj else None
            if action == "create":
                obj = FacilityOperationVersion.objects.create(
                    effective_date=date.fromisoformat(values["effective_date"]),
                    **{field: values[field] for field in OPERATION_CHANGE_FIELDS},
                )
                _write_history(entity="No.38", record_id=obj.pk, operation=OperationHistory.OperationType.CREATE,
                               before=None, after=_operation_snapshot(obj), actor=actor)
            elif action == "edit_future":
                for field in OPERATION_CHANGE_FIELDS:
                    setattr(before_obj, field, values[field])
                before_obj.save(update_fields=(*OPERATION_CHANGE_FIELDS,))
                _write_history(entity="No.38", record_id=before_obj.pk, operation=OperationHistory.OperationType.UPDATE,
                               before=before_data, after=_operation_snapshot(before_obj), actor=actor)
            elif action == "retract_future":
                before_obj.version_status = FacilityOperationVersion.VersionStatus.RETRACTED
                before_obj.save(update_fields=("version_status",))
                _write_history(entity="No.38", record_id=before_obj.pk, operation=OperationHistory.OperationType.STATUS_CHANGE,
                               before=before_data, after=_operation_snapshot(before_obj), actor=actor)
            elif action == "change_future_date":
                before_obj.version_status = FacilityOperationVersion.VersionStatus.RETRACTED
                before_obj.save(update_fields=("version_status",))
                _write_history(entity="No.38", record_id=before_obj.pk, operation=OperationHistory.OperationType.STATUS_CHANGE,
                               before=before_data, after=_operation_snapshot(before_obj), actor=actor)
                obj = FacilityOperationVersion.objects.create(
                    effective_date=date.fromisoformat(values["effective_date"]),
                    **{field: before_data[field] for field in OPERATION_CHANGE_FIELDS},
                )
                _write_history(entity="No.38", record_id=obj.pk, operation=OperationHistory.OperationType.CREATE,
                               before=None, after={**_operation_snapshot(obj), "replaces_version_id": before_obj.pk}, actor=actor)
            else:
                before_obj.version_status = FacilityOperationVersion.VersionStatus.RETRACTED
                before_obj.save(update_fields=("version_status",))
                _write_history(entity="No.38", record_id=before_obj.pk, operation=OperationHistory.OperationType.STATUS_CHANGE,
                               before=before_data, after=_operation_snapshot(before_obj), actor=actor)
                obj = FacilityOperationVersion.objects.create(
                    effective_date=date.fromisoformat(values["effective_date"]),
                    **{field: values[field] for field in OPERATION_CHANGE_FIELDS},
                )
                _write_history(entity="No.38", record_id=obj.pk, operation=OperationHistory.OperationType.CREATE,
                               before=None, after={**_operation_snapshot(obj), "corrects_version_id": before_obj.pk,
                                                   "reason": values["reason"]}, actor=actor)
        _operation_log("INFO", "No.38施設営業設定版を確定しました。", actor=actor,
                       data={"action": action, "new_version_id": getattr(locals().get("obj"), "pk", before_id)})
        return {"action": action, "version_id": getattr(locals().get("obj"), "pk", before_id)}
    except Exception as exc:
        _operation_log("ERROR", "No.38施設営業設定版を確定できませんでした。", actor=actor,
                       data={"action": locals().get("action", "unknown")}, error=exc)
        if isinstance(exc, FacilityOperationError):
            raise
        raise FacilityOperationError("No.38施設営業設定版を確定できませんでした。変更は取り消されました。") from exc


def water_cup_setting_state():
    """Return a read-only, lock-consistent snapshot for the water No.32 setting."""
    with transaction.atomic():
        rows = _lock_setting_rows(WATER_SETTING_LOCK_ID, (WATER_CUP_ML_CODE,))
        return _setting_state(rows, (WATER_CUP_ML_CODE,))


def save_water_cup_ml(request, raw_value, *, expected_state=_SETTING_STATE_UNSET):
    """Create/update only the approved water-cup conversion setting."""
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise FacilityOperationError("1～1,000mLの整数を入力してください。") from exc
    if str(value) != str(raw_value).strip() or not 1 <= value <= 1000:
        raise FacilityOperationError("1～1,000mLの整数を入力してください。")
    codes = (WATER_CUP_ML_CODE,)
    if expected_state is not _SETTING_STATE_UNSET:
        _validate_setting_state(expected_state, codes)
    with transaction.atomic():
        actor = _actor_for(request, "BATH_RECORD_SETTING", "manage")
        rows = _lock_setting_rows(WATER_SETTING_LOCK_ID, codes)
        setting = rows.get(WATER_CUP_ML_CODE)
        if expected_state is not _SETTING_STATE_UNSET:
            current_state = _setting_state(rows, codes)
            if current_state != expected_state:
                raise SettingStateConflict("水分換算設定が確認後に変更されました。最新の設定を確認してください。")
        if setting is not None and not setting.is_active:
            raise FacilityOperationError("水分換算設定が無効のため更新できません。")
        if setting is not None and setting.setting_value == str(value):
            return setting, False
        before = None if setting is None else {"setting_value": setting.setting_value}
        if setting is None:
            setting = SystemSetting.objects.create(
                setting_code=WATER_CUP_ML_CODE,
                setting_name="水分1杯の標準換算量",
                setting_category="水分",
                setting_value=str(value),
                value_type="整数",
                unit="mL",
                is_active=True,
            )
            operation = OperationHistory.OperationType.CREATE
        else:
            setting.setting_value = str(value)
            setting.save(update_fields=("setting_value",))
            operation = OperationHistory.OperationType.UPDATE
        _write_history(entity="No.32", record_id=setting.pk, operation=operation,
                       before=before, after={"setting_value": setting.setting_value}, actor=actor)
        return setting, True


def health_threshold_settings():
    codes = [item[0] for item in HEALTH_THRESHOLD_FIELDS.values()]
    rows = {row.setting_code: row for row in SystemSetting.objects.filter(setting_code__in=codes, is_active=True)}
    return {
        field: rows[code].setting_value if code in rows else ""
        for field, (code, _name, _unit, _kind) in HEALTH_THRESHOLD_FIELDS.items()
    }


def health_threshold_setting_state():
    """Return a read-only snapshot of all nine health threshold No.32 rows."""
    codes = tuple(item[0] for item in HEALTH_THRESHOLD_FIELDS.values())
    with transaction.atomic():
        rows = _lock_setting_rows(HEALTH_THRESHOLD_LOCK_ID, codes)
        return _setting_state(rows, codes)


def save_health_thresholds(request, values, *, expected_state=_SETTING_STATE_UNSET):
    """Atomically update the nine optional No.32 thresholds with No.29 histories."""
    if set(values) != set(HEALTH_THRESHOLD_FIELDS):
        raise FacilityOperationError("健康基準値9項目を確認してください。")
    normalized = {}
    for field, value in values.items():
        if value in (None, ""):
            normalized[field] = None
            continue
        if field.startswith("temperature_"):
            try:
                from decimal import Decimal, InvalidOperation
                parsed = Decimal(str(value))
            except (InvalidOperation, ValueError) as exc:
                raise FacilityOperationError("体温基準値は小数第1位までの数値で入力してください。") from exc
            if not parsed.is_finite() or parsed.as_tuple().exponent < -1:
                raise FacilityOperationError("体温基準値は小数第1位までの数値で入力してください。")
            normalized[field] = parsed
        else:
            if isinstance(value, bool) or not str(value).isdigit():
                raise FacilityOperationError("血圧・脈拍・SpO₂基準値は整数で入力してください。")
            parsed = int(value)
            if field != "oxygen_saturation_lower" and parsed < 1:
                raise FacilityOperationError("血圧・脈拍基準値は正整数で入力してください。")
            if field == "oxygen_saturation_lower" and not 0 <= parsed <= 100:
                raise FacilityOperationError("SpO₂下限は0～100の整数で入力してください。")
            normalized[field] = parsed
    for lower, upper in (("temperature_lower", "temperature_upper"), ("systolic_lower", "systolic_upper"),
                         ("diastolic_lower", "diastolic_upper"), ("pulse_lower", "pulse_upper")):
        if normalized[lower] is not None and normalized[upper] is not None and normalized[lower] >= normalized[upper]:
            raise FacilityOperationError("健康基準値の下限は上限より小さい値にしてください。")
    codes = tuple(item[0] for item in HEALTH_THRESHOLD_FIELDS.values())
    if expected_state is not _SETTING_STATE_UNSET:
        _validate_setting_state(expected_state, codes)
    with transaction.atomic():
        actor = _actor_for(request, "BATH_RECORD_SETTING", "manage")
        existing = _lock_setting_rows(HEALTH_THRESHOLD_LOCK_ID, codes)
        if expected_state is not _SETTING_STATE_UNSET:
            current_state = _setting_state(existing, codes)
            if current_state != expected_state:
                raise SettingStateConflict("健康基準値が確認後に変更されました。最新の設定を確認してください。")
        for field, (code, name, unit, kind) in HEALTH_THRESHOLD_FIELDS.items():
            raw = normalized[field]
            row = existing.get(code)
            if raw in (None, ""):
                if row is not None and row.is_active:
                    before = {"setting_code": code, "setting_value": row.setting_value, "is_active": True}
                    row.is_active = False
                    row.save(update_fields=("is_active",))
                    _write_history(entity="No.32", record_id=row.pk, operation=OperationHistory.OperationType.UPDATE,
                                   before=before, after={"setting_code": code, "setting_value": row.setting_value, "is_active": False,
                                                         "health_review_rederived": True}, actor=actor)
                continue
            value = format(raw, "f") if hasattr(raw, "as_tuple") else str(raw)
            if row is not None and row.is_active and row.setting_value == value:
                continue
            before = None if row is None else {"setting_code": code, "setting_value": row.setting_value, "is_active": row.is_active}
            if row is None:
                row = SystemSetting.objects.create(
                    setting_code=code, setting_name=name, setting_category="健康測定",
                    setting_value=value, value_type=kind, unit=unit, is_active=True,
                )
                operation = OperationHistory.OperationType.CREATE
            else:
                row.setting_name, row.setting_category = name, "健康測定"
                row.setting_value, row.value_type, row.unit, row.is_active = value, kind, unit, True
                row.save(update_fields=("setting_name", "setting_category", "setting_value", "value_type", "unit", "is_active"))
                operation = OperationHistory.OperationType.UPDATE
            _write_history(entity="No.32", record_id=row.pk, operation=operation, before=before,
                           after={"setting_code": code, "setting_value": value, "is_active": True,
                                  "health_review_rederived": True}, actor=actor)
    return health_threshold_settings()


@dataclass(frozen=True)
class DayDecision:
    in_service: bool
    operating: bool | None
    attendance: bool | None
    bathing: bool | None
    holiday_unconfirmed: bool
    reason: str
    holiday_name: str = ""


@dataclass(frozen=True)
class FacilityOpeningDecision:
    in_scope: bool
    operating: bool | None
    holiday_unconfirmed: bool
    reason: str
    holiday_name: str = ""
    operation_version: FacilityOperationVersion | None = None
    calendar_exception: FacilityCalendar | None = None


def evaluate_facility_opening(target_date, *, operation_version=_DATABASE_OPERATION, include_calendar=True,
                              confirmed_holidays=None, holiday_data_confirmed=None):
    """Derive the facility-wide opening state from No.31, 38, 39 and 40."""
    if operation_version is _DATABASE_OPERATION:
        operation_version = FacilityOperationVersion.objects.filter(
            effective_date__lte=target_date,
            version_status=FacilityOperationVersion.VersionStatus.REGISTERED,
        ).order_by("-effective_date", "-pk").first()
    if operation_version is None:
        return FacilityOpeningDecision(False, None, False, "施設営業設定の適用開始日前")

    holiday_name = ""
    if confirmed_holidays is None or holiday_data_confirmed is None:
        from core.services.holiday_data import get_holiday_year_data
        year_data = get_holiday_year_data(target_date.year)
        confirmed = year_data.confirmation_status == "確認済み"
        if confirmed:
            holiday_name = next(
                (row.holiday_name for row in year_data.details if row.target_date == target_date), ""
            )
        is_holiday = bool(holiday_name)
        holiday_unconfirmed = not confirmed
    else:
        confirmed = bool(holiday_data_confirmed)
        holiday_unconfirmed = not confirmed
        is_holiday = confirmed and target_date in confirmed_holidays

    calendar_exception = FacilityCalendar.objects.filter(target_date=target_date).first() if include_calendar else None
    if calendar_exception is not None:
        operating = calendar_exception.day_type == FacilityCalendar.DayType.EXTRA_OPEN
        reason = "施設カレンダー例外"
    else:
        weekday = WEEKDAY_INDEX[target_date.weekday()]
        basic_open = getattr(operation_version, weekday) == FacilityOperationVersion.DayValue.OPEN
        if is_holiday:
            operating = (
                operation_version.holiday_policy == FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN
                and basic_open
            )
            reason = f"祝日営業区分・基本曜日（{holiday_name or '祝日・休日'}）"
        else:
            operating = basic_open
            reason = "基本営業曜日" if confirmed else "基本営業曜日による暫定判定"
    return FacilityOpeningDecision(
        True, operating, holiday_unconfirmed, reason, holiday_name,
        operation_version=operation_version, calendar_exception=calendar_exception,
    )


def evaluate_facility_day(facility_user, target_date, *, confirmed_holidays=None, holiday_data_confirmed=None):
    """Derive date status; no daily visit plan is persisted by this function."""
    if facility_user.start_date is None or target_date < facility_user.start_date:
        return DayDecision(False, None, None, None, False, "利用開始日前")
    if facility_user.end_date is not None and target_date > facility_user.end_date:
        return DayDecision(False, None, None, None, False, "利用終了後")
    if facility_user.suspension_start_date and target_date >= facility_user.suspension_start_date:
        if facility_user.resumption_date is None or target_date < facility_user.resumption_date:
            return DayDecision(False, None, None, None, False, "利用休止中")
    weekly = WeeklyPlanVersion.objects.filter(
        facility_user=facility_user,
        effective_date__lte=target_date,
        version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
    ).order_by("-effective_date", "-pk").first()
    if weekly is None:
        return DayDecision(False, None, None, None, False, "基本利用曜日設定が未登録")
    if target_date in {facility_user.start_date, facility_user.resumption_date} and weekly.effective_date != target_date:
        return DayDecision(False, None, None, None, False, "利用開始・再開日と同日の基本利用曜日設定が未登録")
    opening = evaluate_facility_opening(
        target_date, confirmed_holidays=confirmed_holidays,
        holiday_data_confirmed=holiday_data_confirmed,
    )
    if not opening.in_scope:
        return DayDecision(False, None, None, None, False, opening.reason)
    short_day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[target_date.weekday()]
    attendance = getattr(weekly, f"attendance_{short_day}") == WeeklyPlanVersion.DayValue.YES
    bathing = getattr(weekly, f"bathing_{short_day}") == WeeklyPlanVersion.DayValue.YES
    return DayDecision(True, opening.operating, attendance, bathing,
                       opening.holiday_unconfirmed, opening.reason, opening.holiday_name)
