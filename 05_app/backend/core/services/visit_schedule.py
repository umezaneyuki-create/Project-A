"""No.9 operations and non-persistent daily attendance derivation."""

from dataclasses import dataclass
from datetime import date

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import (
    FacilityUser,
    BathRecord,
    OtherRecord,
    OperationHistory,
    SystemLog,
    SystemUser,
    VisitPlanChange,
    WeeklyPlanVersion,
)
from core.services.facility_operations import evaluate_facility_day
from core.services.facility_user_management import applicable_weekly_plan, derive_facility_user_status
from core.services.staff_permissions import has_staff_permission
from core.services.system_log_reader import make_safe_error_info


class VisitScheduleOperationError(Exception):
    """A requested No.9 operation cannot be safely completed."""


@dataclass(frozen=True)
class DailyVisit:
    facility_user: FacilityUser
    target_date: date
    status: str
    bathing_preference: str
    review_required: bool
    review_reason: str
    operating: bool | None
    holiday_unconfirmed: bool
    changes: tuple[VisitPlanChange, ...]


WEEKDAY_SHORT = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _staff_actor(request, operation):
    if not has_staff_permission(request, "VISIT_CHANGE", operation):
        raise VisitScheduleOperationError("来所予定・出欠を操作する権限がありません。")
    try:
        return SystemUser.objects.get(
            pk=request.user.pk,
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
    except SystemUser.DoesNotExist as exc:
        raise VisitScheduleOperationError("操作職員を確認できません。") from exc


def _snapshot(change):
    return {
        "facility_user_id": change.facility_user_id,
        "target_date": change.target_date.isoformat(),
        "change_category": change.change_category,
        "bathing_preference": change.bathing_preference,
        "applicant_type": change.applicant_type,
        "applicant_name": change.applicant_name,
        "reason": change.reason,
        "supplement": change.supplement,
        "is_active": change.is_active,
    }


def _write_history(*, change, operation, before, after, actor=None, reason=None):
    details = {"before": before, "after": after}
    if reason:
        details["reason"] = reason
    OperationHistory.objects.create(
        target_entity="No.9",
        target_record_id=str(change.pk),
        operation_type=operation,
        actor_type=(OperationHistory.ActorType.SYSTEM if actor is None else OperationHistory.ActorType.SYSTEM_USER),
        actor=actor,
        operated_at=timezone.now(),
        change_details=details,
    )


def _lock_facility_user(facility_user_id):
    try:
        return FacilityUser.objects.select_for_update().get(pk=facility_user_id)
    except FacilityUser.DoesNotExist as exc:
        raise VisitScheduleOperationError("施設利用者を確認できません。") from exc


def _weekday_value(version, prefix, target_date):
    if version is None:
        return None
    return getattr(version, f"{prefix}_{WEEKDAY_SHORT[target_date.weekday()]}")


def _recheck_locked(facility_user, target_date, old_weekly, new_weekly):
    """Apply only DEC-130 transitions; caller holds the No.4 row lock."""
    if target_date < timezone.localdate() or old_weekly is None or new_weekly is None:
        return 0
    old_attendance = _weekday_value(old_weekly, "attendance", target_date)
    new_attendance = _weekday_value(new_weekly, "attendance", target_date)
    new_bathing = _weekday_value(new_weekly, "bathing", target_date)
    deactivated = 0
    rows = VisitPlanChange.objects.select_for_update().filter(
        facility_user=facility_user, target_date=target_date, is_active=True,
    ).order_by("pk")
    for change in rows:
        should_deactivate = (
            change.change_category == VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE
            and old_attendance == WeeklyPlanVersion.DayValue.YES
            and new_attendance == WeeklyPlanVersion.DayValue.NO
        ) or (
            change.change_category == VisitPlanChange.ChangeCategory.ADDITIONAL_USE
            and old_attendance == WeeklyPlanVersion.DayValue.NO
            and new_attendance == WeeklyPlanVersion.DayValue.YES
            and change.bathing_preference == (
                VisitPlanChange.BathingPreference.YES
                if new_bathing == WeeklyPlanVersion.DayValue.YES
                else VisitPlanChange.BathingPreference.NO
            )
        )
        if not should_deactivate:
            continue
        before = _snapshot(change)
        change.is_active = False
        change.save(update_fields=("is_active", "updated_at"))
        _write_history(
            change=change,
            operation=OperationHistory.OperationType.STATUS_CHANGE,
            before=before,
            after={**before, "is_active": False},
            reason="No.37基本曜日設定変更による自動無効化",
        )
        deactivated += 1
    return deactivated


def recheck_after_weekly_plan_registration(facility_user, new_weekly):
    """Recheck only affected current/future No.9 rows within the No.37 transaction."""
    today = timezone.localdate()
    first_date = max(today, new_weekly.effective_date)
    next_weekly = WeeklyPlanVersion.objects.filter(
        facility_user=facility_user,
        version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
        effective_date__gt=new_weekly.effective_date,
    ).order_by("effective_date", "pk").first()
    affected = VisitPlanChange.objects.filter(
        facility_user=facility_user,
        is_active=True,
        target_date__gte=first_date,
    )
    if next_weekly:
        affected = affected.filter(target_date__lt=next_weekly.effective_date)
    dates = list(affected.order_by().values_list("target_date", flat=True).distinct())
    old_weekly = WeeklyPlanVersion.objects.filter(
        facility_user=facility_user,
        version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
        effective_date__lt=new_weekly.effective_date,
    ).order_by("-effective_date", "-pk").first()
    return sum(_recheck_locked(facility_user, day, old_weekly, new_weekly) for day in dates)


def recheck_target_day(target_date=None):
    """Recheck the process-day only. Old missed days are deliberately untouched."""
    today = timezone.localdate()
    target_date = target_date or today
    if target_date != today:
        raise VisitScheduleOperationError("自動再判定の対象日は実行日の当日に限られます。")
    user_ids = list(VisitPlanChange.objects.filter(
        target_date=today, is_active=True,
    ).order_by().values_list("facility_user_id", flat=True).distinct())
    changed = 0
    for user_id in user_ids:
        with transaction.atomic():
            facility_user = _lock_facility_user(user_id)
            current = applicable_weekly_plan(facility_user, today)
            previous = WeeklyPlanVersion.objects.filter(
                facility_user=facility_user,
                effective_date__lt=today,
                version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
            ).order_by("-effective_date", "-pk").first()
            changed_for_user = _recheck_locked(facility_user, today, previous, current)
            assert_insights_remain_visit_days(facility_user, {today})
            changed += changed_for_user
    return changed


def derive_daily_visit(facility_user, target_date, *, confirmed_holidays=None, holiday_data_confirmed=None):
    """Derive attendance and bathing from No.4, No.37, No.9, and No.38/31."""
    decision = evaluate_facility_day(
        facility_user, target_date,
        confirmed_holidays=confirmed_holidays,
        holiday_data_confirmed=holiday_data_confirmed,
    )
    changes = tuple(VisitPlanChange.objects.filter(
        facility_user=facility_user, target_date=target_date, is_active=True,
    ).order_by("pk"))
    by_category = {row.change_category: row for row in changes}
    weekly = applicable_weekly_plan(facility_user, target_date)
    extra = by_category.get(VisitPlanChange.ChangeCategory.ADDITIONAL_USE)
    scheduled_absence = by_category.get(VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)
    same_day_absence = by_category.get(VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
    content_change = by_category.get(VisitPlanChange.ChangeCategory.CONTENT_CHANGE)

    review_required = False
    review_reason = ""
    if not decision.in_service:
        status = "対象外"
        if changes:
            review_required, review_reason = True, decision.reason
    elif decision.operating is False:
        status = "休業"
    elif same_day_absence:
        status = "当日欠席"
    elif scheduled_absence:
        status = "予定欠席"
    elif extra:
        status = "追加利用"
    elif decision.attendance:
        status = "基本利用"
    elif weekly is None:
        status = "基本曜日未設定"
    else:
        status = "来所予定なし"

    if not decision.in_service and changes:
        review_required, review_reason = True, decision.reason
    if weekly is None and changes:
        review_required, review_reason = True, "基本利用曜日設定が未登録"
    if extra and weekly is not None:
        basic_attendance = _weekday_value(weekly, "attendance", target_date)
        basic_bathing = _weekday_value(weekly, "bathing", target_date)
        effective_bath = content_change.bathing_preference if content_change else extra.bathing_preference
        if basic_attendance == WeeklyPlanVersion.DayValue.YES and effective_bath != (
            VisitPlanChange.BathingPreference.YES
            if basic_bathing == WeeklyPlanVersion.DayValue.YES
            else VisitPlanChange.BathingPreference.NO
        ):
            review_required, review_reason = True, "追加利用の入浴希望と基本入浴設定が一致しません"

    if content_change:
        bathing = content_change.bathing_preference
    elif extra:
        bathing = extra.bathing_preference
    elif weekly is not None and decision.in_service:
        bathing = VisitPlanChange.BathingPreference.YES if decision.bathing else VisitPlanChange.BathingPreference.NO
    else:
        bathing = "－"
    if status in {"対象外", "休業", "当日欠席", "予定欠席", "来所予定なし", "基本曜日未設定"}:
        bathing = "－"
    return DailyVisit(
        facility_user=facility_user, target_date=target_date, status=status,
        bathing_preference=bathing, review_required=review_required,
        review_reason=review_reason, operating=decision.operating,
        holiday_unconfirmed=decision.holiday_unconfirmed, changes=changes,
    )


def assert_insights_remain_visit_days(facility_user, target_dates=None):
    """Refuse schedule changes that would leave a registered No.23 off-visit."""
    dates = set(target_dates) if target_dates is not None else {
        timezone.localdate(record.created_at)
        for record in OtherRecord.objects.filter(facility_user=facility_user).only("created_at")
    }
    if target_dates is not None:
        dates.intersection_update(
            timezone.localdate(record.created_at)
            for record in OtherRecord.objects.filter(facility_user=facility_user).only("created_at")
        )
    for target_date in sorted(dates):
        if derive_daily_visit(facility_user, target_date).status not in {"基本利用", "追加利用"}:
            raise VisitScheduleOperationError(
                "対象日には気づき記録が登録されています。登録済み記録と利用予定の整合性を維持するため、この変更はできません。"
            )


def create_visit_change(request, *, facility_user_id, target_date, category, applicant_type,
                        applicant_name, reason, supplement="", bathing_preference=None):
    if target_date < timezone.localdate():
        raise VisitScheduleOperationError("過去日の利用予定変更は登録できません。")
    try:
        with transaction.atomic():
            actor = _staff_actor(request, "create")
            if target_date == timezone.localdate():
                from core.services.bath_plans import BathPlanError, lock_day
                try:
                    lock_day(target_date)
                except BathPlanError as exc:
                    raise VisitScheduleOperationError(str(exc)) from exc
            facility_user = _lock_facility_user(facility_user_id)
            if derive_facility_user_status(facility_user, target_date) != "利用中":
                raise VisitScheduleOperationError("対象日は利用可能期間外です。")
            weekly = applicable_weekly_plan(facility_user, target_date)
            base_attendance = _weekday_value(weekly, "attendance", target_date)
            active = VisitPlanChange.objects.select_for_update().filter(
                facility_user=facility_user, target_date=target_date, is_active=True,
            )
            existing = {row.change_category: row for row in active.order_by("pk")}
            if category == VisitPlanChange.ChangeCategory.ADDITIONAL_USE:
                if base_attendance == WeeklyPlanVersion.DayValue.YES:
                    raise VisitScheduleOperationError("基本通所曜日が○の利用者は追加利用の対象外です。")
            elif category == VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE:
                if target_date <= timezone.localdate() or base_attendance != WeeklyPlanVersion.DayValue.YES:
                    raise VisitScheduleOperationError("予定欠席は明日以降の基本利用日に登録してください。")
                if VisitPlanChange.ChangeCategory.ADDITIONAL_USE in existing:
                    raise VisitScheduleOperationError("追加利用者の明日以降の取消は追加利用の取消として扱います。")
            elif category == VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE:
                if target_date != timezone.localdate():
                    raise VisitScheduleOperationError("当日欠席は本日分に限ります。")
                if BathRecord.objects.filter(
                    bath_plan__target_date=target_date, bath_plan__facility_user=facility_user,
                ).exists():
                    raise VisitScheduleOperationError("入浴記録があるため、当日欠席へ変更できません。")
            elif category == VisitPlanChange.ChangeCategory.CONTENT_CHANGE:
                if (
                    target_date == timezone.localdate()
                    and bathing_preference == VisitPlanChange.BathingPreference.NO
                    and BathRecord.objects.filter(
                        bath_plan__target_date=target_date,
                        bath_plan__facility_user=facility_user,
                    ).exists()
                ):
                    raise VisitScheduleOperationError(
                        "入浴記録があるため、通常の入浴希望変更はできません。"
                    )
            else:
                raise VisitScheduleOperationError("変更区分を確認してください。")
            if category in existing:
                raise VisitScheduleOperationError("同じ利用者・対象日・変更区分の有効記録が既にあります。")
            if category in (VisitPlanChange.ChangeCategory.ADDITIONAL_USE, VisitPlanChange.ChangeCategory.CONTENT_CHANGE):
                if bathing_preference not in VisitPlanChange.BathingPreference.values:
                    raise VisitScheduleOperationError("入浴希望を選択してください。")
            elif bathing_preference not in (None, ""):
                raise VisitScheduleOperationError("この変更区分では入浴希望を指定できません。")
            if applicant_type not in VisitPlanChange.ApplicantType.values or applicant_type == VisitPlanChange.ApplicantType.FACILITY_CORRECTION:
                raise VisitScheduleOperationError("申請者区分を確認してください。")
            if applicant_type != VisitPlanChange.ApplicantType.FACILITY_CORRECTION and not applicant_name.strip():
                raise VisitScheduleOperationError("申請者名を入力してください。")
            if not reason.strip():
                raise VisitScheduleOperationError("理由を入力してください。")
            change = VisitPlanChange.objects.create(
                facility_user=facility_user, target_date=target_date, change_category=category,
                bathing_preference=bathing_preference or None, applicant_type=applicant_type,
                applicant_name=applicant_name.strip(), reason=reason.strip(), supplement=supplement.strip(),
            )
            assert_insights_remain_visit_days(facility_user, {target_date})
            _write_history(change=change, operation=OperationHistory.OperationType.CREATE,
                           before=None, after=_snapshot(change), actor=actor)
            if target_date == timezone.localdate() and (
                category == VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE
                or (category == VisitPlanChange.ChangeCategory.CONTENT_CHANGE
                    and bathing_preference == VisitPlanChange.BathingPreference.NO)
            ):
                from core.services.bath_plans import release_user_assignment
                try:
                    release_user_assignment(
                        target_date, facility_user, actor=actor,
                        reason=("No.9当日欠席に伴う利用者割当解除" if category == VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE
                                else "No.9入浴希望なしへの変更に伴う利用者割当解除"),
                    )
                except Exception as exc:
                    raise VisitScheduleOperationError("No.9と日別入浴予定の整合処理に失敗しました。変更は取り消されました。") from exc
            return change
    except IntegrityError as exc:
        raise VisitScheduleOperationError("同じ変更が同時に登録されました。最新の一覧を確認してください。") from exc


def cancel_visit_change(request, *, change_id, reason=""):
    if not reason.strip():
        raise VisitScheduleOperationError("取消理由を入力してください。")
    try:
        with transaction.atomic():
            actor = _staff_actor(request, "delete")
            existing = VisitPlanChange.objects.only("facility_user_id").get(pk=change_id)
            facility_user = _lock_facility_user(existing.facility_user_id)
            change = VisitPlanChange.objects.select_for_update().get(pk=change_id, facility_user=facility_user)
            if not change.is_active:
                raise VisitScheduleOperationError("この利用予定変更は既に取り消されています。")
            if change.target_date < timezone.localdate():
                raise VisitScheduleOperationError("過去日の利用予定変更はA-3から取り消せません。")
            if (change.change_category == VisitPlanChange.ChangeCategory.ADDITIONAL_USE
                    and change.target_date <= timezone.localdate()):
                raise VisitScheduleOperationError("追加利用の取消は翌日以降に行ってください。当日は当日欠席を登録してください。")
            before = _snapshot(change)
            change.is_active = False
            change.save(update_fields=("is_active", "updated_at"))
            assert_insights_remain_visit_days(facility_user, {change.target_date})
            _write_history(change=change, operation=OperationHistory.OperationType.STATUS_CHANGE,
                           before=before, after=_snapshot(change), actor=actor, reason=reason.strip())
            return change
    except VisitPlanChange.DoesNotExist as exc:
        raise VisitScheduleOperationError("対象の利用予定変更が見つかりません。") from exc


def log_recheck_failure(exc, *, target_date=None):
    """Record technical failure through No.30 without swallowing the job error."""
    SystemLog.objects.create(
        occurred_at=timezone.now(), log_level=SystemLog.LogLevel.ERROR,
        source="No.9日別再判定",
        event_details="日別来所状態の再判定に失敗しました。処理は完了扱いにしていません。",
        related_info={"target_date": (target_date or timezone.localdate()).isoformat()},
        error_info=make_safe_error_info("VISIT_SCHEDULE_ERROR"),
    )
