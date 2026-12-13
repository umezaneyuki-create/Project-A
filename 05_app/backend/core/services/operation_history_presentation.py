"""Display-only helpers for the read-only No.29 history screen."""

import json

from core.models import OperationHistory, SystemLog, SystemUser
from core.services.operation_history_reader import ENTITY_MODEL


ENTITY_PRESENTATION_MODELS = {
    **ENTITY_MODEL,
    "No.1": SystemUser,
    "No.29": OperationHistory,
    "No.30": SystemLog,
}

ENTITY_LABEL_OVERRIDES = {
    "No.29": "変更・操作履歴",
    "No.30": "システムログ",
}


def entity_display_name(entity):
    """Return a known Japanese model name with its stored entity number."""
    model = ENTITY_PRESENTATION_MODELS.get(entity)
    if model is None:
        return entity
    name = ENTITY_LABEL_OVERRIDES.get(entity, str(model._meta.verbose_name))
    return f"{entity} {name}"


ENTITY_DISPLAY_CHOICES = tuple(
    (f"No.{number}", entity_display_name(f"No.{number}"))
    for number in range(1, 41)
)


def _field_labels(entity):
    model = ENTITY_PRESENTATION_MODELS.get(entity)
    if model is None:
        return {}
    labels = {}
    for field in model._meta.get_fields():
        if not getattr(field, "concrete", False):
            continue
        label = str(field.verbose_name)
        labels[field.name] = label
        attname = getattr(field, "attname", field.name)
        if attname != field.name:
            labels[attname] = f"{label}ID"
    return labels


def _label(key, labels):
    return labels.get(str(key), str(key))


def _display_value(value):
    if value is None:
        return "null（JSON null）"
    if value == "":
        return "空欄（空文字列）"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    if isinstance(value, (bool, int, float)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _snapshot_rows(snapshot, labels):
    if not isinstance(snapshot, dict):
        return None
    return [
        {"label": _label(key, labels), "value": _display_value(value)}
        for key, value in snapshot.items()
    ]


def build_change_presentation(entity, operation_type, details):
    """Format only recognized persisted snapshot shapes; unknown shapes fall back to JSON."""
    if not isinstance(details, dict):
        return None

    labels = _field_labels(entity)
    before_exists = "before" in details
    after_exists = "after" in details
    before = details.get("before")
    after = details.get("after")
    extras = [
        {"label": _label(key, labels), "value": _display_value(value)}
        for key, value in details.items()
        if key not in {"before", "after"}
    ]

    if operation_type == OperationHistory.OperationType.CREATE and isinstance(after, dict):
        mode = "snapshot"
        heading = "保存された登録内容"
        rows = _snapshot_rows(after, labels)
    elif operation_type == OperationHistory.OperationType.DELETE and isinstance(before, dict):
        mode = "snapshot"
        heading = "削除前に保存されていた内容"
        rows = _snapshot_rows(before, labels)
    elif before_exists and after_exists and isinstance(before, dict) and isinstance(after, dict):
        mode = "comparison"
        heading = "保存された変更前・変更後"
        rows = [
            {
                "label": _label(key, labels),
                "before": _display_value(before[key]) if key in before else "記録なし（キーなし）",
                "after": _display_value(after[key]) if key in after else "記録なし（キーなし）",
            }
            for key in dict.fromkeys((*before.keys(), *after.keys()))
        ]
    else:
        return None

    if rows is None:
        return None
    return {"mode": mode, "heading": heading, "rows": rows, "extras": extras}
