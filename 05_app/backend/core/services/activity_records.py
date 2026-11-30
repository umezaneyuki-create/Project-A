"""Transactional No.21 activity-record operations."""

from hashlib import sha256
from datetime import date
from uuid import uuid4

from django.apps import apps
from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core.models import ActivityMaster, ActivityPlan, ActivityRecord, FacilityCalendar, FacilityUser, OperationHistory, SystemUser
from core.services.facility_user_management import derive_facility_user_status
from core.services.notebooks import lock_notebook_publication_day, require_notebook_delete_allowed
from core.services.staff_permissions import has_staff_permission
from core.services.visit_schedule import derive_daily_visit


TOKEN_SALT = "project-a.activity-record-operation"
TOKEN_MAX_AGE_SECONDS = 1800
ENTITY = "No.21"


class ActivityRecordOperationError(Exception):
    """An activity-record operation could not safely be completed."""


def _require_postgres():
    if connection.vendor != "postgresql":
        raise ActivityRecordOperationError("活動記録の競合保護を利用できません。")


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
        raise ActivityRecordOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def issue_batch_token(*, actor_id, facility_user_ids, planned, activity_id, attendance, supplement,
                      target_date=None):
    payload = {
        "actor_id": int(actor_id), "operation": "create", "nonce": uuid4().hex,
        "facility_user_ids": sorted({int(value) for value in facility_user_ids}),
        "planned": bool(planned), "activity_id": int(activity_id),
        "attendance": attendance, "supplement": supplement.strip(),
    }
    if target_date is not None:
        payload["target_date"] = target_date.isoformat() if hasattr(target_date, "isoformat") else str(target_date)
    return signing.dumps(payload, salt=TOKEN_SALT)


def issue_record_token(*, actor_id, record, operation):
    if operation not in ("edit", "delete"):
        raise ValueError("Unsupported activity-record operation")
    return signing.dumps({
        "actor_id": int(actor_id), "operation": operation, "record_id": int(record.pk),
        "updated_at": record.updated_at.isoformat(), "nonce": uuid4().hex,
    }, salt=TOKEN_SALT)


def _actor(request, operation):
    if not has_staff_permission(request, "ACTIVITY_RECORD", operation):
        raise ActivityRecordOperationError("活動記録の操作権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except Exception as exc:
        raise ActivityRecordOperationError("操作職員を確認できません。") from exc


def _snapshot(record):
    if record is None:
        return None
    activity_master_id = record.activity_master_id
    if record.activity_plan_id:
        activity_master_id = record.activity_plan.activity_master_id
    return {
        "facility_user_id": record.facility_user_id,
        "activity_plan_id": record.activity_plan_id,
        "activity_master_id": activity_master_id,
        "recorder_id": record.recorder_id,
        "attendance": record.attendance,
        "supplement": record.supplement,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def _history(*, record_id, actor, operation, before, after, nonce, extra=None):
    details = {"before": before, "after": after, "request_nonce": nonce}
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity=ENTITY, target_record_id=str(record_id), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
        change_details=details,
    )


def _nonce_used(nonce):
    return OperationHistory.objects.filter(target_entity=ENTITY, change_details__request_nonce=nonce).exists()


def _validate_activity(*, planned, activity_id, target_date):
    if planned:
        try:
            _lock(f"activity-plan-record:{int(activity_id)}")
            plan = ActivityPlan.objects.select_for_update().select_related("activity_master").get(pk=activity_id)
        except (ActivityPlan.DoesNotExist, TypeError, ValueError) as exc:
            raise ActivityRecordOperationError("活動予定を確認してください。") from exc
        if plan.target_date != target_date:
            raise ActivityRecordOperationError("活動予定日を確認してください。")
        return plan, None
    if target_date != timezone.localdate():
        raise ActivityRecordOperationError("予定外活動の新規登録は本日のみです。")
    try:
        master = ActivityMaster.objects.select_for_update().get(pk=activity_id)
    except (ActivityMaster.DoesNotExist, TypeError, ValueError) as exc:
        raise ActivityRecordOperationError("活動マスタを確認してください。") from exc
    if master.is_active != ActivityMaster.Status.ACTIVE:
        raise ActivityRecordOperationError("新規登録には有効な活動マスタを選択してください。")
    return None, master


def create_activity_records(request, *, token):
    _require_postgres()
    payload = _decode(request, token, "create")
    try:
        with transaction.atomic():
            target_date_hint = (ActivityPlan.objects.filter(pk=payload["activity_id"]).values_list(
                "target_date", flat=True
            ).first() if payload["planned"] else timezone.localdate())
            if target_date_hint is None:
                raise ActivityRecordOperationError("対象の活動予定を確認できません。")
            lock_notebook_publication_day(target_date_hint)
            actor = _actor(request, "create")
            _lock("activity-record-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise ActivityRecordOperationError("この登録操作はすでに処理されています。")
            ids = payload["facility_user_ids"]
            if not ids:
                raise ActivityRecordOperationError("対象利用者を選択してください。")
            if payload["attendance"] not in ActivityRecord.Attendance.values:
                raise ActivityRecordOperationError("参加状態を選択してください。")
            today = timezone.localdate()
            plan, master = _validate_activity(
                planned=payload["planned"], activity_id=payload["activity_id"], target_date=today
                if not payload["planned"] else ActivityPlan.objects.get(pk=payload["activity_id"]).target_date,
            )
            target_date = plan.target_date if plan else today
            if "target_date" in payload:
                try:
                    signed_target_date = date.fromisoformat(payload["target_date"])
                except (TypeError, ValueError) as exc:
                    raise ActivityRecordOperationError("確認対象日を確認できません。再読み込みしてください。") from exc
                if signed_target_date != target_date:
                    raise ActivityRecordOperationError("活動予定日と確認対象日が一致しません。再読み込みしてください。")
            users = list(FacilityUser.objects.select_for_update().filter(pk__in=ids).order_by("pk"))
            if len(users) != len(set(ids)):
                raise ActivityRecordOperationError("対象利用者を確認できません。再読み込みしてください。")
            # The No.4/No.9 daily visit decision is re-derived while the facility-user
            # rows are locked, immediately before any No.21 row is written.
            for user in users:
                if derive_facility_user_status(user, target_date) != "利用中":
                    raise ActivityRecordOperationError("対象日に利用可能期間外となる利用者が含まれています。")
                if derive_daily_visit(user, target_date).status not in {"基本利用", "追加利用"}:
                    raise ActivityRecordOperationError("対象日に来所予定がない利用者は新規候補にできません。")
            if (target_date == timezone.localdate() and FacilityCalendar.objects.filter(
                    target_date=target_date, day_type=FacilityCalendar.DayType.CLOSED).exists()):
                raise ActivityRecordOperationError("施設が当日休業のため、活動記録を登録できません。")
            # Share the No.6 row lock with plan edits/deletes; the advisory lock serializes absent rows too.
            if plan:
                plan = ActivityPlan.objects.select_for_update().select_related("activity_master").get(pk=plan.pk)
            for user in users:
                if plan:
                    if ActivityRecord.objects.filter(facility_user=user, activity_plan=plan).exists():
                        raise ActivityRecordOperationError(f"{user.full_name}さんの同じ活動記録がすでにあります。")
                else:
                    _lock(f"activity-record-ad-hoc:{user.pk}:{master.pk}:{target_date.isoformat()}")
            records = []
            for user in users:
                record = ActivityRecord.objects.create(
                    facility_user=user, activity_plan=plan,
                    activity_master=master if not plan else None, recorder=actor,
                    attendance=payload["attendance"], supplement=payload["supplement"],
                )
                _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CREATE,
                         before=None, after=_snapshot(record), nonce=payload["nonce"],
                         extra={"batch_count": len(users)})
                records.append(record)
            return records
    except (ActivityPlan.DoesNotExist, ActivityRecord.DoesNotExist) as exc:
        raise ActivityRecordOperationError("対象の活動予定または記録を確認できません。") from exc
    except IntegrityError as exc:
        raise ActivityRecordOperationError("重複または整合性違反のため活動記録を保存できません。") from exc
    except DatabaseError as exc:
        raise ActivityRecordOperationError("活動記録と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def update_activity_record(request, *, record_id, token, attendance, supplement):
    _require_postgres()
    payload = _decode(request, token, "edit", record_id)
    try:
        with transaction.atomic():
            record_hint = ActivityRecord.objects.select_related("activity_plan").filter(pk=record_id).first()
            if record_hint is None:
                raise ActivityRecordOperationError("対象の活動記録を確認できません。")
            target_date = record_hint.activity_plan.target_date if record_hint.activity_plan_id else timezone.localdate(record_hint.created_at)
            lock_notebook_publication_day(target_date)
            _lock(f"activity-record:{record_id}")
            record = ActivityRecord.objects.select_for_update(of=("self",)).select_related(
                "activity_plan__activity_master", "activity_master", "facility_user", "recorder"
            ).get(pk=record_id)
            if record.updated_at.isoformat() != payload.get("updated_at"):
                raise ActivityRecordOperationError("画面表示後に記録が変更されています。再読み込みしてください。")
            actor = _actor(request, "edit")
            if _nonce_used(payload["nonce"]):
                raise ActivityRecordOperationError("この変更操作はすでに処理されています。")
            if attendance not in ActivityRecord.Attendance.values or not isinstance(supplement, str):
                raise ActivityRecordOperationError("参加状態・活動内容補足を確認してください。")
            before = _snapshot(record)
            record.attendance, record.supplement = attendance, supplement.strip()
            record.full_clean()
            record.save(update_fields=("attendance", "supplement", "updated_at"))
            _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                     before=before, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except ActivityRecord.DoesNotExist as exc:
        raise ActivityRecordOperationError("対象の活動記録を確認できません。") from exc
    except DatabaseError as exc:
        raise ActivityRecordOperationError("活動記録と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def _future_observation_references(record):
    """Fail safely if a later No.22 implementation has introduced its approved FK."""
    for model in apps.get_models():
        if str(model._meta.verbose_name) != "活動観察記録":
            continue
        field = next((f for f in model._meta.fields if f.is_relation and f.remote_field.model is ActivityRecord), None)
        if field is None:
            raise ActivityRecordOperationError("No.22との参照関係を確認できないため、削除を保留しました。")
        if model._base_manager.filter(**{field.attname: record.pk}).exists():
            return True
    return False


def _notebook_delete_state(record):
    record_day = record.activity_plan.target_date if record.activity_plan_id else timezone.localdate(record.created_at)
    state = require_notebook_delete_allowed(
        facility_user_id=record.facility_user_id,
        target_date=record_day,
        error_type=ActivityRecordOperationError,
    )
    return "下書き影響あり・警告" if state == "下書き" else "影響なし／No.26未作成"


def preview_activity_record_delete(record):
    """Read-only deletion impact summary for the confirmation screen."""
    if _future_observation_references(record):
        raise ActivityRecordOperationError("活動観察記録が参照しているため削除できません。")
    state = _notebook_delete_state(record)
    return "No.26連絡帳が下書き状態です。内容への影響を確認してから削除してください。" if "下書き影響あり" in state else None


def delete_activity_record(request, *, record_id, token, reason):
    _require_postgres()
    payload = _decode(request, token, "delete", record_id)
    if not isinstance(reason, str) or not reason.strip():
        raise ActivityRecordOperationError("誤登録理由を入力してください。")
    try:
        with transaction.atomic():
            record_hint = ActivityRecord.objects.select_related("activity_plan").filter(pk=record_id).first()
            if record_hint is None:
                raise ActivityRecordOperationError("対象の活動記録を確認できません。")
            target_date = record_hint.activity_plan.target_date if record_hint.activity_plan_id else timezone.localdate(record_hint.created_at)
            lock_notebook_publication_day(target_date)
            _lock(f"activity-record:{record_id}")
            record = ActivityRecord.objects.select_for_update(of=("self",)).select_related(
                "activity_plan__activity_master", "activity_master", "facility_user", "recorder"
            ).get(pk=record_id)
            if record.updated_at.isoformat() != payload.get("updated_at"):
                raise ActivityRecordOperationError("画面表示後に記録が変更されています。再読み込みしてください。")
            actor = _actor(request, "delete")
            if _nonce_used(payload["nonce"]):
                raise ActivityRecordOperationError("この削除操作はすでに処理されています。")
            if _future_observation_references(record):
                raise ActivityRecordOperationError("活動観察記録が参照しているため削除できません。")
            notebook_state = _notebook_delete_state(record)
            before = _snapshot(record)
            record_id_value = record.pk
            record.delete()
            _history(record_id=record_id_value, actor=actor, operation=OperationHistory.OperationType.DELETE,
                     before=before, after=None, nonce=payload["nonce"], extra={
                         "reason": reason.strip(), "notebook_state": notebook_state,
                     })
            return record_id_value
    except ActivityRecord.DoesNotExist as exc:
        raise ActivityRecordOperationError("対象の活動記録を確認できません。") from exc
    except DatabaseError as exc:
        raise ActivityRecordOperationError("活動記録と操作履歴の保存に失敗しました。変更は取り消されました。") from exc
