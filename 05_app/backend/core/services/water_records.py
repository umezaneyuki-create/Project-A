"""Small, transactional operations for A-1 No.20 water records."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core.models import FacilityCalendar, FacilityUser, OperationHistory, SystemSetting, SystemUser, WaterRecord
from core.services.facility_operations import WATER_CUP_ML_CODE, WATER_SETTING_LOCK_ID
from core.services.facility_user_management import derive_facility_user_status
from core.services.notebooks import lock_notebook_publication_day
from core.services.record_publication_defaults import (
    WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    PublicationDefaultsError,
    read_publication_default,
)
from core.services.staff_permissions import has_staff_permission


WATER_REQUEST_SALT = "project-a.water-record-cup-add"
WATER_REQUEST_MAX_AGE_SECONDS = 3600
WATER_RECORD_ENTITY = "No.20"


class WaterRecordOperationError(Exception):
    """A water-record operation cannot safely be completed."""


@dataclass(frozen=True)
class WaterCupResult:
    record: WaterRecord | None
    created: bool


def issue_water_cup_token(*, actor_id, facility_user_id):
    """Create a short-lived, operation-bound token for a single tap."""
    return signing.dumps({
        "actor_id": int(actor_id),
        "facility_user_id": int(facility_user_id),
        "operation": "water_cup_add",
        "nonce": uuid4().hex,
    }, salt=WATER_REQUEST_SALT)


def issue_water_entry_token(*, actor_id, facility_user_id):
    """Create a short-lived token for an explicit water note/cup entry."""
    return signing.dumps({
        "actor_id": int(actor_id),
        "facility_user_id": int(facility_user_id),
        "operation": "water_record_entry",
        "nonce": uuid4().hex,
    }, salt=WATER_REQUEST_SALT)


def _decode_request_token(token, *, actor_id, facility_user_id, operation="water_cup_add"):
    try:
        payload = signing.loads(token, salt=WATER_REQUEST_SALT, max_age=WATER_REQUEST_MAX_AGE_SECONDS)
        if (
            payload.get("actor_id") != int(actor_id)
            or payload.get("facility_user_id") != int(facility_user_id)
            or payload.get("operation") != operation
            or not isinstance(payload.get("nonce"), str)
            or len(payload["nonce"]) != 32
        ):
            raise signing.BadSignature("token is not bound to this operation")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise WaterRecordOperationError("操作の有効期限が切れたか、送信内容を確認できません。画面を再読み込みしてください。") from exc


def current_water_cup_ml():
    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE).first()
    if setting is None or not setting.is_active:
        return None
    raw = setting.setting_value
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if str(value) != str(raw).strip() or not 1 <= value <= 1000:
        return None
    return value


def _actor_for(request, operation):
    if not has_staff_permission(request, "WATER_RECORD", operation):
        raise WaterRecordOperationError("この水分記録操作を実行する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise WaterRecordOperationError("記録職員を確認できません。") from exc


def _history(*, actor, record_id, operation, details):
    OperationHistory.objects.create(
        target_entity=WATER_RECORD_ENTITY,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details=details,
    )


def _request_lock_key(nonce):
    return int.from_bytes(sha256(nonce.encode("ascii")).digest()[:8], "big", signed=True)


def register_water_cup(request, facility_user_id, request_token, *, special_note=""):
    """Save one cup and No.29 history atomically, honoring a single tap token."""
    if not isinstance(special_note, str):
        raise WaterRecordOperationError("特記事項を確認してください。")
    special_note = special_note.strip()
    payload = _decode_request_token(
        request_token, actor_id=request.user.pk, facility_user_id=facility_user_id
    )
    if connection.vendor != "postgresql":
        raise WaterRecordOperationError("水分記録の重複防止に必要なDB機能を利用できません。")

    try:
        with transaction.atomic():
            today = timezone.localdate()
            lock_notebook_publication_day(today)
            actor = _actor_for(request, "create")
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])

            prior_history = OperationHistory.objects.filter(
                target_entity=WATER_RECORD_ENTITY,
                operation_type=OperationHistory.OperationType.CREATE,
                change_details__request_nonce=payload["nonce"],
            ).first()
            if prior_history is not None:
                record_id = (prior_history.change_details or {}).get("record_id")
                record = WaterRecord.objects.filter(pk=record_id).first() if record_id else None
                return WaterCupResult(record=record, created=False)

            # Use the same transaction lock as the existing No.32 setter. A
            # concurrent change therefore takes effect wholly before or after
            # this record's snapshot.
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WATER_SETTING_LOCK_ID])

            try:
                facility_user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
            except FacilityUser.DoesNotExist as exc:
                raise WaterRecordOperationError("対象の施設利用者を確認できません。") from exc
            if derive_facility_user_status(facility_user, today) != "利用中":
                raise WaterRecordOperationError("本日のNo.4利用可能期間外のため、水分を記録できません。")
            if FacilityCalendar.objects.filter(
                    target_date=today, day_type=FacilityCalendar.DayType.CLOSED).exists():
                raise WaterRecordOperationError("施設が当日休業のため、水分を記録できません。")

            setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE).first()
            if setting is None:
                raise WaterRecordOperationError("水分1杯の換算量が未設定です。施設管理者に初回登録を依頼してください。")
            if not setting.is_active:
                raise WaterRecordOperationError("水分1杯の換算量設定が無効です。施設管理者に確認してください。")
            raw_value = setting.setting_value
            try:
                cup_ml = int(raw_value)
            except (TypeError, ValueError) as exc:
                raise WaterRecordOperationError("水分1杯の換算量設定が不正です。施設管理者に確認してください。") from exc
            if str(cup_ml) != str(raw_value).strip() or not 1 <= cup_ml <= 1000:
                raise WaterRecordOperationError("水分1杯の換算量設定が不正です。施設管理者に確認してください。")

            if special_note:
                try:
                    note_publish_status = read_publication_default(
                        WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE, for_update=True,
                    )
                except PublicationDefaultsError as exc:
                    raise WaterRecordOperationError(str(exc)) from exc
                note_confirmation_status = WaterRecord.NoteConfirmationStatus.UNCONFIRMED
            else:
                note_publish_status = None
                note_confirmation_status = None

            record = WaterRecord.objects.create(
                facility_user=facility_user,
                recorded_by=actor,
                cup_count=1,
                cup_ml=cup_ml,
                drink_type="",
                special_note=special_note,
                note_publish_status=note_publish_status,
                note_confirmation_status=note_confirmation_status,
                note_confirmed_by=None,
                note_confirmed_at=None,
            )
            _history(
                actor=actor,
                record_id=record.pk,
                operation=OperationHistory.OperationType.CREATE,
                details={
                    "before": None,
                    "after": {
                        "facility_user_id": facility_user.pk,
                        "recorded_by_id": actor.pk,
                        "cup_count": 1,
                        "cup_ml": cup_ml,
                        "drink_type": "",
                        "special_note": record.special_note,
                        "note_publish_status": record.note_publish_status,
                        "note_confirmation_status": record.note_confirmation_status,
                        "created_at": record.created_at.isoformat(),
                    },
                    "request_nonce": payload["nonce"],
                    "record_id": record.pk,
                },
            )
            return WaterCupResult(record=record, created=True)
    except DatabaseError as exc:
        raise WaterRecordOperationError("水分記録を保存できませんでした。画面を確認して再操作してください。") from exc


def register_water_entry(request, facility_user_id, request_token, *, entry_type, cup_count=None,
                         drink_type="", special_note=""):
    """Create a note-only or cups-and-note record, separate from the one-tap path."""
    if (entry_type not in {"note_only", "cups_and_note"}
            or not isinstance(special_note, str)
            or not isinstance(drink_type, str)):
        raise WaterRecordOperationError("水分記録内容を確認してください。")
    special_note = special_note.strip()
    drink_type = drink_type.strip()
    if not special_note:
        raise WaterRecordOperationError("特記事項を入力してください。")
    if entry_type == "note_only":
        if cup_count is not None:
            raise WaterRecordOperationError("特記事項のみの場合、杯数は入力できません。")
        saved_cup_count = None
        cup_ml = None
    else:
        if isinstance(cup_count, bool) or not isinstance(cup_count, int) or cup_count < 1:
            raise WaterRecordOperationError("提供杯数は1以上で入力してください。")
        saved_cup_count = cup_count
        cup_ml = None

    payload = _decode_request_token(
        request_token,
        actor_id=request.user.pk,
        facility_user_id=facility_user_id,
        operation="water_record_entry",
    )
    if connection.vendor != "postgresql":
        raise WaterRecordOperationError("水分記録の重複防止に必要なDB機能を利用できません。")

    try:
        with transaction.atomic():
            today = timezone.localdate()
            lock_notebook_publication_day(today)
            actor = _actor_for(request, "create")
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])

            prior_history = OperationHistory.objects.filter(
                target_entity=WATER_RECORD_ENTITY,
                operation_type=OperationHistory.OperationType.CREATE,
                change_details__request_nonce=payload["nonce"],
            ).first()
            if prior_history is not None:
                record_id = (prior_history.change_details or {}).get("record_id")
                record = WaterRecord.objects.filter(pk=record_id).first() if record_id else None
                return WaterCupResult(record=record, created=False)

            try:
                facility_user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
            except FacilityUser.DoesNotExist as exc:
                raise WaterRecordOperationError("対象の施設利用者を確認できません。") from exc
            if derive_facility_user_status(facility_user, today) != "利用中":
                raise WaterRecordOperationError("本日のNo.4利用可能期間外のため、水分を記録できません。")
            if FacilityCalendar.objects.filter(
                    target_date=today, day_type=FacilityCalendar.DayType.CLOSED).exists():
                raise WaterRecordOperationError("施設が当日休業のため、水分を記録できません。")

            if entry_type == "cups_and_note":
                # Serialize the setting snapshot with the existing No.32 water-cup writer.
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WATER_SETTING_LOCK_ID])
                setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE).first()
                if setting is None:
                    raise WaterRecordOperationError("水分1杯の換算量が未設定です。特記事項のみで登録するか、施設管理者に初回登録を依頼してください。")
                if not setting.is_active:
                    raise WaterRecordOperationError("水分1杯の換算量設定が無効です。施設管理者に確認してください。")
                raw_value = setting.setting_value
                try:
                    cup_ml = int(raw_value)
                except (TypeError, ValueError) as exc:
                    raise WaterRecordOperationError("水分1杯の換算量設定が不正です。施設管理者に確認してください。") from exc
                if str(cup_ml) != str(raw_value).strip() or not 1 <= cup_ml <= 1000:
                    raise WaterRecordOperationError("水分1杯の換算量設定が不正です。施設管理者に確認してください。")

            try:
                note_publish_status = read_publication_default(
                    WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE, for_update=True,
                )
            except PublicationDefaultsError as exc:
                raise WaterRecordOperationError(str(exc)) from exc

            record = WaterRecord.objects.create(
                facility_user=facility_user,
                recorded_by=actor,
                cup_count=saved_cup_count,
                cup_ml=cup_ml,
                drink_type=drink_type,
                special_note=special_note,
                note_publish_status=note_publish_status,
                note_confirmation_status=WaterRecord.NoteConfirmationStatus.UNCONFIRMED,
                note_confirmed_by=None,
                note_confirmed_at=None,
            )
            _history(
                actor=actor,
                record_id=record.pk,
                operation=OperationHistory.OperationType.CREATE,
                details={
                    "before": None,
                    "after": {
                        **_record_snapshot(record),
                    },
                    "request_nonce": payload["nonce"],
                    "record_id": record.pk,
                },
            )
            return WaterCupResult(record=record, created=True)
    except DatabaseError as exc:
        raise WaterRecordOperationError("水分記録と変更履歴の保存に失敗しました。変更は取り消されました。") from exc


def _record_snapshot(record):
    return {
        "facility_user_id": record.facility_user_id,
        "recorded_by_id": record.recorded_by_id,
        "cup_count": record.cup_count,
        "cup_ml": record.cup_ml,
        "drink_type": record.drink_type,
        "special_note": record.special_note,
        "note_publish_status": record.note_publish_status,
        "note_confirmation_status": record.note_confirmation_status,
        "note_confirmed_by_id": record.note_confirmed_by_id,
        "note_confirmed_at": record.note_confirmed_at.isoformat() if record.note_confirmed_at else None,
        "created_at": record.created_at.isoformat(),
    }


def cancel_water_record(request, facility_user_id, record_id):
    """Delete one current-day record with its No.29 audit entry atomically."""
    if connection.vendor != "postgresql":
        raise WaterRecordOperationError("水分記録の取消に必要なDB機能を利用できません。")
    try:
        with transaction.atomic():
            actor = _actor_for(request, "delete")
            target_date = WaterRecord.objects.filter(
                pk=record_id, facility_user_id=facility_user_id,
            ).values_list("created_at__date", flat=True).first()
            if target_date is None:
                raise WaterRecordOperationError("対象水分記録を確認できません。")
            lock_notebook_publication_day(target_date)
            try:
                record = WaterRecord.objects.select_for_update().get(
                    pk=record_id,
                    facility_user_id=facility_user_id,
                    created_at__date=timezone.localdate(),
                )
            except WaterRecord.DoesNotExist as exc:
                raise WaterRecordOperationError("本日の対象水分記録を確認できません。") from exc
            before = _record_snapshot(record)
            record_id = record.pk
            record.delete()
            _history(
                actor=actor,
                record_id=record_id,
                operation=OperationHistory.OperationType.DELETE,
                details={"before": before, "after": None, "reason": "当日水分記録の1件取消"},
            )
            return record_id
    except DatabaseError as exc:
        raise WaterRecordOperationError("水分記録を取り消せませんでした。状態を確認して再操作してください。") from exc


def water_day_summary(facility_user, target_date=None):
    target_date = target_date or timezone.localdate()
    records = list(
        WaterRecord.objects.filter(facility_user=facility_user, created_at__date=target_date)
        .select_related("recorded_by")
        .order_by("created_at", "pk")
    )
    cup_records = [record for record in records if record.cup_count is not None]
    return {
        "records": records,
        "cup_count": sum(record.cup_count for record in cup_records),
        "estimated_ml": sum(record.cup_count * record.cup_ml for record in cup_records),
        "last_water": cup_records[-1] if cup_records else None,
    }
