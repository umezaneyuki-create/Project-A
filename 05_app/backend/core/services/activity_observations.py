"""Transactional No.22 activity-observation operations."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from core.models import (
    ActivityObservationRecord, ActivityRecord, OperationHistory, SystemSetting, SystemUser,
)
from core.services.staff_permissions import has_staff_permission
from core.services.notebooks import lock_notebook_publication_day, require_notebook_delete_allowed


ENTITY = "No.22"
TOKEN_SALT = "project-a.activity-observation-operation"
TOKEN_MAX_AGE_SECONDS = 1800
PUBLISH_SETTING_CODE = "ACTIVITY_OBSERVATION_PUBLISH_STATUS"


class ActivityObservationOperationError(Exception):
    """A No.22 operation could not safely be completed."""


def _require_postgres():
    if connection.vendor != "postgresql":
        raise ActivityObservationOperationError("活動観察記録に必要なDB競合保護を利用できません。")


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
        raise ActivityObservationOperationError("画面が古いか、操作内容を確認できません。再読み込みしてください。") from exc


def _require(request, operation):
    if not has_staff_permission(request, "ACTIVITY_OBSERVATION", operation):
        raise ActivityObservationOperationError("活動観察記録の操作権限がありません。")


def _require_publication(request):
    if not (has_staff_permission(request, "ACTIVITY_OBSERVATION", "view")
            and has_staff_permission(request, "ACTIVITY_OBSERVATION", "publish")):
        raise ActivityObservationOperationError("閲覧権限と公開権限が必要です。")


def _actor(request, operation):
    _require(request, operation)
    try:
        return SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except SystemUser.DoesNotExist as exc:
        raise ActivityObservationOperationError("操作職員を確認できません。") from exc


def _initial_publish_status():
    try:
        setting = SystemSetting.objects.get(setting_code=PUBLISH_SETTING_CODE, is_active=True)
    except SystemSetting.DoesNotExist as exc:
        raise ActivityObservationOperationError("活動観察記録の公開初期値が未設定です。") from exc
    except Exception as exc:
        raise ActivityObservationOperationError("活動観察記録の公開初期値を確認できません。") from exc
    if (setting.setting_category != "公開初期値"
            or setting.setting_value not in ActivityObservationRecord.PublishStatus.values):
        raise ActivityObservationOperationError("活動観察記録の公開初期値が不正です。")
    return setting.setting_value


def _snapshot(record):
    return {
        "activity_record_id": record.activity_record_id,
        "recorder_id": record.recorder_id,
        "record_category": record.record_category,
        "content": record.content,
        "publish_status": record.publish_status,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


def _snapshot_hash(record):
    encoded = json.dumps(_snapshot(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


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


def _history_cutoff(record_id):
    return (OperationHistory.objects.filter(target_entity=ENTITY, target_record_id=str(record_id))
            .order_by("-pk").values_list("pk", flat=True).first() or 0)


def issue_create_token(*, actor_id, activity_record_id, record_category, content,
                       limited_selection=None):
    return signing.dumps({
        "actor_id": int(actor_id), "operation": "create", "nonce": uuid4().hex,
        "activity_record_id": int(activity_record_id), "record_category": record_category,
        "content": content.strip(),
        "limited_selection": ({"facility_user_id": int(limited_selection[0]),
                               "target_date": limited_selection[1].isoformat()}
                              if limited_selection else None),
    }, salt=TOKEN_SALT)


def issue_record_token(*, actor_id, record, operation):
    if operation not in ("edit", "delete", "publish"):
        raise ValueError("Unsupported activity-observation operation")
    return signing.dumps({
        "actor_id": int(actor_id), "operation": operation, "record_id": int(record.pk),
        "nonce": uuid4().hex, "snapshot": _snapshot_hash(record),
        "history_cutoff": _history_cutoff(record.pk),
    }, salt=TOKEN_SALT)


def _parent_target_date(record):
    if record.activity_plan_id:
        return record.activity_plan.target_date
    return timezone.localdate(record.created_at)


def _local_day_bounds(target_date):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(target_date, time.min), tz)
    end = timezone.make_aware(datetime.combine(target_date + timedelta(days=1), time.min), tz)
    return start, end


def limited_parent_candidates(*, facility_user_id, target_date):
    """Return only the six approved No.21 fields for limited parent selection."""
    start, end = _local_day_bounds(target_date)
    parents = (ActivityRecord.objects.filter(facility_user_id=facility_user_id)
               .filter(Q(activity_plan__target_date=target_date)
                       | Q(activity_plan__isnull=True, created_at__gte=start, created_at__lt=end))
               .select_related("activity_plan__activity_master", "activity_master", "facility_user")
               .order_by("created_at", "pk"))
    return [
        {
            "id": parent.pk,
            "facility_user_name": parent.facility_user.full_name,
            "target_date": _parent_target_date(parent),
            "activity_name": (parent.activity_plan.activity_master.activity_name
                              if parent.activity_plan_id else parent.activity_master.activity_name),
            "activity_type": "予定" if parent.activity_plan_id else "予定外",
            "registered_at": parent.created_at,
        }
        for parent in parents
    ]


def create_observation(request, *, token):
    _require_postgres()
    payload = _decode(request, token, "create")
    if payload.get("record_category") not in ActivityObservationRecord.RecordCategory.values:
        raise ActivityObservationOperationError("記録区分を確認してください。")
    if not isinstance(payload.get("content"), str) or not payload["content"].strip():
        raise ActivityObservationOperationError("記録内容を入力してください。")
    try:
        with transaction.atomic():
            parent_hint = ActivityRecord.objects.select_related("activity_plan").filter(
                pk=payload["activity_record_id"]
            ).first()
            if parent_hint is None:
                raise ActivityObservationOperationError("対象の活動記録を確認できません。")
            target_date = parent_hint.activity_plan.target_date if parent_hint.activity_plan_id else timezone.localdate(parent_hint.created_at)
            lock_notebook_publication_day(target_date)
            actor = _actor(request, "create")
            _lock("activity-observation-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise ActivityObservationOperationError("この登録操作はすでに処理されています。")
            parent_id = int(payload["activity_record_id"])
            _lock(f"activity-record:{parent_id}")
            parent = ActivityRecord.objects.select_for_update(of=("self",)).select_related(
                "activity_plan__activity_master", "activity_master", "facility_user",
            ).get(pk=parent_id)
            if not has_staff_permission(request, "ACTIVITY_RECORD", "view"):
                selection = payload.get("limited_selection")
                try:
                    selection_user_id = int(selection["facility_user_id"])
                    selection_date = date.fromisoformat(selection["target_date"])
                except (TypeError, KeyError, ValueError) as exc:
                    raise ActivityObservationOperationError("限定親選択の条件を確認できません。") from exc
                candidates = limited_parent_candidates(
                    facility_user_id=selection_user_id, target_date=selection_date,
                )
                if parent_id not in {row["id"] for row in candidates}:
                    raise ActivityObservationOperationError("選択対象の活動記録を確認できません。")
            status = _initial_publish_status()
            record = ActivityObservationRecord(
                activity_record=parent, recorder=actor,
                record_category=payload["record_category"], content=payload["content"].strip(),
                publish_status=status,
            )
            record.full_clean()
            record.save()
            _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CREATE,
                     before=None, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except (ActivityRecord.DoesNotExist, ActivityObservationRecord.DoesNotExist, ValueError) as exc:
        raise ActivityObservationOperationError("対象の活動記録を確認できません。") from exc
    except IntegrityError as exc:
        raise ActivityObservationOperationError("活動観察記録の整合性を確認できません。") from exc
    except DatabaseError as exc:
        raise ActivityObservationOperationError("活動観察記録と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def _load_for_operation(request, *, record_id, token, operation):
    payload = _decode(request, token, operation, record_id)
    parent_hint = ActivityObservationRecord.objects.filter(pk=record_id).values_list("activity_record_id", flat=True).first()
    if parent_hint is None:
        raise ActivityObservationOperationError("対象の活動観察記録を確認できません。")
    parent = ActivityRecord.objects.select_related("activity_plan").filter(pk=parent_hint).first()
    if parent is None:
        raise ActivityObservationOperationError("対象の活動記録を確認できません。")
    target_date = parent.activity_plan.target_date if parent.activity_plan_id else timezone.localdate(parent.created_at)
    lock_notebook_publication_day(target_date)
    _lock(f"activity-observation:{record_id}")
    try:
        record = ActivityObservationRecord.objects.select_for_update().get(pk=record_id)
    except ActivityObservationRecord.DoesNotExist as exc:
        raise ActivityObservationOperationError("対象の活動観察記録を確認できません。") from exc
    if payload.get("snapshot") != _snapshot_hash(record) or payload.get("history_cutoff") != _history_cutoff(record_id):
        raise ActivityObservationOperationError("画面表示後に記録が変更されています。再読み込みしてください。")
    if _nonce_used(payload["nonce"]):
        raise ActivityObservationOperationError("この操作はすでに処理されています。")
    actor = _actor(request, operation)
    return record, actor, payload


def update_observation(request, *, record_id, token, record_category, content, reason):
    _require_postgres()
    if not isinstance(reason, str) or not reason.strip():
        raise ActivityObservationOperationError("訂正理由を入力してください。")
    if record_category not in ActivityObservationRecord.RecordCategory.values:
        raise ActivityObservationOperationError("記録区分を確認してください。")
    if not isinstance(content, str) or not content.strip():
        raise ActivityObservationOperationError("記録内容を入力してください。")
    try:
        with transaction.atomic():
            record, actor, payload = _load_for_operation(
                request, record_id=record_id, token=token, operation="edit",
            )
            if record.publish_status == ActivityObservationRecord.PublishStatus.PUBLISHED:
                raise ActivityObservationOperationError("公開中の記録は、先に非公開へ変更してください。")
            before = _snapshot(record)
            record.record_category = record_category
            record.content = content.strip()
            record.full_clean()
            record.save(update_fields=("record_category", "content"))
            _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                     before=before, after=_snapshot(record), nonce=payload["nonce"],
                     extra={"reason": reason.strip()})
            return record
    except ActivityObservationOperationError:
        raise
    except DatabaseError as exc:
        raise ActivityObservationOperationError("訂正と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def delete_observation(request, *, record_id, token, reason):
    _require_postgres()
    if not isinstance(reason, str) or not reason.strip():
        raise ActivityObservationOperationError("誤登録理由を入力してください。")
    try:
        with transaction.atomic():
            record, actor, payload = _load_for_operation(
                request, record_id=record_id, token=token, operation="delete",
            )
            activity = record.activity_record
            target_date = (activity.activity_plan.target_date if activity.activity_plan_id
                           else timezone.localdate(activity.created_at))
            notebook_state = require_notebook_delete_allowed(
                facility_user_id=activity.facility_user_id,
                target_date=target_date,
                error_type=ActivityObservationOperationError,
            )
            if record.publish_status == ActivityObservationRecord.PublishStatus.PUBLISHED:
                raise ActivityObservationOperationError("公開中の記録は、先に非公開へ変更してください。")
            before = _snapshot(record)
            record_id_value = record.pk
            record.delete()
            _history(record_id=record_id_value, actor=actor, operation=OperationHistory.OperationType.DELETE,
                     before=before, after=None, nonce=payload["nonce"],
                     extra={"reason": reason.strip(), "notebook_state": notebook_state})
            return record_id_value
    except ActivityObservationOperationError:
        raise
    except DatabaseError as exc:
        raise ActivityObservationOperationError("削除と操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def change_observation_publication(request, *, record_id, token, publish_status):
    _require_postgres()
    _require_publication(request)
    if publish_status not in ActivityObservationRecord.PublishStatus.values:
        raise ActivityObservationOperationError("公開状態を確認してください。")
    try:
        with transaction.atomic():
            record, actor, payload = _load_for_operation(
                request, record_id=record_id, token=token, operation="publish",
            )
            before = _snapshot(record)
            if record.publish_status == publish_status:
                raise ActivityObservationOperationError("公開状態に変更がありません。")
            record.publish_status = publish_status
            record.full_clean()
            record.save(update_fields=("publish_status",))
            _history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                     before=before, after=_snapshot(record), nonce=payload["nonce"],
                     extra={"operation": "公開状態変更"})
            return record
    except ActivityObservationOperationError:
        raise
    except DatabaseError as exc:
        raise ActivityObservationOperationError("公開状態と操作履歴の保存に失敗しました。変更は取り消されました。") from exc
