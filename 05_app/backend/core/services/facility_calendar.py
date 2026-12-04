"""No.31 facility calendar exceptions and emergency closure protection."""

from datetime import date

from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from core.models import (
    ActivityObservationRecord, ActivityRecord, BathRecord, FacilityCalendar, FacilityOperationVersion,
    BathPlan, FacilityUser, HealthMeasurementRecord, HealthRecord, MealRecord, OperationHistory,
    OtherRecord, Photo, SystemUser, WaterRecord,
)
from core.services.staff_permissions import has_staff_permission
from core.services.notebooks import lock_notebook_publication_day


class FacilityCalendarError(Exception):
    """An exception change cannot be safely completed."""


def _require_postgres():
    if connection.vendor != "postgresql":
        raise FacilityCalendarError("施設カレンダー操作にはPostgreSQLが必要です。")


def _actor(request, operation):
    if not has_staff_permission(request, "CALENDAR_EXCEPTION", operation):
        raise FacilityCalendarError("この操作を実行する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise FacilityCalendarError("操作職員を確認できません。") from exc


def _snapshot(row):
    if row is None:
        return None
    return {"target_date": row.target_date.isoformat(), "day_type": row.day_type,
            "name_reason": row.name_reason, "remarks": row.remarks}


def _lock_day(target_date):
    # Serializes requests even when the unique date row does not exist yet.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"project-a:no31:{target_date.isoformat()}"])


def _baseline_open(target_date):
    from core.services.facility_operations import evaluate_facility_opening

    decision = evaluate_facility_opening(target_date, include_calendar=False)
    if not decision.in_scope or decision.operating is None:
        raise FacilityCalendarError("対象日の基本営業設定を確認できません。")
    return decision.operating


def _write_history(record_id, operation, before, after, actor, nonce, reason=""):
    OperationHistory.objects.create(
        target_entity="No.31", target_record_id=str(record_id), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
        change_details={"before": before, "after": after, "reason": reason, "request_nonce": nonce},
    )


def _nonce_used(nonce):
    return OperationHistory.objects.filter(change_details__request_nonce=nonce).exists()


def _date_has_blocking_records(target_date):
    # FOR UPDATE on every No.4 parent serializes with business-record writers,
    # which take the same parent lock before inserting FK-linked records/tags.
    list(FacilityUser.objects.select_for_update().order_by("pk").values_list("pk", flat=True))
    day_q = Q(created_at__date=target_date)
    return any((
        HealthRecord.objects.filter(target_date=target_date).exists(),
        HealthMeasurementRecord.objects.filter(measured_at__date=target_date).exists(),
        BathRecord.objects.filter(bath_plan__target_date=target_date).exists(),
        MealRecord.objects.filter(meal_menu__target_date=target_date).exists(),
        WaterRecord.objects.filter(created_at__date=target_date).exists(),
        ActivityRecord.objects.filter(day_q).exists(),
        ActivityObservationRecord.objects.filter(activity_record__created_at__date=target_date).exists(),
        OtherRecord.objects.filter(day_q).exists(),
        Photo.objects.filter(
            Q(captured_at__date=target_date) | (Q(captured_at__isnull=True) & Q(created_at__date=target_date)),
            facility_user_relations__isnull=False,
        ).exists(),
    ))


def bath_plan_closure_impact(target_date):
    """Return the current No.10 impact preview and stable IDs for save-time revalidation."""
    rows = list(BathPlan.objects.filter(target_date=target_date).select_related("bath_slot").order_by("pk"))
    plans = [{
        "id": row.pk,
        "bath_slot_id": row.bath_slot_id,
        "facility_user_id": row.facility_user_id,
        "assigned_staff_id": row.assigned_staff_id,
    } for row in rows]
    return {
        "plans": plans,
        "count": len(rows),
        "with_user": sum(row.facility_user_id is not None for row in rows),
        "with_staff": sum(row.assigned_staff_id is not None for row in rows),
        "user_only": sum(row.facility_user_id is not None and row.assigned_staff_id is None for row in rows),
        "staff_only": sum(row.facility_user_id is None and row.assigned_staff_id is not None for row in rows),
    }


def _check_closure_impact(expected, target_date, before):
    calendar_values = {key: expected.get(key) for key in ("target_date", "day_type", "name_reason", "remarks")}
    expected_calendar = None if all(value is None for value in calendar_values.values()) else calendar_values
    if expected_calendar != before:
        raise FacilityCalendarError("対象例外が他の操作で変更されています。再読み込みしてください。")
    current = bath_plan_closure_impact(target_date)["plans"]
    if expected.get("bath_plans") != current:
        raise FacilityCalendarError("入浴予定が確認後に変更されています。影響を再確認してください。")


def change_calendar_exception(request, *, action, target_date, day_type=None, name_reason="", remarks="",
                               nonce, expected=None, reason="", confirm_change=False, before_open=False,
                               source_date=None):
    """Create/update/delete future exceptions or perform the two approved same-day close paths."""
    _require_postgres()
    today = timezone.localdate()
    if not isinstance(target_date, date) or action not in {"create", "edit", "delete", "emergency_close", "emergency_remove"}:
        raise FacilityCalendarError("操作内容を確認してください。")
    if action in {"delete", "emergency_remove"} and source_date not in (None, target_date):
        raise FacilityCalendarError("削除対象の日付が一致しません。再読み込みしてください。")
    operation = {"create": "create", "edit": "edit", "delete": "delete",
                 "emergency_close": "manage", "emergency_remove": "manage"}[action]
    from core.services.bath_plans import delete_day_plans_for_closure
    try:
        with transaction.atomic():
            actor = _actor(request, operation)
            lock_dates = sorted({target_date, source_date} if source_date else {target_date})
            for lock_date in lock_dates:
                # Acquire the shared publication lock before No.31's legacy day lock.
                # No.10/No.18 use the same order, preventing lock-order deadlocks.
                lock_notebook_publication_day(lock_date)
                _lock_day(lock_date)
            if _nonce_used(nonce):
                raise FacilityCalendarError("この操作はすでに処理されています。")
            lookup_date = source_date if action in {"edit", "delete", "emergency_remove"} and source_date else target_date
            row = FacilityCalendar.objects.select_for_update().filter(target_date=lookup_date).first()
            before = _snapshot(row)
            record_id = row.pk if row else None
            baseline_open = _baseline_open(target_date)
            if action in {"create", "edit", "delete"}:
                if target_date <= today:
                    raise FacilityCalendarError("通常の変更は明日以降の日付を指定してください。")
                if not confirm_change:
                    raise FacilityCalendarError("対象と変更内容を確認してください。")
                if action in {"edit", "delete"} and expected is None:
                    raise FacilityCalendarError("変更前の内容を確認できません。再読み込みしてください。")
                closure_on_delete = action == "delete" and row is not None and row.day_type == FacilityCalendar.DayType.EXTRA_OPEN and not baseline_open
                if expected is not None:
                    if closure_on_delete:
                        _check_closure_impact(expected, target_date, before)
                    elif expected != before:
                        raise FacilityCalendarError("対象が他の操作で変更されています。再読み込みしてください。")
                if action == "create":
                    if row is not None:
                        raise FacilityCalendarError("対象日に例外が登録済みです。")
                    if day_type not in FacilityCalendar.DayType.values or (day_type == FacilityCalendar.DayType.CLOSED) != baseline_open:
                        raise FacilityCalendarError("通常営業・休業と反対の日区分を指定してください。")
                    row = FacilityCalendar.objects.create(target_date=target_date, day_type=day_type,
                                                         name_reason=name_reason.strip(), remarks=remarks.strip())
                    record_id = row.pk
                    op = OperationHistory.OperationType.CREATE
                elif action == "edit":
                    target_occupied = FacilityCalendar.objects.filter(target_date=target_date).exclude(pk=row.pk if row else None).exists()
                    if row is None or target_occupied or day_type not in FacilityCalendar.DayType.values or (day_type == FacilityCalendar.DayType.CLOSED) != baseline_open:
                        raise FacilityCalendarError("対象例外または日区分を確認してください。")
                    row.target_date, row.day_type, row.name_reason, row.remarks = target_date, day_type, name_reason.strip(), remarks.strip()
                    row.save(update_fields=("target_date", "day_type", "name_reason", "remarks"))
                    op = OperationHistory.OperationType.UPDATE
                else:
                    if row is None:
                        raise FacilityCalendarError("削除対象がありません。")
                    if closure_on_delete:
                        if _date_has_blocking_records(target_date):
                            raise FacilityCalendarError("対象日の業務記録または利用者タグ付き写真があるため休業化できません。")
                        delete_day_plans_for_closure(
                            target_date, actor=actor, reason="臨時営業例外の取消による休業化に伴う削除",
                        )
                    record_id = row.pk
                    row.delete()
                    op = OperationHistory.OperationType.DELETE
            else:
                if target_date != today or not confirm_change or not before_open:
                    raise FacilityCalendarError("当日休業化は当日かつ営業開始前の明示確認が必要です。")
                if not reason.strip():
                    raise FacilityCalendarError("当日休業化の理由を入力してください。")
                if expected is None:
                    raise FacilityCalendarError("対象日と入浴予定の影響を確認できません。再読み込みしてください。")
                _check_closure_impact(expected, target_date, before)
                if _date_has_blocking_records(target_date):
                    raise FacilityCalendarError("対象日の業務記録または利用者タグ付き写真があるため休業化できません。")
                if action == "emergency_close":
                    if row is not None or not baseline_open:
                        raise FacilityCalendarError("通常営業日の当日休業化だけを実行できます。")
                    row = FacilityCalendar.objects.create(target_date=target_date, day_type=FacilityCalendar.DayType.CLOSED,
                                                         name_reason=(name_reason.strip() or "当日緊急休業"), remarks=remarks.strip())
                    record_id = row.pk
                    op = OperationHistory.OperationType.CREATE
                    delete_day_plans_for_closure(target_date, actor=actor)
                else:
                    if row is None or row.day_type != FacilityCalendar.DayType.EXTRA_OPEN or baseline_open:
                        raise FacilityCalendarError("当日臨時営業を通常休業へ戻す操作だけを実行できます。")
                    delete_day_plans_for_closure(
                        target_date, actor=actor, reason="臨時営業取消による休業化に伴う削除",
                    )
                    record_id = row.pk
                    row.delete()
                    op = OperationHistory.OperationType.DELETE
            after = _snapshot(row) if action in {"create", "edit", "emergency_close"} else None
            _write_history(record_id, op, before, after, actor, nonce, reason.strip())
            return row
    except FacilityCalendarError:
        raise
    except Exception as exc:
        raise FacilityCalendarError("施設カレンダーを保存できませんでした。変更は取り消されました。") from exc
