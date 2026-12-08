"""Transactional No.35 bath-slot generation and No.32 settings updates."""

import hashlib
import json
from datetime import datetime, time, timedelta
from uuid import uuid4

from django.core import signing
from django.db import connection, transaction
from django.utils import timezone

from core.models import BathSlot, OperationHistory, SystemSetting, SystemUser
from core.services.staff_permissions import has_staff_permission


SETTING_FIELDS = {
    "overall_start": ("BATH_SLOT_OVERALL_START", "入浴全体開始時刻", "時刻"),
    "overall_end": ("BATH_SLOT_OVERALL_END", "入浴全体終了時刻", "時刻"),
    "break_enabled": ("BATH_SLOT_BREAK_ENABLED", "入浴昼休憩有無", "真偽値"),
    "break_start": ("BATH_SLOT_BREAK_START", "入浴昼休憩開始時刻", "時刻"),
    "break_end": ("BATH_SLOT_BREAK_END", "入浴昼休憩終了時刻", "時刻"),
    "standard_minutes": ("BATH_SLOT_STANDARD_MINUTES", "標準入浴時間", "整数"),
}
LOCK_ID = 0x50524A4100000035
TOKEN_SALT = "project-a.bath-slot-preview"
TOKEN_MAX_AGE_SECONDS = 1800


class BathSlotOperationError(Exception):
    """A No.35 operation could not safely be completed."""


def _actor(request, operation):
    if not has_staff_permission(request, "BATH_SLOT_SETTING", operation):
        raise BathSlotOperationError("入浴枠設定の操作権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise BathSlotOperationError("操作者を確認できません。") from exc


def _time_string(value, label):
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if not isinstance(value, str):
        raise BathSlotOperationError(f"{label}を入力してください。")
    try:
        parsed = datetime.strptime(value, "%H:%M").time()
    except ValueError as exc:
        raise BathSlotOperationError(f"{label}は時刻で入力してください。") from exc
    if parsed.strftime("%H:%M") != value:
        raise BathSlotOperationError(f"{label}は時刻で入力してください。")
    return parsed.strftime("%H:%M")


def normalize_values(values):
    try:
        start = _time_string(values.get("overall_start"), "全体開始時刻")
        end = _time_string(values.get("overall_end"), "全体終了時刻")
        raw_break = values.get("break_enabled")
        if isinstance(raw_break, bool):
            break_enabled = raw_break
        elif raw_break in ("on", "true", "True", "1"):
            break_enabled = True
        elif raw_break in (None, "", "off", "false", "False", "0"):
            break_enabled = False
        else:
            raise BathSlotOperationError("昼休憩の有無を確認してください。")
        raw_minutes = values.get("standard_minutes")
        if isinstance(raw_minutes, bool) or not str(raw_minutes).isdigit():
            raise BathSlotOperationError("標準入浴時間は正の整数で入力してください。")
        minutes = int(raw_minutes)
        if minutes <= 0:
            raise BathSlotOperationError("標準入浴時間は正の整数で入力してください。")
        if break_enabled:
            break_start = _time_string(values.get("break_start"), "昼休憩開始時刻")
            break_end = _time_string(values.get("break_end"), "昼休憩終了時刻")
        else:
            # Disabled break values are deliberately ignored and stored empty.
            break_start = ""
            break_end = ""
    except AttributeError as exc:
        raise BathSlotOperationError("入浴枠設定の入力を確認してください。") from exc

    start_time = datetime.strptime(start, "%H:%M").time()
    end_time = datetime.strptime(end, "%H:%M").time()
    if start_time >= end_time:
        raise BathSlotOperationError("全体開始時刻は全体終了時刻より前にしてください。")
    segments = [(start_time, end_time, BathSlot.SlotType.NONE)]
    if break_enabled:
        break_start_time = datetime.strptime(break_start, "%H:%M").time()
        break_end_time = datetime.strptime(break_end, "%H:%M").time()
        if not start_time < break_start_time < break_end_time < end_time:
            raise BathSlotOperationError("昼休憩は全体時間内に、開始より後の終了時刻を設定してください。")
        segments = [
            (start_time, break_start_time, BathSlot.SlotType.AM),
            (break_end_time, end_time, BathSlot.SlotType.PM),
        ]
    slots = []
    for segment_start, segment_end, slot_type in segments:
        cursor = datetime.combine(datetime.min.date(), segment_start)
        segment_limit = datetime.combine(datetime.min.date(), segment_end)
        delta = timedelta(minutes=minutes)
        while cursor + delta <= segment_limit:
            slots.append({"slot_number": len(slots) + 1, "start_time": cursor.time(),
                          "end_time": (cursor + delta).time(), "slot_type": slot_type})
            cursor += delta
    if not slots:
        raise BathSlotOperationError("完全な入浴枠を1件以上生成できる条件を入力してください。")
    return {
        "overall_start": start, "overall_end": end, "break_enabled": break_enabled,
        "break_start": break_start, "break_end": break_end, "standard_minutes": minutes,
    }, slots


def _settings_snapshot():
    codes = [definition[0] for definition in SETTING_FIELDS.values()]
    rows = list(SystemSetting.objects.filter(setting_code__in=codes).order_by("setting_code"))
    return [
        {"code": row.setting_code, "value": row.setting_value, "active": row.is_active,
         "name": row.setting_name, "category": row.setting_category, "type": row.value_type, "unit": row.unit}
        for row in rows
    ]


def _snapshot_digest():
    slots = list(BathSlot.objects.filter(is_active=True).order_by("setting_version_id", "slot_number", "pk"))
    payload = {
        "settings": _settings_snapshot(),
        "slots": [{"id": row.pk, "version": str(row.setting_version_id), "number": row.slot_number,
                   "start": row.start_time.isoformat(), "end": row.end_time.isoformat(),
                   "type": row.slot_type, "updated": row.updated_at.isoformat() if row.updated_at else None}
                  for row in slots],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def current_values():
    rows = {row.setting_code: row for row in SystemSetting.objects.filter(
        setting_code__in=[definition[0] for definition in SETTING_FIELDS.values()], is_active=True
    )}
    if not rows:
        return {}
    if len(rows) != len(SETTING_FIELDS):
        return {}
    try:
        return {
            "overall_start": rows[SETTING_FIELDS["overall_start"][0]].setting_value,
            "overall_end": rows[SETTING_FIELDS["overall_end"][0]].setting_value,
            "break_enabled": rows[SETTING_FIELDS["break_enabled"][0]].setting_value == "true",
            "break_start": rows[SETTING_FIELDS["break_start"][0]].setting_value,
            "break_end": rows[SETTING_FIELDS["break_end"][0]].setting_value,
            "standard_minutes": rows[SETTING_FIELDS["standard_minutes"][0]].setting_value,
        }
    except (KeyError, AttributeError):
        return {}


def active_slots():
    return BathSlot.objects.filter(is_active=True).order_by("slot_number", "pk")


def create_preview_token(*, actor_id, values):
    normalized, slots = normalize_values(values)
    return normalized, slots, signing.dumps({
        "actor_id": int(actor_id), "values": normalized, "snapshot": _snapshot_digest(), "nonce": uuid4().hex,
    }, salt=TOKEN_SALT)


def _decode_preview(token, actor_id, normalized):
    try:
        payload = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE_SECONDS)
        if payload.get("actor_id") != int(actor_id) or payload.get("values") != normalized:
            raise signing.BadSignature("preview mismatch")
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise BathSlotOperationError("プレビューが古いか、入力内容が一致しません。再確認してください。") from exc


def confirm_settings(request, values, preview_token):
    normalized, slots = normalize_values(values)
    try:
        payload = _decode_preview(preview_token, request.user.pk, normalized)
        if connection.vendor != "postgresql":
            raise BathSlotOperationError("入浴枠設定の排他制御を利用できません。")
        with transaction.atomic():
            actor = _actor(request, "manage")
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK_ID])
            setting_codes = [definition[0] for definition in SETTING_FIELDS.values()]
            locked_rows = list(SystemSetting.objects.select_for_update().filter(setting_code__in=setting_codes))
            list(BathSlot.objects.select_for_update().filter(is_active=True).order_by("pk"))
            if payload["snapshot"] != _snapshot_digest():
                raise BathSlotOperationError("プレビュー後に設定が変更されました。最新内容を再確認してください。")
            if active_slots().exists():
                saved_values = current_values()
                if not saved_values:
                    raise BathSlotOperationError(
                        "現在の入浴枠設定を比較できないため、変更を中止しました。"
                    )
                try:
                    normalized_saved_values, _saved_slots = normalize_values(saved_values)
                except BathSlotOperationError as exc:
                    raise BathSlotOperationError(
                        "現在の入浴枠設定を比較できないため、変更を中止しました。"
                    ) from exc
                if normalized_saved_values == normalized:
                    raise BathSlotOperationError("現在の設定と同じ内容です。変更はありません。")
            active = list(BathSlot.objects.filter(is_active=True).order_by("setting_version_id", "slot_number"))
            versions = {row.setting_version_id for row in active}
            if len(versions) > 1:
                raise BathSlotOperationError("有効な入浴枠設定版が複数あるため、変更を中止しました。")

            before_settings = {
                row.setting_code: {"setting_value": row.setting_value, "is_active": row.is_active}
                for row in locked_rows
            }
            for field, (code, name, value_type) in SETTING_FIELDS.items():
                value = str(normalized[field]).lower() if field == "break_enabled" else str(normalized[field])
                row = next((item for item in locked_rows if item.setting_code == code), None)
                if row is None:
                    row = SystemSetting.objects.create(
                        setting_code=code, setting_name=name, setting_category="入浴枠設定",
                        setting_value=value, value_type=value_type, unit="分" if field == "standard_minutes" else "",
                        is_active=True,
                    )
                    operation = OperationHistory.OperationType.CREATE
                    before = None
                else:
                    operation = OperationHistory.OperationType.UPDATE
                    before = {"setting_code": code, "setting_value": row.setting_value, "is_active": row.is_active}
                    row.setting_name, row.setting_category = name, "入浴枠設定"
                    row.setting_value, row.value_type = value, value_type
                    row.unit, row.is_active = ("分" if field == "standard_minutes" else ""), True
                    row.save(update_fields=("setting_name", "setting_category", "setting_value", "value_type", "unit", "is_active"))
                OperationHistory.objects.create(
                    target_entity="No.32", target_record_id=str(row.pk), operation_type=operation,
                    actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
                    change_details={"before": before, "after": {"setting_code": code, "setting_value": value,
                                    "is_active": True}, "setting_version_id": None},
                )

            version_id = uuid4()
            new_rows = []
            for slot in slots:
                row = BathSlot.objects.create(setting_version_id=version_id, is_active=True, **slot)
                new_rows.append(row)
                OperationHistory.objects.create(
                    target_entity="No.35", target_record_id=str(row.pk),
                    operation_type=OperationHistory.OperationType.CREATE,
                    actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
                    change_details={"before": None, "after": {"setting_version_id": str(version_id),
                                    "slot_number": row.slot_number, "start_time": row.start_time.isoformat(),
                                    "end_time": row.end_time.isoformat(), "slot_type": row.slot_type,
                                    "is_active": True}},
                )
            if active:
                for old in active:
                    before = {"setting_version_id": str(old.setting_version_id), "slot_number": old.slot_number,
                              "start_time": old.start_time.isoformat(), "end_time": old.end_time.isoformat(),
                              "slot_type": old.slot_type, "is_active": old.is_active}
                    old.is_active = False
                    old.save(update_fields=("is_active", "updated_at"))
                    OperationHistory.objects.create(
                        target_entity="No.35", target_record_id=str(old.pk),
                        operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor, operated_at=timezone.now(),
                        change_details={"before": before, "after": {**before, "is_active": False}},
                    )
            return {"setting_version_id": version_id, "slots": new_rows,
                    "before_settings": before_settings}
    except BathSlotOperationError:
        raise

