"""No.32 defaults for the approved A-4 daytime-record publication settings."""

from hashlib import sha256

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core.models import OperationHistory, SystemSetting, SystemUser
from core.services.staff_permissions import has_staff_permission


HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE = "HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"
HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE = "HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_STATUS"
BATH_RECORD_SPECIAL_NOTE_PUBLISH_CODE = "BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"
MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE = "MEAL_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"
WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE = "WATER_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"
ACTIVITY_OBSERVATION_PUBLISH_CODE = "ACTIVITY_OBSERVATION_PUBLISH_STATUS"
OTHER_RECORD_PUBLISH_CODE = "OTHER_RECORD_PUBLISH_STATUS"

PUBLICATION_STATUS_VALUES = frozenset(("公開", "非公開"))
PUBLICATION_SETTING_CATEGORY = "公開初期値"
PUBLICATION_SETTING_VALUE_TYPE = "区分"
PUBLICATION_DEFAULTS_FORM_FIELDS = {
    "health_special_note": HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    "health_confirmation_comment": HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
    "bath_special_note": BATH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    "meal_special_note": MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    "water_special_note": WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    "activity_observation": ACTIVITY_OBSERVATION_PUBLISH_CODE,
    "insight_other": OTHER_RECORD_PUBLISH_CODE,
}
PUBLICATION_DEFAULTS_DISPLAY_ROWS = (
    ("No.16 健康記録", "特記事項", "health_special_note", True),
    ("No.16 健康記録", "確認コメント", "health_confirmation_comment", True),
    ("No.18 入浴記録", "特記事項", "bath_special_note", True),
    ("No.18 入浴記録", "確認コメント", None, False),
    ("No.19 食事記録", "特記事項", "meal_special_note", True),
    ("No.20 水分記録", "特記事項", "water_special_note", True),
    ("No.22 活動観察記録", "公開状態", "activity_observation", True),
    ("No.23 その他記録（気づき）", "公開状態", "insight_other", True),
)
NEW_PUBLICATION_SETTING_SPECS = (
    {
        "setting_code": HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
        "setting_name": "健康記録確認コメント公開初期値",
        "description": "No.16確認コメントの新規作成時公開初期値（A-4管理）",
    },
    {
        "setting_code": WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
        "setting_name": "水分記録特記事項公開初期値",
        "description": "No.20特記事項の新規作成時公開初期値（A-4管理）",
    },
)
PUBLICATION_DEFAULTS_LOCK_ID = int.from_bytes(
    sha256(b"project-a.no32.record-publication-defaults").digest()[:8],
    "big",
    signed=True,
)


class PublicationDefaultsError(Exception):
    """A No.32 publication default cannot be read or changed safely."""


def _validate_setting(setting):
    if (not setting.is_active
            or setting.setting_category != PUBLICATION_SETTING_CATEGORY
            or setting.value_type not in {"区分", "選択"}
            or setting.setting_value not in PUBLICATION_STATUS_VALUES):
        raise PublicationDefaultsError(
            f"No.32設定 {setting.setting_code} が無効または不正です。設定値を確認してください。"
        )
    return setting


def read_publication_default(setting_code, *, for_update=False):
    """Read one active, valid publication default; never invent a fallback."""
    try:
        query = SystemSetting.objects
        if for_update:
            query = query.select_for_update()
        setting = query.get(setting_code=setting_code)
    except SystemSetting.DoesNotExist as exc:
        raise PublicationDefaultsError(
            f"No.32設定 {setting_code} が未登録です。初期登録手順を確認してください。"
        ) from exc
    except DatabaseError as exc:
        raise PublicationDefaultsError("No.32公開初期値を読み込めませんでした。") from exc
    return _validate_setting(setting).setting_value


def _load_all_settings(*, for_update=False):
    codes = tuple(PUBLICATION_DEFAULTS_FORM_FIELDS.values())
    query = SystemSetting.objects
    if for_update:
        query = query.select_for_update()
    rows = query.filter(setting_code__in=codes).order_by("setting_code")
    settings_by_code = {row.setting_code: _validate_setting(row) for row in rows}
    missing = [code for code in codes if code not in settings_by_code]
    if missing:
        raise PublicationDefaultsError(
            "No.32公開初期値が未登録です。初期登録手順を確認してください。"
        )
    return settings_by_code


def read_publication_defaults():
    """Return all seven editable No.32 values without filling missing rows."""
    try:
        settings = _load_all_settings()
    except DatabaseError as exc:
        raise PublicationDefaultsError("No.32公開初期値を読み込めませんでした。") from exc
    return {
        field: settings[code].setting_value
        for field, code in PUBLICATION_DEFAULTS_FORM_FIELDS.items()
    }


def requires_ai_reference_confirmation(before, after):
    return any(before.get(field) == "非公開" and after.get(field) == "公開"
               for field in PUBLICATION_DEFAULTS_FORM_FIELDS)


def _history_snapshot(setting):
    return {
        "setting_code": setting.setting_code,
        "setting_name": setting.setting_name,
        "setting_category": setting.setting_category,
        "setting_value": setting.setting_value,
        "value_type": setting.value_type,
        "unit": setting.unit,
        "display_order": setting.display_order,
        "description": setting.description,
        "is_active": setting.is_active,
    }


def save_publication_defaults(request, *, expected_values, values, confirm_ai_reference=False):
    """Update changed No.32 rows and one No.29 event per row atomically."""
    if not has_staff_permission(request, "NOTEBOOK_SYSTEM_SETTING", "manage"):
        raise PublicationDefaultsError("連絡帳・公開設定を変更する権限がありません。")
    if connection.vendor != "postgresql":
        raise PublicationDefaultsError("公開初期値の同時更新を安全に確定できません。")
    expected_fields = set(PUBLICATION_DEFAULTS_FORM_FIELDS)
    if (not isinstance(expected_values, dict) or set(expected_values) != expected_fields
            or not isinstance(values, dict) or set(values) != expected_fields
            or any(value not in PUBLICATION_STATUS_VALUES for value in values.values())):
        raise PublicationDefaultsError("公開初期値の入力を確認してください。")
    if requires_ai_reference_confirmation(expected_values, values) and not confirm_ai_reference:
        raise PublicationDefaultsError("公開への変更に伴うAI連絡帳の参照可能性を確認してください。")
    try:
        actor = SystemUser.objects.get(
            pk=request.user.pk,
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
    except (AttributeError, SystemUser.DoesNotExist) as exc:
        raise PublicationDefaultsError("設定変更者を確認できません。") from exc

    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [PUBLICATION_DEFAULTS_LOCK_ID])
            settings = _load_all_settings(for_update=True)
            current = {
                field: settings[code].setting_value
                for field, code in PUBLICATION_DEFAULTS_FORM_FIELDS.items()
            }
            if current != expected_values:
                raise PublicationDefaultsError("確認後に設定値が変更されています。画面を再読み込みして確認してください。")

            changed_fields = [field for field in PUBLICATION_DEFAULTS_FORM_FIELDS
                              if current[field] != values[field]]
            for field in changed_fields:
                setting = settings[PUBLICATION_DEFAULTS_FORM_FIELDS[field]]
                before = _history_snapshot(setting)
                setting.setting_value = values[field]
                setting.save(update_fields=("setting_value",))
                OperationHistory.objects.create(
                    target_entity="No.32",
                    target_record_id=str(setting.pk),
                    operation_type=OperationHistory.OperationType.UPDATE,
                    actor_type=OperationHistory.ActorType.SYSTEM_USER,
                    actor=actor,
                    operated_at=timezone.now(),
                    change_details={"before": before, "after": _history_snapshot(setting)},
                )
            return {"changed": len(changed_fields), "values": dict(values)}
    except PublicationDefaultsError:
        raise
    except DatabaseError as exc:
        raise PublicationDefaultsError("No.32設定とNo.29履歴を一体保存できませんでした。変更は取り消されました。") from exc


def initialize_missing_publication_defaults():
    """Explicitly create only the two newly approved defaults with No.29 history."""
    if connection.vendor != "postgresql":
        raise PublicationDefaultsError("公開初期値の初期登録にはPostgreSQLが必要です。")
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [PUBLICATION_DEFAULTS_LOCK_ID])

            codes = [spec["setting_code"] for spec in NEW_PUBLICATION_SETTING_SPECS]
            existing = {
                row.setting_code: row
                for row in SystemSetting.objects.select_for_update().filter(setting_code__in=codes)
            }
            for spec in NEW_PUBLICATION_SETTING_SPECS:
                setting = existing.get(spec["setting_code"])
                if setting is None:
                    continue
                _validate_setting(setting)

            created = 0
            for spec in NEW_PUBLICATION_SETTING_SPECS:
                if spec["setting_code"] in existing:
                    continue
                setting = SystemSetting.objects.create(
                    setting_code=spec["setting_code"],
                    setting_name=spec["setting_name"],
                    setting_category=PUBLICATION_SETTING_CATEGORY,
                    setting_value="非公開",
                    value_type=PUBLICATION_SETTING_VALUE_TYPE,
                    unit="",
                    display_order=None,
                    description=spec["description"],
                    is_active=True,
                )
                OperationHistory.objects.create(
                    target_entity="No.32",
                    target_record_id=str(setting.pk),
                    operation_type=OperationHistory.OperationType.CREATE,
                    actor_type=OperationHistory.ActorType.SYSTEM,
                    actor=None,
                    operated_at=timezone.now(),
                    change_details={"before": None, "after": _history_snapshot(setting),
                                    "initializer": "initialize_publication_defaults"},
                )
                created += 1
            return {"created": created, "existing": len(existing)}
    except PublicationDefaultsError:
        raise
    except DatabaseError as exc:
        raise PublicationDefaultsError("No.32初期設定とNo.29履歴を一体登録できませんでした。変更は取り消されました。") from exc
