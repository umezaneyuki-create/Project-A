"""Transactional No.19 meal-record operations."""

from datetime import date
from hashlib import sha256
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core.models import FacilityCalendar, FacilityUser, MealMenu, MealRecord, OperationHistory, SystemSetting, SystemUser
from core.services.facility_user_management import derive_facility_user_status
from core.services.notebooks import lock_notebook_publication_day, require_notebook_delete_allowed
from core.services.staff_permissions import has_staff_permission


MEAL_RECORD_NOTE_PUBLISH_CODE = "MEAL_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"
MEAL_RECORD_TOKEN_SALT = "project-a.meal-record-operation"
MEAL_RECORD_TOKEN_MAX_AGE_SECONDS = 1800
MEAL_RECORD_ENTITY = "No.19"


class MealRecordOperationError(Exception):
    """A meal-record operation could not safely be completed."""


def issue_meal_record_token(*, actor_id, facility_user_id, meal_menu_id, operation="create", record=None):
    payload = {
        "actor_id": int(actor_id), "facility_user_id": int(facility_user_id),
        "meal_menu_id": int(meal_menu_id), "operation": operation, "nonce": uuid4().hex,
    }
    if record is not None:
        payload.update({"record_id": int(record.pk), "updated_at": record.updated_at.isoformat()})
    return signing.dumps(payload, salt=MEAL_RECORD_TOKEN_SALT)


def _decode(request, token, operation, record_id=None):
    try:
        payload = signing.loads(token, salt=MEAL_RECORD_TOKEN_SALT, max_age=MEAL_RECORD_TOKEN_MAX_AGE_SECONDS)
        if payload.get("actor_id") != int(request.user.pk) or payload.get("operation") != operation:
            raise signing.BadSignature("token mismatch")
        if record_id is not None and payload.get("record_id") != int(record_id):
            raise signing.BadSignature("record mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise MealRecordOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def _require_postgres():
    if connection.vendor != "postgresql":
        raise MealRecordOperationError("食事記録の競合保護に必要なDB機能を利用できません。")


def _lock(key):
    digest = sha256(key.encode("utf-8")).digest()[:8]
    lock_id = int.from_bytes(digest, "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])


def _require_actor(request, operation):
    if not has_staff_permission(request, "MEAL_RECORD", operation):
        raise MealRecordOperationError("食事記録の操作権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise MealRecordOperationError("操作職員を確認できません。") from exc


def _initial_note_publish_status():
    try:
        setting = SystemSetting.objects.get(setting_code=MEAL_RECORD_NOTE_PUBLISH_CODE, is_active=True)
    except SystemSetting.DoesNotExist as exc:
        raise MealRecordOperationError("食事記録の公開初期値が未設定です。設定を確認してください。") from exc
    except Exception as exc:
        raise MealRecordOperationError("食事記録の公開初期値を確認できません。") from exc
    if setting.setting_value not in MealRecord.PublishStatus.values:
        raise MealRecordOperationError("食事記録の公開初期値が不正です。設定を確認してください。")
    return setting.setting_value


def _snapshot(record):
    return {
        "facility_user_id": record.facility_user_id,
        "meal_menu_id": record.meal_menu_id,
        "recorder_id": record.recorder_id,
        "main_portion": record.main_portion,
        "side_portion": record.side_portion,
        "special_note": record.special_note,
        "note_publish_status": record.note_publish_status,
        "confirmation_status": record.confirmation_status,
        "confirmer_id": record.confirmer_id,
        "confirmed_at": record.confirmed_at.isoformat() if record.confirmed_at else None,
        "confirmation_comment": record.confirmation_comment,
        "comment_publish_status": record.comment_publish_status,
        "recorded_at": record.recorded_at.isoformat() if record.recorded_at else None,
    }


def _write_history(*, record_id, actor, operation, before, after, nonce, extra=None):
    details = {"before": before, "after": after, "request_nonce": nonce}
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity=MEAL_RECORD_ENTITY,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details=details,
    )


def _nonce_seen(nonce):
    return OperationHistory.objects.filter(
        target_entity=MEAL_RECORD_ENTITY, change_details__request_nonce=nonce,
    ).exists()


def _record_from_payload(payload, *, lock=False):
    if lock:
        target_date = MealMenu.objects.filter(pk=payload["meal_menu_id"]).values_list("target_date", flat=True).first()
        if target_date is None:
            raise MealRecordOperationError("対象メニューを確認できません。")
        lock_notebook_publication_day(target_date)
    qs = MealRecord.objects.select_related("facility_user", "meal_menu")
    if lock:
        qs = qs.select_for_update()
    try:
        record = qs.get(pk=payload["record_id"])
        if (record.facility_user_id != payload["facility_user_id"]
                or record.meal_menu_id != payload["meal_menu_id"]):
            raise MealRecordOperationError("対象記録を確認できません。")
        if record.updated_at.isoformat() != payload.get("updated_at"):
            raise MealRecordOperationError("画面表示後に記録が変更されています。再読み込みしてください。")
        return record
    except MealRecord.DoesNotExist as exc:
        raise MealRecordOperationError("対象記録を確認できません。") from exc


def create_meal_record(request, *, token, main_portion, side_portion, special_note=""):
    payload = _decode(request, token, "create")
    if main_portion not in MealRecord.Portion.values or side_portion not in MealRecord.Portion.values:
        raise MealRecordOperationError("主食・副食の摂取量を両方選択してください。")
    if not isinstance(special_note, str):
        raise MealRecordOperationError("特記事項を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            menu_date = MealMenu.objects.filter(pk=payload["meal_menu_id"]).values_list("target_date", flat=True).first()
            if menu_date is None:
                raise MealRecordOperationError("対象メニューを確認できません。")
            lock_notebook_publication_day(menu_date)
            actor = _require_actor(request, "create")
            _lock("meal-record-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise MealRecordOperationError("この記録操作はすでに処理されています。")
            _lock(f"meal-record-key:{payload['facility_user_id']}:{payload['meal_menu_id']}")
            facility_user = FacilityUser.objects.select_for_update().get(pk=payload["facility_user_id"])
            meal_menu = MealMenu.objects.select_for_update().get(pk=payload["meal_menu_id"])
            if derive_facility_user_status(facility_user, meal_menu.target_date) != "利用中":
                raise MealRecordOperationError("対象日はNo.4の利用可能期間外です。")
            if (meal_menu.target_date == timezone.localdate() and FacilityCalendar.objects.filter(
                    target_date=meal_menu.target_date, day_type=FacilityCalendar.DayType.CLOSED).exists()):
                raise MealRecordOperationError("施設が当日休業のため、食事記録を登録できません。")
            if meal_menu.meal_type == MealMenu.MealType.SNACK:
                side_portion = MealRecord.Portion.NOT_SERVED
            if MealRecord.objects.filter(facility_user=facility_user, meal_menu=meal_menu).exists():
                raise MealRecordOperationError("記録を保存できません。対象・権限・最新状態を確認してください。")
            publish_status = _initial_note_publish_status()
            record = MealRecord.objects.create(
                facility_user=facility_user, meal_menu=meal_menu, recorder=actor,
                main_portion=main_portion, side_portion=side_portion,
                special_note=special_note.strip(), note_publish_status=publish_status,
                confirmation_status=MealRecord.ConfirmationStatus.UNCONFIRMED,
                confirmer=None, confirmed_at=None, confirmation_comment="",
                comment_publish_status=MealRecord.PublishStatus.PRIVATE,
            )
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CREATE,
                           before=None, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except (MealRecordOperationError,):
        raise
    except (FacilityUser.DoesNotExist, MealMenu.DoesNotExist) as exc:
        raise MealRecordOperationError("対象を確認できません。") from exc
    except IntegrityError as exc:
        raise MealRecordOperationError("記録を保存できません。対象・権限・最新状態を確認してください。") from exc
    except DatabaseError as exc:
        raise MealRecordOperationError("記録と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def update_meal_record(request, *, record_id, token, main_portion, side_portion, special_note, confirmation_comment):
    payload = _decode(request, token, "edit", record_id)
    if main_portion not in MealRecord.Portion.values or side_portion not in MealRecord.Portion.values:
        raise MealRecordOperationError("摂取量を確認してください。")
    if not isinstance(special_note, str) or not isinstance(confirmation_comment, str):
        raise MealRecordOperationError("入力内容を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _require_actor(request, "edit")
            _lock("meal-record-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise MealRecordOperationError("この変更操作はすでに処理されています。")
            record = _record_from_payload(payload, lock=True)
            if record.meal_menu.meal_type == MealMenu.MealType.SNACK:
                side_portion = MealRecord.Portion.NOT_SERVED
            before = _snapshot(record)
            note = special_note.strip()
            comment = confirmation_comment.strip()
            portions_changed = (record.main_portion, record.side_portion) != (main_portion, side_portion)
            note_changed = record.special_note != note
            comment_changed = record.confirmation_comment != comment
            if not (portions_changed or note_changed or comment_changed):
                return record
            record.main_portion, record.side_portion = main_portion, side_portion
            record.special_note = note
            record.confirmation_comment = comment
            if note_changed:
                record.confirmation_status = MealRecord.ConfirmationStatus.UNCONFIRMED
                record.confirmer = None
                record.confirmed_at = None
                record.note_publish_status = MealRecord.PublishStatus.PRIVATE
                record.comment_publish_status = MealRecord.PublishStatus.PRIVATE
            elif comment_changed:
                record.comment_publish_status = MealRecord.PublishStatus.PRIVATE
            record.save()
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                           before=before, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except MealRecordOperationError:
        raise
    except DatabaseError as exc:
        raise MealRecordOperationError("変更と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def confirm_meal_record(request, *, record_id, token, confirmation_comment=""):
    payload = _decode(request, token, "confirm", record_id)
    if not isinstance(confirmation_comment, str):
        raise MealRecordOperationError("確認コメントを確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            menu_date = MealMenu.objects.filter(pk=payload["meal_menu_id"]).values_list(
                "target_date", flat=True
            ).first()
            if menu_date is None:
                raise MealRecordOperationError("食事記録の対象日を確認できません。")
            lock_notebook_publication_day(menu_date)
            actor = _require_actor(request, "confirm")
            _lock("meal-record-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise MealRecordOperationError("この確認操作はすでに処理されています。")
            record = _record_from_payload(payload, lock=True)
            if record.confirmation_status != MealRecord.ConfirmationStatus.UNCONFIRMED:
                raise MealRecordOperationError("未確認の記録だけ確認できます。")
            before = _snapshot(record)
            record.confirmation_status = MealRecord.ConfirmationStatus.CONFIRMED
            record.confirmer = actor
            record.confirmed_at = timezone.now()
            comment = confirmation_comment.strip()
            if record.confirmation_comment != comment:
                record.confirmation_comment = comment
                record.comment_publish_status = MealRecord.PublishStatus.PRIVATE
            record.save()
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CONFIRM,
                           before=before, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except MealRecordOperationError:
        raise
    except DatabaseError as exc:
        raise MealRecordOperationError("確認と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def bulk_confirm_meal_records(request, *, operations):
    """Confirm selected no-note records as one transaction, recording each row."""
    if not operations or len(operations) > 100:
        raise MealRecordOperationError("確認対象を選択してください。")
    payloads = [_decode(request, token, "confirm", record_id) for record_id, token in operations]
    if len({p["nonce"] for p in payloads}) != len(payloads) or len({p["record_id"] for p in payloads}) != len(payloads):
        raise MealRecordOperationError("確認対象が重複しています。再読み込みしてください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _require_actor(request, "confirm")
            records = []
            for payload in sorted(payloads, key=lambda item: item["record_id"]):
                _lock("meal-record-request:" + payload["nonce"])
                if _nonce_seen(payload["nonce"]):
                    raise MealRecordOperationError("この確認操作はすでに処理されています。")
                record = _record_from_payload(payload, lock=True)
                if record.confirmation_status != MealRecord.ConfirmationStatus.UNCONFIRMED or record.special_note.strip():
                    raise MealRecordOperationError("一括確認できない記録が含まれています。")
                records.append((record, payload))
            for record, payload in records:
                before = _snapshot(record)
                record.confirmation_status = MealRecord.ConfirmationStatus.CONFIRMED
                record.confirmer = actor
                record.confirmed_at = timezone.now()
                record.save()
                _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CONFIRM,
                               before=before, after=_snapshot(record), nonce=payload["nonce"])
            return [record for record, _ in records]
    except MealRecordOperationError:
        raise
    except DatabaseError as exc:
        raise MealRecordOperationError("一括確認に失敗しました。変更は取り消されました。") from exc


def change_meal_record_publication(request, *, record_id, token, note_publish_status, comment_publish_status):
    payload = _decode(request, token, "publish", record_id)
    if (note_publish_status not in MealRecord.PublishStatus.values
            or comment_publish_status not in MealRecord.PublishStatus.values):
        raise MealRecordOperationError("公開状態を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _require_actor(request, "publish")
            _lock("meal-record-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise MealRecordOperationError("この公開変更はすでに処理されています。")
            record = _record_from_payload(payload, lock=True)
            before = _snapshot(record)
            changed = (record.note_publish_status != note_publish_status
                       or record.comment_publish_status != comment_publish_status)
            if not changed:
                return record
            record.note_publish_status = note_publish_status
            record.comment_publish_status = comment_publish_status
            record.save(update_fields=("note_publish_status", "comment_publish_status", "updated_at"))
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                           before=before, after=_snapshot(record), nonce=payload["nonce"], extra={"publication_only": True})
            return record
    except MealRecordOperationError:
        raise
    except DatabaseError as exc:
        raise MealRecordOperationError("公開状態と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def delete_meal_record(request, *, record_id, token, reason, confirmed):
    payload = _decode(request, token, "delete", record_id)
    if not confirmed or not isinstance(reason, str) or not reason.strip():
        raise MealRecordOperationError("削除確認と誤登録理由を入力してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _require_actor(request, "delete")
            _lock("meal-record-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise MealRecordOperationError("この削除操作はすでに処理されています。")
            record = _record_from_payload(payload, lock=True)
            notebook_state = _require_notebook_impact_clear(record)
            before = _snapshot(record)
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.DELETE,
                           before=before, after=None, nonce=payload["nonce"],
                           extra={"reason": reason.strip(), "notebook_state": notebook_state})
            record.delete()
    except MealRecordOperationError:
        raise
    except DatabaseError as exc:
        raise MealRecordOperationError("削除と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def _require_notebook_impact_clear(record):
    """Preserve the current confirmation flow and block reviewed notebooks."""
    return require_notebook_delete_allowed(
        facility_user_id=record.facility_user_id,
        target_date=record.meal_menu.target_date,
        error_type=MealRecordOperationError,
    )


def list_meal_record_rows(target_date, *, include_records, facility_users=None):
    menus = list(MealMenu.objects.filter(target_date=target_date).order_by("meal_type", "pk"))
    users = (list(facility_users) if facility_users is not None
             else list(FacilityUser.objects.all().order_by("name_kana", "full_name", "pk")))
    users = [u for u in users if derive_facility_user_status(u, target_date) == "利用中"]
    rows = []
    for menu in menus:
        for user in users:
            record = MealRecord.objects.filter(facility_user=user, meal_menu=menu).select_related("recorder", "confirmer").first() if include_records else None
            rows.append({"user": user, "menu": menu, "record": record})
    return rows
