"""Transactional No.6 activity-plan operations."""

from datetime import date, time
from hashlib import sha256
from uuid import uuid4

from django.apps import apps
from django.core import signing
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core.models import ActivityMaster, ActivityPlan, OperationHistory, SystemUser
from core.services.staff_permissions import has_staff_permission


TOKEN_SALT = "project-a.activity-plan-operation"
TOKEN_MAX_AGE_SECONDS = 1800
ENTITY = "No.6"


class ActivityPlanOperationError(Exception):
    """An activity-plan operation could not safely be completed."""


def _lock(key):
    lock_id = int.from_bytes(sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])


def _decode(request, token, operation, record_id=None):
    try:
        payload = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE_SECONDS)
        if payload.get("actor_id") != int(request.user.pk) or payload.get("operation") != operation:
            raise signing.BadSignature("operation mismatch")
        if record_id is not None and payload.get("record_id") != int(record_id):
            raise signing.BadSignature("record mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise ActivityPlanOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def issue_create_token(*, actor_id):
    return signing.dumps({"actor_id": int(actor_id), "operation": "create", "nonce": uuid4().hex}, salt=TOKEN_SALT)


def issue_record_token(*, actor_id, record, operation):
    if operation not in ("edit", "delete"):
        raise ValueError("Unsupported activity-plan operation")
    return signing.dumps({
        "actor_id": int(actor_id), "operation": operation, "record_id": int(record.pk),
        "updated_at": record.updated_at.isoformat(), "nonce": uuid4().hex,
    }, salt=TOKEN_SALT)


def _actor(request, operation):
    if not has_staff_permission(request, "ACTIVITY_PLAN", operation):
        raise ActivityPlanOperationError("活動予定の操作権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise ActivityPlanOperationError("操作職員を確認できません。") from exc


def _snapshot(record):
    if record is None:
        return None
    return {
        "activity_master_id": record.activity_master_id,
        "target_date": record.target_date.isoformat(),
        "start_time": record.start_time.isoformat() if record.start_time else None,
        "end_time": record.end_time.isoformat() if record.end_time else None,
        "plan_description": record.plan_description,
        "place": record.place,
        "assigned_staff_id": record.assigned_staff_id,
        "notes": record.notes,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def _history(*, record_id, actor, operation, before, after, nonce):
    OperationHistory.objects.create(
        target_entity=ENTITY, target_record_id=str(record_id), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
        change_details={"before": before, "after": after, "request_nonce": nonce},
    )


def _nonce_used(nonce):
    return OperationHistory.objects.filter(target_entity=ENTITY, change_details__request_nonce=nonce).exists()


def _as_time(value):
    if value in (None, ""):
        return None
    if isinstance(value, time):
        return value
    try:
        return time.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ActivityPlanOperationError("開始・終了予定時刻を確認してください。") from exc


def _validate_values(*, activity_master_id, target_date, start_time, end_time, place,
                     plan_description, notes, assigned_staff_id, preserve_inactive_activity_id=None,
                     preserve_staff_id=None):
    if not isinstance(target_date, date):
        raise ActivityPlanOperationError("実施予定日を確認してください。")
    if (start_time is None) != (end_time is None):
        raise ActivityPlanOperationError("開始・終了予定時刻は両方入力するか、両方未入力にしてください。")
    if start_time is not None and end_time <= start_time:
        raise ActivityPlanOperationError("終了予定時刻は開始予定時刻より後にしてください。")
    if not isinstance(place, str) or not place.strip():
        raise ActivityPlanOperationError("実施場所を入力してください。")
    if not all(isinstance(value, str) for value in (plan_description, notes)):
        raise ActivityPlanOperationError("入力内容を確認してください。")
    try:
        activity = ActivityMaster.objects.select_for_update().get(pk=activity_master_id)
    except (ActivityMaster.DoesNotExist, TypeError, ValueError) as exc:
        raise ActivityPlanOperationError("活動マスタを確認してください。") from exc
    if (activity.is_active != ActivityMaster.Status.ACTIVE
            and activity.pk != preserve_inactive_activity_id):
        raise ActivityPlanOperationError("無効な活動は新しい予定へ選択できません。")
    staff = None
    if assigned_staff_id not in (None, ""):
        try:
            staff = SystemUser.objects.select_for_update().get(
                pk=assigned_staff_id,
                account_type=SystemUser.AccountType.STAFF,
                account_status=SystemUser.AccountStatus.ENABLED,
            )
        except (SystemUser.DoesNotExist, TypeError, ValueError) as exc:
            if str(assigned_staff_id) == str(preserve_staff_id):
                staff = SystemUser.objects.filter(pk=assigned_staff_id, account_type=SystemUser.AccountType.STAFF).first()
            if staff is None:
                raise ActivityPlanOperationError("担当職員を確認してください。") from exc
    return activity, staff


def _lock_staff_dates(pairs):
    for staff_id, target_date in sorted({(sid, day) for sid, day in pairs if sid and day}):
        _lock(f"activity-plan-staff-date:{staff_id}:{target_date.isoformat()}")


def _check_staff_overlap(*, target_date, start_time, end_time, assigned_staff_id, exclude_id=None):
    if assigned_staff_id is None or start_time is None:
        return
    qs = ActivityPlan.objects.filter(
        target_date=target_date, assigned_staff_id=assigned_staff_id,
        start_time__lt=end_time, end_time__gt=start_time,
    )
    if exclude_id is not None:
        qs = qs.exclude(pk=exclude_id)
    if qs.exists():
        raise ActivityPlanOperationError("同じ担当職員に、同じ時間帯の活動予定がすでにあります。担当者または予定時刻を変更してください。")


def _has_activity_records(record):
    """No.21 is intentionally absent in 16-2; connect its FK check in 16-3."""
    try:
        activity_record = apps.get_model("core", "ActivityRecord")
        activity_record._meta.get_field("activity_plan")
    except (LookupError, FieldDoesNotExist):
        return False
    return activity_record.objects.filter(activity_plan_id=record.pk).exists()


def create_activity_plan(request, *, token, activity_master_id, target_date, start_time=None,
                         end_time=None, plan_description="", place="施設内", assigned_staff_id=None, notes=""):
    payload = _decode(request, token, "create")
    start_time, end_time = _as_time(start_time), _as_time(end_time)
    try:
        with transaction.atomic():
            actor = _actor(request, "create")
            _lock("activity-plan-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise ActivityPlanOperationError("この登録操作はすでに処理されています。")
            activity, staff = _validate_values(
                activity_master_id=activity_master_id, target_date=target_date, start_time=start_time,
                end_time=end_time, place=place, plan_description=plan_description, notes=notes,
                assigned_staff_id=assigned_staff_id,
            )
            _lock_staff_dates([(staff.pk if staff else None, target_date)])
            _check_staff_overlap(target_date=target_date, start_time=start_time, end_time=end_time,
                                 assigned_staff_id=staff.pk if staff else None)
            record = ActivityPlan(
                activity_master=activity, target_date=target_date, start_time=start_time, end_time=end_time,
                plan_description=plan_description.strip(), place=place.strip(), assigned_staff=staff,
                notes=notes.strip(),
            )
            record.full_clean()
            record.save()
            _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CREATE,
                     before=None, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except IntegrityError as exc:
        raise ActivityPlanOperationError("活動予定を保存できません。入力内容を確認してください。") from exc
    except ValidationError as exc:
        raise ActivityPlanOperationError("活動予定の入力内容を確認してください。") from exc
    except DatabaseError as exc:
        raise ActivityPlanOperationError("活動予定と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def update_activity_plan(request, *, record_id, token, activity_master_id, target_date, start_time=None,
                         end_time=None, plan_description="", place="施設内", assigned_staff_id=None, notes=""):
    payload = _decode(request, token, "edit", record_id)
    start_time, end_time = _as_time(start_time), _as_time(end_time)
    try:
        with transaction.atomic():
            _lock(f"activity-plan-record:{record_id}")
            record = ActivityPlan.objects.select_for_update().select_related("activity_master").get(pk=record_id)
            if record.updated_at.isoformat() != payload.get("updated_at"):
                raise ActivityPlanOperationError("画面表示後に予定が変更されています。再読み込みしてください。")
            actor = _actor(request, "edit")
            if _has_activity_records(record):
                raise ActivityPlanOperationError("活動実績が登録されているため変更できません。")
            if _nonce_used(payload["nonce"]):
                raise ActivityPlanOperationError("この変更操作はすでに処理されています。")
            activity, staff = _validate_values(
                activity_master_id=activity_master_id, target_date=target_date, start_time=start_time,
                end_time=end_time, place=place, plan_description=plan_description, notes=notes,
                assigned_staff_id=assigned_staff_id,
                preserve_inactive_activity_id=record.activity_master_id,
                preserve_staff_id=record.assigned_staff_id,
            )
            _lock_staff_dates([
                (record.assigned_staff_id, record.target_date),
                (staff.pk if staff else None, target_date),
            ])
            _check_staff_overlap(target_date=target_date, start_time=start_time, end_time=end_time,
                                 assigned_staff_id=staff.pk if staff else None, exclude_id=record.pk)
            before = _snapshot(record)
            record.activity_master, record.target_date = activity, target_date
            record.start_time, record.end_time = start_time, end_time
            record.plan_description, record.place = plan_description.strip(), place.strip()
            record.assigned_staff = staff
            record.notes = notes.strip()
            record.full_clean()
            record.save()
            _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                     before=before, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except ActivityPlan.DoesNotExist as exc:
        raise ActivityPlanOperationError("対象の活動予定を確認できません。") from exc
    except IntegrityError as exc:
        raise ActivityPlanOperationError("活動予定を保存できません。入力内容を確認してください。") from exc
    except ValidationError as exc:
        raise ActivityPlanOperationError("活動予定の入力内容を確認してください。") from exc
    except DatabaseError as exc:
        raise ActivityPlanOperationError("活動予定と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def delete_activity_plan(request, *, record_id, token):
    payload = _decode(request, token, "delete", record_id)
    try:
        with transaction.atomic():
            _lock(f"activity-plan-record:{record_id}")
            record = ActivityPlan.objects.select_for_update().get(pk=record_id)
            if record.updated_at.isoformat() != payload.get("updated_at"):
                raise ActivityPlanOperationError("画面表示後に予定が変更されています。再読み込みしてください。")
            actor = _actor(request, "delete")
            if _has_activity_records(record):
                raise ActivityPlanOperationError("活動実績が登録されているため削除できません。")
            if _nonce_used(payload["nonce"]):
                raise ActivityPlanOperationError("この削除操作はすでに処理されています。")
            before = _snapshot(record)
            record_id_value = record.pk
            record.delete()
            _history(record_id=record_id_value, actor=actor, operation=OperationHistory.OperationType.DELETE,
                     before=before, after=None, nonce=payload["nonce"])
            return record_id_value
    except ActivityPlan.DoesNotExist as exc:
        raise ActivityPlanOperationError("対象の活動予定を確認できません。") from exc
    except DatabaseError as exc:
        raise ActivityPlanOperationError("活動予定と操作履歴の保存に失敗しました。変更は取り消されました。") from exc

