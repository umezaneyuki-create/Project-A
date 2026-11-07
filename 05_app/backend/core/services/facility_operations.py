"""Minimal, fail-closed operations for No.31, 32, 37 and 38."""

from dataclasses import dataclass
from datetime import date

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core.models import (
    FacilityCalendar,
    FacilityOperationVersion,
    OperationHistory,
    SystemSetting,
    SystemUser,
    WeeklyPlanVersion,
)
from core.services.staff_permissions import has_staff_permission


WATER_CUP_ML_CODE = "WATER_CUP_STANDARD_ML"
OPERATION_SETTING_LOCK_ID = 0x50524A4100000005
WATER_SETTING_LOCK_ID = 0x50524A4100000006
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_INDEX = {0: "monday", 1: "tuesday", 2: "wednesday", 3: "thursday", 4: "friday", 5: "saturday", 6: "sunday"}
WEEKLY_FIELDS = tuple(f"attendance_{day}" for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")) + tuple(
    f"bathing_{day}" for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
)
OPERATION_FIELDS = tuple(WEEKDAY_INDEX.values())


class FacilityOperationError(Exception):
    """An operation cannot be completed without violating approved rules."""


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


def save_water_cup_ml(request, raw_value):
    """Create/update only the approved water-cup conversion setting."""
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise FacilityOperationError("1～1,000mLの整数を入力してください。") from exc
    if str(value) != str(raw_value).strip() or not 1 <= value <= 1000:
        raise FacilityOperationError("1～1,000mLの整数を入力してください。")
    with transaction.atomic():
        actor = _actor_for(request, "BATH_RECORD_SETTING", "manage")
        if connection.vendor != "postgresql":
            raise FacilityOperationError("水分設定の排他制御を利用できません。")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WATER_SETTING_LOCK_ID])
        setting = SystemSetting.objects.select_for_update().filter(setting_code=WATER_CUP_ML_CODE).first()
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


@dataclass(frozen=True)
class DayDecision:
    in_service: bool
    operating: bool | None
    attendance: bool | None
    bathing: bool | None
    holiday_unconfirmed: bool
    reason: str


def evaluate_facility_day(facility_user, target_date, *, confirmed_holidays=(), holiday_data_confirmed=False):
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
    operation = FacilityOperationVersion.objects.filter(
        effective_date__lte=target_date,
        version_status=FacilityOperationVersion.VersionStatus.REGISTERED,
    ).order_by("-effective_date", "-pk").first()
    if operation is None:
        return DayDecision(False, None, None, None, False, "施設営業設定の適用開始日前")
    weekday = WEEKDAY_INDEX[target_date.weekday()]
    calendar = FacilityCalendar.objects.filter(target_date=target_date).first()
    if calendar:
        operating = calendar.day_type == FacilityCalendar.DayType.EXTRA_OPEN
        reason = "施設カレンダー例外"
    elif holiday_data_confirmed and target_date in confirmed_holidays:
        operating = (
            operation.holiday_policy == FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN
            and getattr(operation, weekday) == FacilityOperationVersion.DayValue.OPEN
        )
        reason = "祝日営業区分と基本曜日"
    else:
        operating = getattr(operation, weekday) == FacilityOperationVersion.DayValue.OPEN
        reason = "基本営業曜日による暫定判定"
    short_day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[target_date.weekday()]
    attendance = getattr(weekly, f"attendance_{short_day}") == WeeklyPlanVersion.DayValue.YES
    bathing = getattr(weekly, f"bathing_{short_day}") == WeeklyPlanVersion.DayValue.YES
    return DayDecision(True, operating, attendance, bathing, not holiday_data_confirmed, reason)
