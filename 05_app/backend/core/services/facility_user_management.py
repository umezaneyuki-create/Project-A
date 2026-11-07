"""Minimal No.4 registration and initial start-date operations."""

from datetime import date

from django.db import transaction
from django.utils import timezone

from core.models import FacilityUser, OperationHistory, SystemUser, WeeklyPlanVersion
from core.services.staff_permissions import has_staff_permission


class FacilityUserOperationError(Exception):
    """A facility-user operation cannot safely be completed."""


def _actor_for(request, business_function, operation):
    if not has_staff_permission(request, business_function, operation):
        raise FacilityUserOperationError("この操作を実行する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise FacilityUserOperationError("操作者を確認できません。") from exc


def _history(*, actor, record_id, operation, before, after):
    OperationHistory.objects.create(
        target_entity="No.4",
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": before, "after": after},
    )


def _serializable(values):
    return {key: value.isoformat() if isinstance(value, date) else value for key, value in values.items()}


def create_facility_user(request, values):
    """Create No.4 with a NULL start date; never create No.1 or No.9 data."""
    required = {"full_name", "name_kana", "care_level"}
    if not required.issubset(values):
        raise FacilityUserOperationError("氏名・氏名カナ・要介護度が必要です。")
    with transaction.atomic():
        actor = _actor_for(request, "CLIENT_MANAGE", "create")
        user = FacilityUser.objects.create(**values, start_date=None)
        _history(
            actor=actor,
            record_id=user.pk,
            operation=OperationHistory.OperationType.CREATE,
            before=None,
            after=_serializable(values),
        )
        return user


def register_facility_user_start_date(request, facility_user_id, start_date):
    """Set the first start date only when same-day registered No.37 exists."""
    if not isinstance(start_date, date):
        raise FacilityUserOperationError("利用開始日を確認してください。")
    with transaction.atomic():
        actor = _actor_for(request, "CLIENT_MANAGE", "edit")
        try:
            facility_user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
        except FacilityUser.DoesNotExist as exc:
            raise FacilityUserOperationError("施設利用者を確認できません。") from exc
        if facility_user.start_date is not None:
            raise FacilityUserOperationError("利用開始日はすでに登録されています。")
        if facility_user.end_date is not None or facility_user.suspension_start_date is not None or facility_user.resumption_date is not None:
            raise FacilityUserOperationError("この利用期間は初回利用開始登録の対象外です。")
        if not WeeklyPlanVersion.objects.filter(
            facility_user=facility_user,
            effective_date=start_date,
            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
        ).exists():
            raise FacilityUserOperationError("利用開始日と同日付の登録済み基本利用曜日設定がありません。先に③-Bで設定してください。")
        before = {"start_date": None}
        facility_user.start_date = start_date
        facility_user.save(update_fields=("start_date", "updated_at"))
        _history(
            actor=actor,
            record_id=facility_user.pk,
            operation=OperationHistory.OperationType.STATUS_CHANGE,
            before=before,
            after={"start_date": start_date.isoformat()},
        )
        return facility_user


def derive_facility_user_status(facility_user, as_of=None):
    """Derive the approved four utilization states from No.4 date fields."""
    as_of = as_of or timezone.localdate()
    if facility_user.start_date is None:
        return "利用終了" if facility_user.end_date is not None else "利用開始前"
    if facility_user.end_date is not None and as_of > facility_user.end_date:
        return "利用終了"
    if facility_user.suspension_start_date is not None and as_of >= facility_user.suspension_start_date:
        if facility_user.resumption_date is None or as_of < facility_user.resumption_date:
            return "休止"
    if as_of < facility_user.start_date:
        return "利用開始前"
    return "利用中"


def applicable_weekly_plan(facility_user, target_date=None):
    target_date = target_date or timezone.localdate()
    return WeeklyPlanVersion.objects.filter(
        facility_user=facility_user,
        effective_date__lte=target_date,
        version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
    ).order_by("-effective_date", "-pk").first()


def weekday_labels(version, kind):
    """Return UI labels distinguishing missing configuration from all-off."""
    if version is None:
        return "未設定"
    fields = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
    labels = ("日", "月", "火", "水", "木", "金", "土")
    selected = [label for day, label in zip(fields, labels) if getattr(version, f"{kind}_{day}") == WeeklyPlanVersion.DayValue.YES]
    return "・".join(selected) if selected else "設定なし"
