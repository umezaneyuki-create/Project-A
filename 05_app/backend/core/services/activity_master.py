"""Transactional No.5 activity-master operations."""

from hashlib import sha256
from uuid import uuid4

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core.models import ActivityMaster, OperationHistory, SystemUser
from core.services.staff_permissions import has_staff_permission


TOKEN_SALT = "project-a.activity-master-operation"
TOKEN_MAX_AGE_SECONDS = 1800
ENTITY = "No.5"


class ActivityMasterOperationError(Exception):
    """An activity-master operation could not safely be completed."""


def _require_postgres():
    if connection.vendor != "postgresql":
        raise ActivityMasterOperationError("活動マスタの競合保護に必要なDB機能を利用できません。")


def _lock(key):
    lock_id = int.from_bytes(sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])


def _actor(request, operations):
    for operation in operations:
        if not has_staff_permission(request, "ACTIVITY_MASTER", operation):
            raise ActivityMasterOperationError("活動マスタの操作権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise ActivityMasterOperationError("操作職員を確認できません。") from exc


def issue_create_token(*, actor_id):
    return signing.dumps({"actor_id": int(actor_id), "operation": "create", "nonce": uuid4().hex}, salt=TOKEN_SALT)


def issue_record_token(*, actor_id, record, operation):
    if operation not in ("edit", "status"):
        raise ValueError("Unsupported activity-master operation")
    return signing.dumps({
        "actor_id": int(actor_id), "operation": operation, "record_id": int(record.pk),
        "updated_at": record.updated_at.isoformat(), "nonce": uuid4().hex,
    }, salt=TOKEN_SALT)


def issue_order_token(*, actor_id, records):
    return signing.dumps({
        "actor_id": int(actor_id), "operation": "order",
        "records": [[int(row.pk), row.updated_at.isoformat(), row.sort_order] for row in records],
        "nonce": uuid4().hex,
    }, salt=TOKEN_SALT)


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
        raise ActivityMasterOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def _snapshot(record):
    return {
        "activity_name": record.activity_name,
        "activity_category": record.activity_category,
        "activity_description": record.activity_description,
        "is_active": record.is_active,
        "sort_order": record.sort_order,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def _write_history(*, record, actor, operation, before, nonce):
    OperationHistory.objects.create(
        target_entity=ENTITY, target_record_id=str(record.pk), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
        change_details={"before": before, "after": _snapshot(record) if record else None, "request_nonce": nonce},
    )


def _nonce_used(nonce):
    return OperationHistory.objects.filter(target_entity=ENTITY, change_details__request_nonce=nonce).exists()


def _promote(record, *, actor, nonce):
    """Put a newly active row before ranked rows and audit every changed row."""
    for other in ActivityMaster.objects.select_for_update().filter(
        is_active=ActivityMaster.Status.ACTIVE, sort_order__isnull=False
    ).exclude(pk=record.pk).order_by("sort_order", "pk"):
        before = _snapshot(other)
        other.sort_order += 1
        other.save(update_fields=("sort_order", "updated_at"))
        _write_history(record=other, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                       before=before, nonce=nonce)
    record.sort_order = 0
    record.save(update_fields=("sort_order", "updated_at"))


def active_activities():
    return ActivityMaster.objects.filter(is_active=ActivityMaster.Status.ACTIVE).order_by(
        "sort_order", "pk"
    )


def create_activity(request, *, token, activity_name, activity_category, activity_description="", is_active="有効"):
    payload = _decode(request, token, "create")
    if (not isinstance(activity_name, str) or not activity_name.strip()
            or activity_category not in ActivityMaster.Category.values
            or not isinstance(activity_description, str)
            or is_active not in ActivityMaster.Status.values):
        raise ActivityMasterOperationError("活動名・活動区分・有効状態を確認してください。")
    operations = ["create"] + (["manage"] if is_active == ActivityMaster.Status.INACTIVE else [])
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _actor(request, operations)
            _lock("activity-master-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise ActivityMasterOperationError("この登録操作はすでに処理されています。")
            _lock("activity-master-order")
            record = ActivityMaster(
                activity_name=activity_name.strip(), activity_category=activity_category,
                activity_description=activity_description.strip(), is_active=is_active, sort_order=None,
            )
            record.full_clean()
            record.save()
            if is_active == ActivityMaster.Status.ACTIVE:
                _promote(record, actor=actor, nonce=payload["nonce"])
            _write_history(record=record, actor=actor, operation=OperationHistory.OperationType.CREATE,
                           before=None, nonce=payload["nonce"])
            return record
    except IntegrityError as exc:
        raise ActivityMasterOperationError("活動名が重複しているか、入力内容を保存できません。") from exc
    except ValidationError as exc:
        raise ActivityMasterOperationError("活動名が重複しているか、入力内容を確認してください。") from exc
    except DatabaseError as exc:
        raise ActivityMasterOperationError("活動マスタと操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def edit_activity(request, *, record_id, token, activity_name, activity_category, activity_description,
                  is_active=None, token_operation="edit"):
    payload = _decode(request, token, token_operation, int(record_id))
    if not (has_staff_permission(request, "ACTIVITY_MASTER", "edit")
            or has_staff_permission(request, "ACTIVITY_MASTER", "manage")):
        raise ActivityMasterOperationError("活動マスタの変更権限がありません。")
    if (not isinstance(activity_name, str) or not activity_name.strip()
            or activity_category not in ActivityMaster.Category.values
            or not isinstance(activity_description, str)
            or (is_active is not None and is_active not in ActivityMaster.Status.values)):
        raise ActivityMasterOperationError("活動名・活動区分・説明・有効状態を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            record = ActivityMaster.objects.select_for_update().get(pk=record_id)
            if record.updated_at.isoformat() != payload.get("updated_at"):
                raise ActivityMasterOperationError("画面表示後に活動が変更されています。再読み込みしてください。")
            content_changed = (record.activity_name != activity_name.strip()
                               or record.activity_category != activity_category
                               or record.activity_description != activity_description.strip())
            status_changed = is_active is not None and record.is_active != is_active
            if not content_changed and not status_changed:
                raise ActivityMasterOperationError("変更する項目を指定してください。")
            operations = (["edit"] if content_changed else []) + (["manage"] if status_changed else [])
            actor = _actor(request, operations)
            _lock("activity-master-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise ActivityMasterOperationError("この編集操作はすでに処理されています。")
            before = _snapshot(record)
            record.activity_name = activity_name.strip()
            record.activity_category = activity_category
            record.activity_description = activity_description.strip()
            if status_changed:
                _lock("activity-master-order")
                record.is_active = is_active
                if is_active == ActivityMaster.Status.ACTIVE:
                    record.is_active = is_active
                    _promote(record, actor=actor, nonce=payload["nonce"])
                else:
                    record.is_active = is_active
            record.full_clean()
            record.save()
            _write_history(record=record, actor=actor,
                           operation=(OperationHistory.OperationType.STATUS_CHANGE if status_changed and not content_changed
                                      else OperationHistory.OperationType.UPDATE),
                           before=before, nonce=payload["nonce"])
            return record
    except ActivityMaster.DoesNotExist as exc:
        raise ActivityMasterOperationError("対象活動を確認できません。") from exc
    except IntegrityError as exc:
        raise ActivityMasterOperationError("活動名が重複しているか、入力内容を保存できません。") from exc
    except ValidationError as exc:
        raise ActivityMasterOperationError("活動名が重複しているか、入力内容を確認してください。") from exc
    except DatabaseError as exc:
        raise ActivityMasterOperationError("活動マスタと操作履歴の保存に失敗しました。変更は取り消されました。") from exc


def change_activity_status(request, *, record_id, token, is_active):
    if not has_staff_permission(request, "ACTIVITY_MASTER", "manage"):
        raise ActivityMasterOperationError("活動の有効状態を変更する管理権限がありません。")
    record = ActivityMaster.objects.filter(pk=record_id).first()
    if record is None:
        raise ActivityMasterOperationError("対象活動を確認できません。")
    return edit_activity(
        request, record_id=record_id, token=token, activity_name=record.activity_name,
        activity_category=record.activity_category, activity_description=record.activity_description,
        is_active=is_active, token_operation="status",
    )


def save_activity_order(request, *, token, ordered_ids):
    payload = _decode(request, token, "order")
    if not isinstance(ordered_ids, list) or not all(str(value).isdigit() for value in ordered_ids):
        raise ActivityMasterOperationError("表示順の内容を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _actor(request, ["manage"])
            _lock("activity-master-order")
            records = list(ActivityMaster.objects.select_for_update().filter(
                is_active=ActivityMaster.Status.ACTIVE
            ).order_by("sort_order", "pk"))
            expected = payload.get("records")
            if not isinstance(expected, list) or [[int(row.pk), row.updated_at.isoformat(), row.sort_order] for row in records] != expected:
                raise ActivityMasterOperationError("表示順の画面表示後に活動が変更されています。再読み込みしてください。")
            ids = [int(value) for value in ordered_ids]
            if len(ids) != len(records) or set(ids) != {row.pk for row in records}:
                raise ActivityMasterOperationError("有効活動の並び順を確認してください。")
            if _nonce_used(payload["nonce"]):
                raise ActivityMasterOperationError("この表示順変更はすでに処理されています。")
            by_id = {row.pk: row for row in records}
            for index, record_id in enumerate(ids):
                record = by_id[record_id]
                new_order = index
                if record.sort_order == new_order:
                    continue
                before = _snapshot(record)
                record.sort_order = new_order
                record.save(update_fields=("sort_order", "updated_at"))
                _write_history(record=record, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                               before=before, nonce=payload["nonce"])
            return True
    except DatabaseError as exc:
        raise ActivityMasterOperationError("活動の表示順と操作履歴の保存に失敗しました。変更は取り消されました。") from exc
