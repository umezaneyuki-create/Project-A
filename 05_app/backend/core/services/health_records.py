"""Transactional No.16/17 health measurement registration and history."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core.models import (
    FacilityUser,
    FacilityCalendar,
    HealthMeasurementRecord,
    HealthRecord,
    OperationHistory,
    SystemUser,
)
from core.services.facility_user_management import derive_facility_user_status
from core.services.notebooks import lock_notebook_publication_day, require_notebook_delete_allowed
from core.services.record_publication_defaults import (
    HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
    HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    PublicationDefaultsError,
    read_publication_default,
)
from core.services.staff_permissions import has_staff_permission


HEALTH_REQUEST_SALT = "project-a.health-measurement-register"
HEALTH_REQUEST_MAX_AGE_SECONDS = 3600
HEALTH_NOTE_SALT = "project-a.health-special-note"
HEALTH_NOTE_MAX_AGE_SECONDS = 1800
HEALTH_RECORD_ENTITY = "No.16"
HEALTH_MEASUREMENT_ENTITY = "No.17"
HEALTH_ADOPTION_SALT = "project-a.health-record-adoption"
HEALTH_ADOPTION_MAX_AGE_SECONDS = 1800
ADOPTION_GROUPS = {
    "temperature": {
        "source": "confirmed_temperature_source", "confirmed": ("confirmed_temperature",),
        "measured": ("temperature",),
    },
    "blood_pressure": {
        "source": "confirmed_blood_pressure_source",
        "confirmed": ("confirmed_systolic_blood_pressure", "confirmed_diastolic_blood_pressure"),
        "measured": ("systolic_blood_pressure", "diastolic_blood_pressure"),
    },
    "pulse": {"source": "confirmed_pulse_source", "confirmed": ("confirmed_pulse",), "measured": ("pulse",)},
    "oxygen_saturation": {
        "source": "confirmed_oxygen_saturation_source", "confirmed": ("confirmed_oxygen_saturation",),
        "measured": ("oxygen_saturation",),
    },
}
MEASUREMENT_FIELDS = (
    "temperature", "systolic_blood_pressure", "diastolic_blood_pressure",
    "pulse", "oxygen_saturation", "weight", "height",
)


class HealthRecordOperationError(Exception):
    """A health measurement operation cannot safely be completed."""


@dataclass(frozen=True)
class HealthMeasurementResult:
    record: HealthMeasurementRecord | None
    created: bool


@dataclass(frozen=True)
class HealthSpecialNoteResult:
    record: HealthRecord
    created: bool
    changed: bool


def issue_health_measurement_token(*, actor_id, facility_user_id, target_date):
    return signing.dumps({
        "actor_id": int(actor_id),
        "facility_user_id": int(facility_user_id),
        "target_date": target_date.isoformat(),
        "operation": "health_measurement_register",
        "nonce": uuid4().hex,
    }, salt=HEALTH_REQUEST_SALT)


def _decode_token(token, *, actor_id, facility_user_id, target_date):
    try:
        payload = signing.loads(token, salt=HEALTH_REQUEST_SALT, max_age=HEALTH_REQUEST_MAX_AGE_SECONDS)
        if (
            payload.get("actor_id") != int(actor_id)
            or payload.get("facility_user_id") != int(facility_user_id)
            or payload.get("target_date") != target_date.isoformat()
            or payload.get("operation") != "health_measurement_register"
            or not isinstance(payload.get("nonce"), str)
            or len(payload["nonce"]) != 32
        ):
            raise signing.BadSignature("token is not bound to this operation")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise HealthRecordOperationError("操作の有効期限が切れたか、送信内容を確認できません。画面を再読み込みしてください。") from exc


def _actor_for(request):
    if not has_staff_permission(request, "HEALTH_RECORD", "create"):
        raise HealthRecordOperationError("健康測定を記録する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise HealthRecordOperationError("測定職員を確認できません。") from exc


def _serializable(value):
    if isinstance(value, (date,)):
        return value.isoformat()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _request_lock_key(nonce):
    return int.from_bytes(sha256(nonce.encode("ascii")).digest()[:8], "big", signed=True)


def _lock_publication_day_for_record(health_record_id):
    target_date = HealthRecord.objects.filter(pk=health_record_id).values_list("target_date", flat=True).first()
    if target_date is None:
        raise HealthRecordOperationError("対象の健康記録がありません。")
    lock_notebook_publication_day(target_date)
    return target_date


def _write_history(*, entity, record_id, actor, after, request_nonce):
    OperationHistory.objects.create(
        target_entity=entity,
        target_record_id=str(record_id),
        operation_type=OperationHistory.OperationType.CREATE,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": None, "after": after, "request_nonce": request_nonce},
    )


def register_health_measurement(request, facility_user_id, target_date, values, request_token):
    payload = _decode_token(
        request_token, actor_id=request.user.pk, facility_user_id=facility_user_id, target_date=target_date
    )
    if connection.vendor != "postgresql":
        raise HealthRecordOperationError("健康測定の重複防止に必要なDB機能を利用できません。")
    if not isinstance(target_date, date) or not any(values.get(name) is not None for name in MEASUREMENT_FIELDS):
        raise HealthRecordOperationError("健康測定内容を確認してください。")
    for field_name, label, unit in (("weight", "体重", "kg"), ("height", "身長", "cm")):
        value = values.get(field_name)
        if value is None:
            continue
        try:
            decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
            valid_precision = decimal_value.is_finite() and decimal_value == decimal_value.quantize(Decimal("0.1"))
        except (InvalidOperation, TypeError, ValueError):
            valid_precision = False
        if not valid_precision:
            raise HealthRecordOperationError(f"{label}は0.1{unit}単位で入力してください。")
    measured_at = values.get("measured_at")
    if (
        not isinstance(measured_at, datetime)
        or timezone.is_naive(measured_at)
        or timezone.localtime(measured_at).date() != target_date
    ):
        raise HealthRecordOperationError("測定日と対象日が一致していません。対象日を確認してください。")
    systolic, diastolic = values.get("systolic_blood_pressure"), values.get("diastolic_blood_pressure")
    if (systolic is None) != (diastolic is None):
        raise HealthRecordOperationError("血圧を記録する場合は、収縮期・拡張期の両方を入力してください。")

    try:
        with transaction.atomic():
            lock_notebook_publication_day(target_date)
            actor = _actor_for(request)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])
            prior = OperationHistory.objects.filter(
                target_entity=HEALTH_MEASUREMENT_ENTITY,
                operation_type=OperationHistory.OperationType.CREATE,
                change_details__request_nonce=payload["nonce"],
            ).first()
            if prior is not None:
                measurement = HealthMeasurementRecord.objects.filter(pk=prior.target_record_id).first()
                return HealthMeasurementResult(record=measurement, created=False)

            try:
                facility_user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
            except FacilityUser.DoesNotExist as exc:
                raise HealthRecordOperationError("対象の施設利用者を確認できません。") from exc
            if derive_facility_user_status(facility_user, target_date) != "利用中":
                raise HealthRecordOperationError("対象日はNo.4の利用可能期間外のため、健康測定を記録できません。")
            if (target_date == timezone.localdate() and FacilityCalendar.objects.filter(
                    target_date=target_date, day_type=FacilityCalendar.DayType.CLOSED).exists()):
                raise HealthRecordOperationError("施設が当日休業のため、健康測定を記録できません。")

            health_record = HealthRecord.objects.filter(facility_user=facility_user, target_date=target_date).first()
            created_health_record = health_record is None
            if created_health_record:
                try:
                    confirmation_comment_publish_status = read_publication_default(
                        HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE, for_update=True,
                    )
                    special_note_publish_status = read_publication_default(
                        HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE, for_update=True,
                    )
                except PublicationDefaultsError as exc:
                    raise HealthRecordOperationError(str(exc)) from exc
                health_record = HealthRecord.objects.create(
                    facility_user=facility_user,
                    target_date=target_date,
                    confirmed_temperature=None,
                    confirmed_systolic_blood_pressure=None,
                    confirmed_diastolic_blood_pressure=None,
                    confirmed_pulse=None,
                    confirmed_oxygen_saturation=None,
                    special_note="",
                    special_note_publish_status=special_note_publish_status,
                    confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED,
                    confirmed_by=None,
                    confirmed_at=None,
                    confirmation_comment="",
                    confirmation_comment_publish_status=confirmation_comment_publish_status,
                    confirmed_temperature_source=None,
                    confirmed_blood_pressure_source=None,
                    confirmed_pulse_source=None,
                    confirmed_oxygen_saturation_source=None,
                )
                _write_history(
                    entity=HEALTH_RECORD_ENTITY,
                    record_id=health_record.pk,
                    actor=actor,
                    after={
                        "facility_user_id": facility_user.pk,
                        "target_date": target_date.isoformat(),
                        "confirmed_temperature": None,
                        "confirmed_systolic_blood_pressure": None,
                        "confirmed_diastolic_blood_pressure": None,
                        "confirmed_pulse": None,
                        "confirmed_oxygen_saturation": None,
                        "special_note": "",
                        "special_note_publish_status": health_record.special_note_publish_status,
                        "confirmation_status": health_record.confirmation_status,
                        "confirmed_by_id": None,
                        "confirmed_at": None,
                        "confirmation_comment": "",
                        "confirmation_comment_publish_status": health_record.confirmation_comment_publish_status,
                        "confirmed_temperature_source_id": None,
                        "confirmed_blood_pressure_source_id": None,
                        "confirmed_pulse_source_id": None,
                        "confirmed_oxygen_saturation_source_id": None,
                        "created_at": health_record.created_at.isoformat(),
                        "updated_at": health_record.updated_at.isoformat(),
                    },
                    request_nonce=payload["nonce"],
                )

            record = HealthMeasurementRecord.objects.create(
                health_record=health_record,
                measured_at=values["measured_at"],
                measured_by=actor,
                **{name: values.get(name) for name in MEASUREMENT_FIELDS},
                adopted_history=False,
            )
            _write_history(
                entity=HEALTH_MEASUREMENT_ENTITY,
                record_id=record.pk,
                actor=actor,
                after={
                    "health_record_id": health_record.pk,
                    "measured_at": record.measured_at.isoformat(),
                    "measured_by_id": actor.pk,
                    **{name: _serializable(getattr(record, name)) for name in MEASUREMENT_FIELDS},
                    "adopted_history": False,
                    "created_at": record.created_at.isoformat(),
                    "updated_at": record.updated_at.isoformat(),
                },
                request_nonce=payload["nonce"],
            )
            return HealthMeasurementResult(record=record, created=True)
    except DatabaseError as exc:
        raise HealthRecordOperationError("健康測定を保存できませんでした。画面を確認して再操作してください。") from exc


def issue_health_special_note_token(*, actor_id, facility_user_id, target_date, health_record=None):
    operation = "edit" if health_record else "create"
    return signing.dumps({
        "actor_id": int(actor_id),
        "facility_user_id": int(facility_user_id),
        "target_date": target_date.isoformat(),
        "health_record_id": health_record.pk if health_record else None,
        "health_updated_at": health_record.updated_at.isoformat() if health_record else None,
        "operation": operation,
        "nonce": uuid4().hex,
    }, salt=HEALTH_NOTE_SALT)


def save_health_special_note(request, *, facility_user_id, target_date, special_note, token):
    """Create or edit only the No.16 special note, atomically with its No.29 entry."""
    try:
        payload = signing.loads(token, salt=HEALTH_NOTE_SALT, max_age=HEALTH_NOTE_MAX_AGE_SECONDS)
        if (payload.get("actor_id") != int(request.user.pk)
                or payload.get("facility_user_id") != int(facility_user_id)
                or payload.get("target_date") != target_date.isoformat()
                or payload.get("operation") not in {"create", "edit"}
                or not isinstance(payload.get("nonce"), str)):
            raise signing.BadSignature("health note token mismatch")
        int(payload["nonce"], 16)
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise HealthRecordOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc

    if not isinstance(target_date, date) or not isinstance(special_note, str):
        raise HealthRecordOperationError("健康特記事項を確認してください。")
    special_note = special_note.strip()
    operation = payload["operation"]
    if operation == "create" and not special_note:
        raise HealthRecordOperationError("新規の健康記録には特記事項を入力してください。")
    if operation == "edit" and payload.get("health_record_id") is None:
        raise HealthRecordOperationError("対象の健康記録を確認できません。")
    if connection.vendor != "postgresql":
        raise HealthRecordOperationError("健康記録の重複防止に必要なDB機能を利用できません。")

    try:
        with transaction.atomic():
            lock_notebook_publication_day(target_date)
            required_operations = ("create",) if operation == "create" else ("view", "edit")
            if not all(has_staff_permission(request, "HEALTH_RECORD", item) for item in required_operations):
                raise HealthRecordOperationError("健康特記事項を保存する権限がありません。")
            try:
                actor = SystemUser.objects.get(pk=request.user.pk)
            except Exception as exc:
                raise HealthRecordOperationError("記録職員を確認できません。") from exc

            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])
            prior = OperationHistory.objects.filter(
                target_entity=HEALTH_RECORD_ENTITY,
                change_details__request_nonce=payload["nonce"],
            ).first()
            if prior is not None:
                record = HealthRecord.objects.filter(pk=prior.target_record_id).first()
                if record is None:
                    raise HealthRecordOperationError("対象の健康記録を確認できません。")
                return HealthSpecialNoteResult(record=record, created=False, changed=False)

            try:
                facility_user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
            except FacilityUser.DoesNotExist as exc:
                raise HealthRecordOperationError("対象の施設利用者を確認できません。") from exc
            if derive_facility_user_status(facility_user, target_date) != "利用中":
                raise HealthRecordOperationError("対象日はNo.4の利用可能期間外のため、健康記録を保存できません。")
            if (target_date == timezone.localdate() and FacilityCalendar.objects.filter(
                    target_date=target_date, day_type=FacilityCalendar.DayType.CLOSED).exists()):
                raise HealthRecordOperationError("施設が当日休業のため、健康記録を保存できません。")

            record = HealthRecord.objects.select_for_update().filter(
                facility_user=facility_user, target_date=target_date,
            ).first()
            if operation == "create":
                if record is not None:
                    raise HealthRecordOperationError("健康記録の状態が変わりました。再読み込みしてください。")
                try:
                    # Keep the established A-4 row lock order: comment, then special note.
                    comment_status = read_publication_default(
                        HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE, for_update=True,
                    )
                    note_status = read_publication_default(
                        HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE, for_update=True,
                    )
                except PublicationDefaultsError as exc:
                    raise HealthRecordOperationError(str(exc)) from exc
                record = HealthRecord.objects.create(
                    facility_user=facility_user,
                    target_date=target_date,
                    confirmed_temperature=None,
                    confirmed_systolic_blood_pressure=None,
                    confirmed_diastolic_blood_pressure=None,
                    confirmed_pulse=None,
                    confirmed_oxygen_saturation=None,
                    special_note=special_note,
                    special_note_publish_status=note_status,
                    confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED,
                    confirmed_by=None,
                    confirmed_at=None,
                    confirmation_comment="",
                    confirmation_comment_publish_status=comment_status,
                    confirmed_temperature_source=None,
                    confirmed_blood_pressure_source=None,
                    confirmed_pulse_source=None,
                    confirmed_oxygen_saturation_source=None,
                )
                after = {
                    "facility_user_id": facility_user.pk,
                    "target_date": target_date.isoformat(),
                    "special_note": record.special_note,
                    "special_note_publish_status": record.special_note_publish_status,
                    "confirmation_comment": record.confirmation_comment,
                    "confirmation_comment_publish_status": record.confirmation_comment_publish_status,
                    "confirmation_status": record.confirmation_status,
                    "confirmed_temperature": None,
                    "confirmed_systolic_blood_pressure": None,
                    "confirmed_diastolic_blood_pressure": None,
                    "confirmed_pulse": None,
                    "confirmed_oxygen_saturation": None,
                    "confirmed_temperature_source_id": None,
                    "confirmed_blood_pressure_source_id": None,
                    "confirmed_pulse_source_id": None,
                    "confirmed_oxygen_saturation_source_id": None,
                    "confirmed_by_id": None,
                    "confirmed_at": None,
                    "created_at": record.created_at.isoformat(),
                    "updated_at": record.updated_at.isoformat(),
                }
                _history(
                    entity=HEALTH_RECORD_ENTITY,
                    record_id=record.pk,
                    actor=actor,
                    operation=OperationHistory.OperationType.CREATE,
                    before=None,
                    after=after,
                    nonce=payload["nonce"],
                )
                return HealthSpecialNoteResult(record=record, created=True, changed=True)

            if (record is None or record.pk != payload.get("health_record_id")
                    or record.updated_at.isoformat() != payload.get("health_updated_at")):
                raise HealthRecordOperationError("画面表示後に健康記録が変更されています。再読み込みしてください。")
            if record.special_note == special_note:
                return HealthSpecialNoteResult(record=record, created=False, changed=False)

            before = {"special_note": record.special_note}
            record.special_note = special_note
            record.save(update_fields=("special_note", "updated_at"))
            _history(
                entity=HEALTH_RECORD_ENTITY,
                record_id=record.pk,
                actor=actor,
                operation=OperationHistory.OperationType.UPDATE,
                before=before,
                after={"special_note": record.special_note},
                nonce=payload["nonce"],
            )
            return HealthSpecialNoteResult(record=record, created=False, changed=True)
    except DatabaseError as exc:
        raise HealthRecordOperationError("健康記録と変更履歴の保存に失敗しました。変更は取り消されました。") from exc


def health_measurements_for_day(facility_user, target_date):
    return HealthMeasurementRecord.objects.filter(
        health_record__facility_user=facility_user,
        health_record__target_date=target_date,
    ).select_related("measured_by").order_by("measured_at", "pk")


def issue_health_adoption_token(*, actor_id, health_record, measurement, group):
    if group not in ADOPTION_GROUPS:
        raise HealthRecordOperationError("採用対象を確認できません。")
    return signing.dumps({
        "actor_id": int(actor_id), "health_record_id": health_record.pk,
        "measurement_id": measurement.pk, "group": group,
        "health_updated_at": health_record.updated_at.isoformat(),
        "measurement_updated_at": measurement.updated_at.isoformat(), "nonce": uuid4().hex,
    }, salt=HEALTH_ADOPTION_SALT)


def _adoption_actor(request):
    if not has_staff_permission(request, "HEALTH_RECORD", "confirm"):
        raise HealthRecordOperationError("健康記録を確認・確定する権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise HealthRecordOperationError("確認職員を確認できません。") from exc


def health_record_adoption_state(health_record):
    if health_record is None:
        return {"confirmation_status": HealthRecord.ConfirmationStatus.UNCONFIRMED, "groups": {}}
    groups = {}
    for group, config in ADOPTION_GROUPS.items():
        source = getattr(health_record, config["source"])
        confirmed = tuple(getattr(health_record, field) for field in config["confirmed"])
        valid_source = source is not None and source.health_record_id == health_record.pk
        matches_source = valid_source and all(
            value is not None and value == getattr(source, measured_field)
            for value, measured_field in zip(confirmed, config["measured"])
        )
        groups[group] = {"source": source if valid_source else None, "values": confirmed,
                         "matches_source": matches_source}
    complete = all(item["source"] is not None and item["matches_source"] for item in groups.values())
    return {
        "confirmation_status": HealthRecord.ConfirmationStatus.CONFIRMED if complete else HealthRecord.ConfirmationStatus.UNCONFIRMED,
        "groups": groups,
    }


def measurement_adoption_label(health_record, measurement):
    if any(getattr(health_record, group["source"] + "_id") == measurement.pk
           for group in ADOPTION_GROUPS.values()):
        return "現在採用中"
    return "過去に採用" if measurement.adopted_history else "未採用"


def health_measurement_review_flags(measurement, thresholds):
    """Derive current threshold flags; never persists a review state."""
    def outside(value, lower, upper):
        if value is None:
            return False
        low = thresholds.get(lower)
        high = thresholds.get(upper)
        try:
            return (bool(low) and value <= type(value)(low)) or (bool(high) and value >= type(value)(high))
        except (TypeError, ValueError):
            return False

    result = []
    if outside(measurement.temperature, "temperature_lower", "temperature_upper"):
        result.append("temperature")
    if (outside(measurement.systolic_blood_pressure, "systolic_lower", "systolic_upper")
            or outside(measurement.diastolic_blood_pressure, "diastolic_lower", "diastolic_upper")):
        result.append("blood_pressure")
    if outside(measurement.pulse, "pulse_lower", "pulse_upper"):
        result.append("pulse")
    if outside(measurement.oxygen_saturation, "oxygen_saturation_lower", None):
        result.append("oxygen_saturation")
    return tuple(result)


def _history(*, entity, record_id, actor, operation, before, after, nonce, nonces=None):
    details = {"before": before, "after": after, "request_nonce": nonce}
    if nonces:
        details["request_nonces"] = list(nonces)
    OperationHistory.objects.create(
        target_entity=entity, target_record_id=str(record_id), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
        change_details=details,
    )


def adopt_health_measurement(request, *, health_record_id, measurement_id, group, token,
                             confirmation_comment=None):
    if confirmation_comment is not None and not isinstance(confirmation_comment, str):
        raise HealthRecordOperationError("確認コメントを確認してください。")
    if confirmation_comment is not None:
        confirmation_comment = confirmation_comment.strip()
    try:
        payload = signing.loads(token, salt=HEALTH_ADOPTION_SALT, max_age=HEALTH_ADOPTION_MAX_AGE_SECONDS)
        if (payload.get("actor_id") != int(request.user.pk)
                or payload.get("health_record_id") != int(health_record_id)
                or payload.get("measurement_id") != int(measurement_id)
                or payload.get("group") != group
                or not isinstance(payload.get("nonce"), str)):
            raise signing.BadSignature("adoption token mismatch")
        int(payload["nonce"], 16)
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise HealthRecordOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc
    if group not in ADOPTION_GROUPS or connection.vendor != "postgresql":
        raise HealthRecordOperationError("採用操作を安全に実行できません。")
    try:
        with transaction.atomic():
            _lock_publication_day_for_record(health_record_id)
            actor = _adoption_actor(request)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])
            if OperationHistory.objects.filter(change_details__request_nonce=payload["nonce"]).exists():
                raise HealthRecordOperationError("この確認操作はすでに処理されています。")
            record = HealthRecord.objects.select_for_update().get(pk=health_record_id)
            measurement = HealthMeasurementRecord.objects.select_for_update().get(pk=measurement_id)
            if measurement.health_record_id != record.pk:
                raise HealthRecordOperationError("別の健康記録に属する測定値は採用できません。")
            if (record.updated_at.isoformat() != payload.get("health_updated_at")
                    or measurement.updated_at.isoformat() != payload.get("measurement_updated_at")):
                raise HealthRecordOperationError("画面表示後に記録が変更されています。内容を再確認してください。")
            config = ADOPTION_GROUPS[group]
            values = tuple(getattr(measurement, field) for field in config["measured"])
            if not all(value is not None for value in values):
                raise HealthRecordOperationError("対象グループの測定値がありません。")
            now = timezone.now()
            before = {
                "source_id": getattr(record, config["source"] + "_id"),
                **{field: _serializable(getattr(record, field)) for field in config["confirmed"]},
                "confirmation_comment": record.confirmation_comment,
                "confirmation_status": record.confirmation_status,
                "confirmed_by_id": record.confirmed_by_id,
                "confirmed_at": _serializable(record.confirmed_at),
            }
            setattr(record, config["source"], measurement)
            for field, value in zip(config["confirmed"], values):
                setattr(record, field, value)
            record.confirmed_by, record.confirmed_at = actor, now
            if confirmation_comment is not None:
                record.confirmation_comment = confirmation_comment
            state_after = health_record_adoption_state(record)
            record.confirmation_status = state_after["confirmation_status"]
            record.save()
            after = {
                "group": group, "source_id": measurement.pk,
                **{field: _serializable(getattr(record, field)) for field in config["confirmed"]},
                "confirmation_comment": record.confirmation_comment,
                "confirmation_status": record.confirmation_status,
                "confirmed_by_id": actor.pk, "confirmed_at": now.isoformat(),
            }
            _history(entity=HEALTH_RECORD_ENTITY, record_id=record.pk, actor=actor,
                     operation=OperationHistory.OperationType.CONFIRM, before=before, after=after,
                     nonce=payload["nonce"])
            if not measurement.adopted_history:
                measurement_before = {"adopted_history": False}
                measurement.adopted_history = True
                measurement.save(update_fields=("adopted_history", "updated_at"))
                _history(entity=HEALTH_MEASUREMENT_ENTITY, record_id=measurement.pk, actor=actor,
                         operation=OperationHistory.OperationType.CONFIRM, before=measurement_before,
                         after={"adopted_history": True, "health_record_id": record.pk, "group": group},
                         nonce=payload["nonce"])
            return record
    except (HealthRecord.DoesNotExist, HealthMeasurementRecord.DoesNotExist) as exc:
        raise HealthRecordOperationError("対象の健康記録または測定値がありません。") from exc
    except DatabaseError as exc:
        raise HealthRecordOperationError("確認履歴を含む保存に失敗しました。変更は取り消されました。") from exc


def bulk_adopt_health_measurements(request, selections):
    """Atomically adopt explicitly selected, non-flagged groups from the page snapshot."""
    from core.services.facility_operations import HEALTH_THRESHOLD_LOCK_ID, health_threshold_settings

    if not selections or len(selections) > 100:
        raise HealthRecordOperationError("一括確認する項目を選択してください。")
    actor = _adoption_actor(request)
    parsed = []
    seen = set()
    for health_record_id, measurement_id, group, token in selections:
        if group not in ADOPTION_GROUPS or (int(health_record_id), group) in seen:
            raise HealthRecordOperationError("同じ確認グループの重複または不正な選択があります。")
        seen.add((int(health_record_id), group))
        try:
            payload = signing.loads(token, salt=HEALTH_ADOPTION_SALT, max_age=HEALTH_ADOPTION_MAX_AGE_SECONDS)
            if (payload.get("actor_id") != int(request.user.pk)
                    or payload.get("health_record_id") != int(health_record_id)
                    or payload.get("measurement_id") != int(measurement_id)
                    or payload.get("group") != group):
                raise signing.BadSignature("bulk adoption token mismatch")
            int(payload["nonce"], 16)
        except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
            raise HealthRecordOperationError("画面が古いか、選択内容を確認できません。再読み込みしてください。") from exc
        parsed.append((int(health_record_id), int(measurement_id), group, payload))
    if connection.vendor != "postgresql":
        raise HealthRecordOperationError("一括確認に必要なDB機能を利用できません。")
    try:
        with transaction.atomic():
            health_rows = list(HealthRecord.objects.filter(
                pk__in=[item[0] for item in parsed]
            ).values_list("pk", "target_date"))
            if len(health_rows) != len({item[0] for item in parsed}):
                raise HealthRecordOperationError("一括確認する健康記録を確認できません。")
            target_dates = sorted({target_date for _record_id, target_date in health_rows})
            for target_date in target_dates:
                lock_notebook_publication_day(target_date)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [HEALTH_THRESHOLD_LOCK_ID])
            for _record_id, _measurement_id, _group, payload in parsed:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])
                if (OperationHistory.objects.filter(change_details__request_nonce=payload["nonce"]).exists()
                        or OperationHistory.objects.filter(change_details__request_nonces__contains=[payload["nonce"]]).exists()):
                    raise HealthRecordOperationError("一括確認に含まれる操作がすでに処理されています。")
            record_ids = sorted({item[0] for item in parsed})
            records = {obj.pk: obj for obj in HealthRecord.objects.select_for_update().filter(pk__in=record_ids).order_by("pk")}
            measurement_ids = sorted({item[1] for item in parsed})
            measurements = {obj.pk: obj for obj in HealthMeasurementRecord.objects.select_for_update().filter(pk__in=measurement_ids).order_by("pk")}
            thresholds = health_threshold_settings()
            grouped = {}
            for record_id, measurement_id, group, payload in parsed:
                record, measurement = records.get(record_id), measurements.get(measurement_id)
                if record is None or measurement is None or measurement.health_record_id != record_id:
                    raise HealthRecordOperationError("対象の健康記録と測定値の関係を確認できません。")
                if (record.updated_at.isoformat() != payload.get("health_updated_at")
                        or measurement.updated_at.isoformat() != payload.get("measurement_updated_at")):
                    raise HealthRecordOperationError("画面表示後に記録が変更されています。再確認してください。")
                if group in health_measurement_review_flags(measurement, thresholds):
                    raise HealthRecordOperationError("要確認の測定値は一括確認できません。個別に内容を確認してください。")
                config = ADOPTION_GROUPS[group]
                if getattr(record, config["source"] + "_id") is not None:
                    raise HealthRecordOperationError("採用済みグループは一括操作で上書きできません。個別に再確認してください。")
                values = tuple(getattr(measurement, field) for field in config["measured"])
                if not all(value is not None for value in values):
                    raise HealthRecordOperationError("未測定グループは一括確認できません。")
                grouped.setdefault(record_id, []).append((measurement, group, config, values, payload["nonce"]))
            for record_id, items in grouped.items():
                record = records[record_id]
                before_record = {
                    "confirmation_status": record.confirmation_status,
                    "confirmed_by_id": record.confirmed_by_id,
                    "confirmed_at": _serializable(record.confirmed_at),
                    "groups": {},
                }
                now = timezone.now()
                measurement_changes = {}
                for measurement, group, config, values, nonce in items:
                    before_record["groups"][group] = {
                        "source_id": getattr(record, config["source"] + "_id"),
                        **{field: _serializable(getattr(record, field)) for field in config["confirmed"]},
                    }
                    setattr(record, config["source"], measurement)
                    for field, value in zip(config["confirmed"], values):
                        setattr(record, field, value)
                    measurement_changes.setdefault(measurement.pk, (measurement, []))[1].append((group, nonce))
                record.confirmed_by, record.confirmed_at = actor, now
                record.confirmation_status = health_record_adoption_state(record)["confirmation_status"]
                record.save()
                after_record = {
                    "groups": {
                        group: {
                            "source_id": getattr(record, config["source"] + "_id"),
                            **{field: _serializable(getattr(record, field)) for field in config["confirmed"]},
                        }
                        for _measurement, group, config, _values, _nonce in items
                    },
                    "confirmation_status": record.confirmation_status,
                    "confirmed_by_id": actor.pk,
                    "confirmed_at": now.isoformat(),
                }
                group_nonces = [nonce for _measurement, _group, _config, _values, nonce in items]
                _history(entity=HEALTH_RECORD_ENTITY, record_id=record.pk, actor=actor,
                         operation=OperationHistory.OperationType.CONFIRM,
                         before=before_record, after=after_record,
                         nonce=group_nonces[0], nonces=group_nonces)
                for measurement, changes in measurement_changes.values():
                    if not measurement.adopted_history:
                        measurement.adopted_history = True
                        measurement.save(update_fields=("adopted_history", "updated_at"))
                        group, nonce = changes[0]
                        _history(entity=HEALTH_MEASUREMENT_ENTITY, record_id=measurement.pk, actor=actor,
                                 operation=OperationHistory.OperationType.CONFIRM,
                                 before={"adopted_history": False},
                                 after={"adopted_history": True, "health_record_id": measurement.health_record_id,
                                        "groups": [g for g, _ in changes]}, nonce=nonce,
                                 nonces=[n for _g, n in changes])
            return len(parsed)
    except (HealthRecord.DoesNotExist, HealthMeasurementRecord.DoesNotExist) as exc:
        raise HealthRecordOperationError("対象の健康記録または測定値がありません。") from exc
    except DatabaseError as exc:
        raise HealthRecordOperationError("一括確認履歴を含む保存に失敗しました。変更は取り消されました。") from exc


HEALTH_RECORD_OPERATION_SALT = "project-a.health-record-operation"
HEALTH_RECORD_OPERATION_MAX_AGE_SECONDS = 1800


def issue_health_record_operation_token(*, actor_id, health_record, measurement, operation):
    return signing.dumps({
        "actor_id": int(actor_id), "health_record_id": health_record.pk,
        "measurement_id": measurement.pk if measurement else None,
        "health_updated_at": health_record.updated_at.isoformat(),
        "measurement_updated_at": measurement.updated_at.isoformat() if measurement else None,
        "operation": operation, "nonce": uuid4().hex,
    }, salt=HEALTH_RECORD_OPERATION_SALT)


def _operation_payload(request, *, token, operation, health_record_id, measurement_id=None):
    try:
        payload = signing.loads(token, salt=HEALTH_RECORD_OPERATION_SALT,
                                max_age=HEALTH_RECORD_OPERATION_MAX_AGE_SECONDS)
        if (payload.get("actor_id") != int(request.user.pk)
                or payload.get("health_record_id") != int(health_record_id)
                or payload.get("measurement_id") != (int(measurement_id) if measurement_id else None)
                or payload.get("operation") != operation):
            raise signing.BadSignature("health operation token mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise HealthRecordOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def _require_operation_permission(request, operation):
    if not has_staff_permission(request, "HEALTH_RECORD", operation):
        raise HealthRecordOperationError("この健康記録操作を行う権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise HealthRecordOperationError("操作職員を確認できません。") from exc


def _lock_health_operation(request, payload, *, health_record_id, measurement_id=None, permission="edit"):
    if connection.vendor != "postgresql":
        raise HealthRecordOperationError("安全な健康記録操作に必要なDB機能を利用できません。")
    actor = _require_operation_permission(request, permission)
    _lock_publication_day_for_record(health_record_id)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_request_lock_key(payload["nonce"])])
    used = (OperationHistory.objects.filter(change_details__request_nonce=payload["nonce"]).exists()
            or OperationHistory.objects.filter(change_details__request_nonces__contains=[payload["nonce"]]).exists())
    if used:
        raise HealthRecordOperationError("この操作はすでに処理されています。")
    record = HealthRecord.objects.select_for_update().get(pk=health_record_id)
    measurement = None
    if measurement_id is not None:
        measurement = HealthMeasurementRecord.objects.select_for_update().get(pk=measurement_id)
        if measurement.health_record_id != record.pk:
            raise HealthRecordOperationError("別の健康記録に属する測定値は操作できません。")
    if (record.updated_at.isoformat() != payload.get("health_updated_at")
            or (measurement is not None and measurement.updated_at.isoformat() != payload.get("measurement_updated_at"))):
        raise HealthRecordOperationError("画面表示後に記録が変更されています。再読み込みして確認してください。")
    return actor, record, measurement


def _record_snapshot(record):
    fields = ("confirmed_temperature", "confirmed_systolic_blood_pressure", "confirmed_diastolic_blood_pressure",
              "confirmed_pulse", "confirmed_oxygen_saturation", "confirmed_temperature_source_id",
              "confirmed_blood_pressure_source_id", "confirmed_pulse_source_id",
              "confirmed_oxygen_saturation_source_id", "confirmation_status", "confirmed_by_id", "confirmed_at")
    return {name: _serializable(getattr(record, name)) for name in fields}


def _measurement_snapshot(measurement):
    fields = ("measured_at", "measured_by_id", *MEASUREMENT_FIELDS, "adopted_history")
    return {name: _serializable(getattr(measurement, name)) for name in fields}


def _save_health_record_audit(record, measurement, actor, *, operation, before_record, before_measurement,
                              reason, nonce, update_measurement=False, update_record=True):
    if update_measurement:
        measurement.save()
        _history(entity=HEALTH_MEASUREMENT_ENTITY, record_id=measurement.pk, actor=actor,
                 operation=OperationHistory.OperationType.UPDATE, before=before_measurement,
                 after={**_measurement_snapshot(measurement), "reason": reason}, nonce=nonce)
    if update_record:
        record.save()
        _history(entity=HEALTH_RECORD_ENTITY, record_id=record.pk, actor=actor,
                 operation=operation, before=before_record,
                 after={**_record_snapshot(record), "reason": reason}, nonce=nonce)


def correct_health_measurement(request, *, health_record_id, measurement_id, token, values, reason=""):
    payload = _operation_payload(request, token=token, operation="correct", health_record_id=health_record_id,
                                 measurement_id=measurement_id)
    try:
        with transaction.atomic():
            actor, record, measurement = _lock_health_operation(
                request, payload, health_record_id=health_record_id, measurement_id=measurement_id, permission="edit")
            source_refs = [name for name, config in ADOPTION_GROUPS.items()
                           if getattr(record, config["source"] + "_id") == measurement.pk]
            elevated = measurement.adopted_history or bool(source_refs)
            if elevated:
                if not has_staff_permission(request, "HEALTH_RECORD", "confirm"):
                    raise HealthRecordOperationError("採用履歴のある測定訂正には確認・確定権限が必要です。")
                if not reason.strip():
                    raise HealthRecordOperationError("採用履歴のある測定訂正には理由が必要です。")
            before_measurement, before_record = _measurement_snapshot(measurement), _record_snapshot(record)
            for field in MEASUREMENT_FIELDS:
                setattr(measurement, field, values.get(field))
            if source_refs:
                measurement.adopted_history = True
            if (measurement.systolic_blood_pressure is None) != (measurement.diastolic_blood_pressure is None):
                raise HealthRecordOperationError("血圧は収縮期・拡張期を一組で入力してください。")
            if not any(getattr(measurement, field) is not None for field in MEASUREMENT_FIELDS):
                raise HealthRecordOperationError("測定値を1項目以上入力してください。")
            for group in source_refs:
                config = ADOPTION_GROUPS[group]
                if not all(getattr(measurement, measured_field) is not None for measured_field in config["measured"]):
                    raise HealthRecordOperationError("採用中グループの値は空欄にできません。採用元解除または置換を行ってください。")
                for confirmed_field, measured_field in zip(config["confirmed"], config["measured"]):
                    setattr(record, confirmed_field, getattr(measurement, measured_field))
            if source_refs:
                record.confirmed_by = actor
                record.confirmed_at = timezone.now()
                record.confirmation_status = health_record_adoption_state(record)["confirmation_status"]
            _save_health_record_audit(record, measurement, actor, operation=OperationHistory.OperationType.CONFIRM
                                      if source_refs else OperationHistory.OperationType.UPDATE,
                                      before_record=before_record, before_measurement=before_measurement,
                                      reason=reason.strip(), nonce=payload["nonce"], update_measurement=True,
                                      update_record=bool(source_refs))
            return measurement
    except (HealthRecord.DoesNotExist, HealthMeasurementRecord.DoesNotExist) as exc:
        raise HealthRecordOperationError("対象の健康記録または測定値がありません。") from exc
    except DatabaseError as exc:
        raise HealthRecordOperationError("訂正と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def change_health_measurement_source(request, *, health_record_id, measurement_id, group, action, token,
                                     replacement_id=None, reason=""):
    payload = _operation_payload(request, token=token, operation=action, health_record_id=health_record_id,
                                 measurement_id=measurement_id)
    if group not in ADOPTION_GROUPS or action not in ("replace", "release"):
        raise HealthRecordOperationError("採用元操作の指定が不正です。")
    if action == "release" and not reason.strip():
        raise HealthRecordOperationError("採用元解除には理由が必要です。")
    try:
        with transaction.atomic():
            actor, record, current = _lock_health_operation(
                request, payload, health_record_id=health_record_id, measurement_id=measurement_id, permission="confirm")
            config = ADOPTION_GROUPS[group]
            if getattr(record, config["source"] + "_id") != current.pk:
                raise HealthRecordOperationError("画面表示後に採用元が変更されています。")
            replacement = None
            if action == "replace":
                replacement = HealthMeasurementRecord.objects.select_for_update().get(pk=replacement_id)
                if replacement.health_record_id != record.pk or not all(
                        getattr(replacement, field) is not None for field in config["measured"]):
                    raise HealthRecordOperationError("置換先は同一No.16配下で、対象測定値が必要です。")
            before_record = _record_snapshot(record)
            before_measurement = _measurement_snapshot(replacement) if replacement else None
            if action == "release":
                setattr(record, config["source"], None)
                for field in config["confirmed"]:
                    setattr(record, field, None)
            else:
                setattr(record, config["source"], replacement)
                for confirmed_field, measured_field in zip(config["confirmed"], config["measured"]):
                    setattr(record, confirmed_field, getattr(replacement, measured_field))
                if not replacement.adopted_history:
                    replacement.adopted_history = True
            record.confirmation_status = health_record_adoption_state(record)["confirmation_status"]
            if action == "replace":
                record.confirmed_by, record.confirmed_at = actor, timezone.now()
            if replacement is not None and not before_measurement["adopted_history"]:
                replacement.save(update_fields=("adopted_history", "updated_at"))
                _history(entity=HEALTH_MEASUREMENT_ENTITY, record_id=replacement.pk, actor=actor,
                         operation=OperationHistory.OperationType.CONFIRM, before=before_measurement,
                         after={**_measurement_snapshot(replacement), "group": group}, nonce=payload["nonce"])
            record.save()
            _history(entity=HEALTH_RECORD_ENTITY, record_id=record.pk, actor=actor,
                     operation=OperationHistory.OperationType.CONFIRM, before=before_record,
                     after={**_record_snapshot(record), "group": group, "action": action,
                            "replacement_id": replacement.pk if replacement else None,
                            "reason": reason.strip()}, nonce=payload["nonce"])
            return record
    except (HealthRecord.DoesNotExist, HealthMeasurementRecord.DoesNotExist) as exc:
        raise HealthRecordOperationError("対象の健康記録または測定値がありません。") from exc
    except DatabaseError as exc:
        raise HealthRecordOperationError("採用元と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def delete_health_measurement(request, *, health_record_id, measurement_id, token, reason):
    payload = _operation_payload(request, token=token, operation="delete_measurement", health_record_id=health_record_id,
                                 measurement_id=measurement_id)
    if not reason.strip():
        raise HealthRecordOperationError("削除理由が必要です。")
    try:
        with transaction.atomic():
            actor, record, measurement = _lock_health_operation(
                request, payload, health_record_id=health_record_id, measurement_id=measurement_id, permission="delete")
            notebook_state = require_notebook_delete_allowed(
                facility_user_id=record.facility_user_id,
                target_date=record.target_date,
                error_type=HealthRecordOperationError,
            )
            if any(getattr(record, config["source"] + "_id") == measurement.pk for config in ADOPTION_GROUPS.values()):
                raise HealthRecordOperationError("確定値の採用元として参照中の測定値は削除できません。先に置換または解除してください。")
            if measurement.adopted_history:
                raise HealthRecordOperationError("過去採用済み記録の関連影響を確認できないため削除を保留します。")
            before = _measurement_snapshot(measurement)
            OperationHistory.objects.create(
                target_entity=HEALTH_MEASUREMENT_ENTITY, target_record_id=str(measurement.pk),
                operation_type=OperationHistory.OperationType.DELETE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
                change_details={"before": before, "after": None, "reason": reason.strip(),
                                "notebook_state": notebook_state, "request_nonce": payload["nonce"]},
            )
            measurement.delete()
    except (HealthRecord.DoesNotExist, HealthMeasurementRecord.DoesNotExist) as exc:
        raise HealthRecordOperationError("対象の健康記録または測定値がありません。") from exc
    except DatabaseError as exc:
        raise HealthRecordOperationError("削除と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def delete_empty_health_record(request, *, health_record_id, token, reason):
    payload = _operation_payload(request, token=token, operation="delete_health_record", health_record_id=health_record_id)
    if not reason.strip():
        raise HealthRecordOperationError("削除理由が必要です。")
    try:
        with transaction.atomic():
            actor, record, _ = _lock_health_operation(
                request, payload, health_record_id=health_record_id, permission="delete")
            notebook_state = require_notebook_delete_allowed(
                facility_user_id=record.facility_user_id,
                target_date=record.target_date,
                error_type=HealthRecordOperationError,
            )
            if record.measurements.exists():
                raise HealthRecordOperationError("No.17測定記録が残るNo.16は削除できません。")
            if any(getattr(record, field) is not None for field in (
                    "confirmed_temperature", "confirmed_systolic_blood_pressure", "confirmed_diastolic_blood_pressure",
                    "confirmed_pulse", "confirmed_oxygen_saturation", "confirmed_temperature_source_id",
                    "confirmed_blood_pressure_source_id", "confirmed_pulse_source_id", "confirmed_oxygen_saturation_source_id")):
                raise HealthRecordOperationError("確定値または採用元が残るNo.16は削除できません。")
            if record.special_note or record.confirmation_comment:
                raise HealthRecordOperationError("関連情報を含むNo.16は削除できません。")
            if (record.confirmation_status != HealthRecord.ConfirmationStatus.UNCONFIRMED
                    or record.confirmed_by_id is not None or record.confirmed_at is not None
                    or record.special_note_publish_status != HealthRecord.PublishStatus.PRIVATE
                    or record.confirmation_comment_publish_status != HealthRecord.PublishStatus.PRIVATE):
                raise HealthRecordOperationError("確認・公開状態が初期状態でないNo.16は削除できません。")
            before = _record_snapshot(record)
            OperationHistory.objects.create(
                target_entity=HEALTH_RECORD_ENTITY, target_record_id=str(record.pk),
                operation_type=OperationHistory.OperationType.DELETE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
                change_details={"before": before, "after": None, "reason": reason.strip(),
                                "notebook_state": notebook_state, "request_nonce": payload["nonce"]},
            )
            record.delete()
    except HealthRecord.DoesNotExist as exc:
        raise HealthRecordOperationError("対象の健康記録がありません。") from exc
    except DatabaseError as exc:
        raise HealthRecordOperationError("削除と監査履歴の保存に失敗しました。変更は取り消されました。") from exc
