"""Append-only exception corrections for already published No.26 notebooks."""

from copy import deepcopy
from datetime import date

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core.models import (BathRecord, FacilityUser, MealRecord, Notebook, NotebookPhotoRelation,
                         OperationHistory, Photo, PhotoFacilityUserRelation, SystemUser)
from core.services.notebooks import (
    NotebookOperationError, _notebook_snapshot,
    get_published_display, lock_notebook_publication_day,
)
from core.services.staff_permissions import has_staff_permission
from core.services.photos import create_photo, issue_photo_create_token, PhotoOperationError


class NotebookCorrectionError(Exception):
    """A published notebook correction cannot safely be committed."""


CORRECTION_SOURCE = "共通公開済み連絡帳訂正"
NOTEBOOK_FIELDS = {
    "body", "confirmed_temperature", "confirmed_systolic_blood_pressure",
    "confirmed_diastolic_blood_pressure", "confirmed_pulse", "confirmed_oxygen_saturation",
}
FIELD_PERMISSIONS = {
    "health_notes": (("HEALTH_RECORD", "edit"), ("HEALTH_RECORD", "confirm"),
                     ("HEALTH_RECORD", "publish")),
    "bath": (("BATH_RECORD", "edit"), ("BATH_RECORD", "confirm"), ("BATH_RECORD", "publish")),
    "meals": (("MEAL_RECORD", "edit"), ("MEAL_RECORD", "confirm"), ("MEAL_RECORD", "publish")),
    "water": (("WATER_RECORD", "edit"), ("WATER_RECORD", "confirm"), ("WATER_RECORD", "publish")),
    "observations": (("ACTIVITY_OBSERVATION", "edit"), ("ACTIVITY_OBSERVATION", "publish")),
    "insights": (("OTHER_RECORD", "edit"), ("OTHER_RECORD", "confirm"), ("OTHER_RECORD", "publish")),
}
DISPLAY_LEAVES = {
    "health_notes": {"text"}, "bath": {"implementation_status", "not_performed_reason", "skin_status", "text"},
    "meals": {"menu_content", "main_portion", "side_portion", "text"},
    "water": {"estimated_ml", "text"}, "observations": {"content"}, "insights": {"content"},
}


def _actor(request):
    try:
        return SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF,
                                      account_status=SystemUser.AccountStatus.ENABLED,
                                      credential_status=SystemUser.CredentialStatus.REGULAR)
    except SystemUser.DoesNotExist as exc:
        raise NotebookCorrectionError("操作職員を確認できません。") from exc


def _require(request, category):
    required = {
        "notebook": (("NOTEBOOK_MANAGE", "edit"), ("NOTEBOOK_MANAGE", "publish")),
        "vitals": (("NOTEBOOK_MANAGE", "confirm"), ("NOTEBOOK_MANAGE", "publish")),
        "photo": (("PHOTO_PUBLISH", "publish"),),
    }.get(category)
    if required is None:
        required = (*FIELD_PERMISSIONS[category], ("NOTEBOOK_MANAGE", "publish"))
    if not all(has_staff_permission(request, business, operation)
               for business, operation in required):
        raise NotebookCorrectionError("訂正対象に必要な操作権限がありません。")


def _event_rows(notebook):
    return list(OperationHistory.objects.filter(
        target_entity="No.26", target_record_id=str(notebook.pk),
        operation_type=OperationHistory.OperationType.UPDATE,
        change_details__source=CORRECTION_SOURCE,
    ).order_by("pk"))


def _apply_path(payload, path, new_value):
    parts = path.split(".")
    if len(parts) < 2 or parts[0] not in FIELD_PERMISSIONS:
        raise NotebookCorrectionError("訂正対象を確認できません。")
    if parts[-1] not in DISPLAY_LEAVES[parts[0]]:
        raise NotebookCorrectionError("選択した公開項目は訂正できません。")
    parent = payload
    for part in parts[:-1]:
        if isinstance(parent, list):
            try:
                parent = parent[int(part)]
            except (ValueError, IndexError) as exc:
                raise NotebookCorrectionError("訂正対象が公開情報と一致しません。") from exc
        elif isinstance(parent, dict) and part in parent:
            parent = parent[part]
        else:
            raise NotebookCorrectionError("訂正対象が公開情報と一致しません。")
    leaf = parts[-1]
    if not isinstance(parent, dict) or leaf not in parent:
        raise NotebookCorrectionError("訂正対象が公開情報と一致しません。")
    old_value = parent[leaf]
    if isinstance(old_value, bool) or not isinstance(old_value, (str, int, float, type(None))):
        raise NotebookCorrectionError("選択した項目は訂正対象にできません。")
    if isinstance(old_value, str):
        new_value = str(new_value).strip()
        if not new_value:
            raise NotebookCorrectionError("訂正後の内容を入力してください。")
        if parts[0] == "bath" and parts[-1] == "implementation_status" and new_value not in BathRecord.ImplementationStatus.values:
            raise NotebookCorrectionError("入浴状態を確認してください。")
        if parts[0] == "bath" and parts[-1] == "skin_status" and new_value not in BathRecord.SkinStatus.values:
            raise NotebookCorrectionError("皮膚状態を確認してください。")
        if parts[0] == "meals" and parts[-1] in {"main_portion", "side_portion"} and new_value not in MealRecord.Portion.values:
            raise NotebookCorrectionError("摂取量を確認してください。")
    elif isinstance(old_value, int):
        try:
            new_value = int(new_value)
        except (TypeError, ValueError) as exc:
            raise NotebookCorrectionError("数値の訂正内容を確認してください。") from exc
        if new_value < 0:
            raise NotebookCorrectionError("負の値は指定できません。")
    elif isinstance(old_value, float):
        try:
            new_value = float(new_value)
        except (TypeError, ValueError) as exc:
            raise NotebookCorrectionError("数値の訂正内容を確認してください。") from exc
    parent[leaf] = new_value
    return old_value, new_value


def correction_status(notebook):
    rows = _event_rows(notebook)
    return {"corrected": bool(rows), "latest_at": rows[-1].operated_at if rows else None,
            "latest_id": rows[-1].pk if rows else 0}


def correction_targets(notebook, allowed_roots=None):
    """Return editable scalar paths present in the immutable published payload."""
    try:
        payload = get_corrected_display(notebook)
    except NotebookCorrectionError:
        return []
    targets = []
    def walk(value, prefix):
        if isinstance(value, dict):
            for key, child in value.items():
                path = f"{prefix}.{key}" if prefix else key
                if (prefix.split(".", 1)[0] in FIELD_PERMISSIONS
                        and key in DISPLAY_LEAVES[prefix.split(".", 1)[0]]
                        and isinstance(child, (str, int, float))):
                    targets.append((path, path))
                else:
                    walk(child, path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{prefix}.{index}")
    walk(payload, "")
    if allowed_roots is not None:
        targets = [item for item in targets if item[0].split(".", 1)[0] in allowed_roots]
    return targets


def get_corrected_display(notebook):
    """Fold valid append-only No.29 patches over DEC-159's immutable original payload."""
    try:
        result = deepcopy(get_published_display(notebook))
    except NotebookOperationError as exc:
        raise NotebookCorrectionError(str(exc)) from exc
    for row in _event_rows(notebook):
        details = row.change_details or {}
        if (details.get("facility_user_id") != notebook.facility_user_id
                or details.get("target_date") != notebook.target_date.isoformat()
                or not (details.get("reason") or "").strip()
                or row.actor_type != OperationHistory.ActorType.SYSTEM_USER or row.actor_id is None):
            raise NotebookCorrectionError("訂正履歴の対象・理由・操作者が一致しないため表示を停止しました。")
        patch = details.get("display_patch")
        if details.get("photo_action") == "release":
            photo_data = details.get("photo_before") or {}
            relation_id = photo_data.get("relation_id")
            if relation_id is None:
                relation_id = int(details.get("display_patch", {}).get("path", "photos.0").split(".")[-1])
            matches = [item for item in result.get("photos", []) if item.get("relation_id") == int(relation_id)]
            if len(matches) != 1:
                raise NotebookCorrectionError("写真訂正履歴が公開情報と一致しません。")
            result["photos"] = [item for item in result["photos"]
                                if item.get("relation_id") != int(relation_id)]
            continue
        if details.get("photo_action") == "replace":
            old_relation_id = details.get("old_relation_id")
            new_display = details.get("new_display")
            matches = [item for item in result.get("photos", [])
                       if item.get("relation_id") == old_relation_id]
            if len(matches) != 1 or not isinstance(new_display, dict):
                raise NotebookCorrectionError("写真差替え履歴が公開情報と一致しません。")
            result["photos"] = [item for item in result["photos"]
                                if item.get("relation_id") != old_relation_id]
            result["photos"].append(new_display)
            continue
        if patch is None:
            if not isinstance(details.get("before"), dict) or not isinstance(details.get("after"), dict):
                raise NotebookCorrectionError("訂正履歴が破損しているため表示を停止しました。")
            continue
        if not isinstance(patch, dict) or not isinstance(patch.get("path"), str):
            raise NotebookCorrectionError("訂正履歴が破損しているため表示を停止しました。")
        before, after = deepcopy(result), deepcopy(result)
        try:
            old_value, new_value = _apply_path(after, patch["path"], patch.get("value"))
        except NotebookCorrectionError as exc:
            raise NotebookCorrectionError("訂正履歴の対象が公開情報と一致しません。") from exc
        if old_value != patch.get("before") or new_value != patch.get("after"):
            raise NotebookCorrectionError("訂正履歴の前後値が一致しないため表示を停止しました。")
        result = after
    return result


def correct_published_notebook(request, *, notebook_id, reason, expected_updated_at,
                               expected_value, expected_correction_id=0, field_values=None, display_path=None,
                               display_value=None):
    reason = (reason or "").strip()
    if not reason:
        raise NotebookCorrectionError("訂正理由を入力してください。")
    if not request.POST.get("confirm_correction"):
        raise NotebookCorrectionError("訂正内容を確認し、明示的に確定してください。")
    field_values = field_values or {}
    unknown = set(field_values) - NOTEBOOK_FIELDS
    if unknown or (not field_values and display_path is None):
        raise NotebookCorrectionError("訂正対象を確認できません。")
    categories = {"notebook" if key == "body" else "vitals" for key in field_values}
    if display_path is not None:
        root = display_path.split(".", 1)[0]
        categories.add(root)
    for category in categories:
        _require(request, category)
    actor = _actor(request)
    try:
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            lock_notebook_publication_day(notebook.target_date)
            if notebook.notebook_status != Notebook.Status.PUBLISHED:
                raise NotebookCorrectionError("公開済み連絡帳だけを訂正できます。")
            if notebook.updated_at.isoformat() != expected_updated_at:
                raise NotebookCorrectionError("連絡帳が更新されています。再読み込みして確認してください。")
            if correction_status(notebook)["latest_id"] != expected_correction_id:
                raise NotebookCorrectionError("別の公開済み訂正が完了しています。再読み込みして確認してください。")
            before = _notebook_snapshot(notebook)
            if before != expected_value:
                raise NotebookCorrectionError("訂正前の内容が一致しません。再読み込みしてください。")
            payload_after = get_corrected_display(notebook)
            display_before = display_after = None
            if display_path is not None:
                display_before, display_after = _apply_path(payload_after, display_path, display_value)
                if display_before == display_after:
                    raise NotebookCorrectionError("訂正内容に変更がありません。")
            changed = {}
            for field, value in field_values.items():
                old = getattr(notebook, field)
                if field.startswith("confirmed_") and value in (None, ""):
                    parsed = None
                elif field == "confirmed_temperature":
                    from decimal import Decimal, InvalidOperation
                    try:
                        parsed = Decimal(value)
                    except (InvalidOperation, TypeError) as exc:
                        raise NotebookCorrectionError("体温を確認してください。") from exc
                elif field == "body":
                    parsed = str(value).strip()
                    if not parsed:
                        raise NotebookCorrectionError("本文を入力してください。")
                else:
                    try:
                        parsed = int(value) if value not in (None, "") else None
                    except (TypeError, ValueError) as exc:
                        raise NotebookCorrectionError("バイタル値を確認してください。") from exc
                if old != parsed:
                    changed[field] = {"before": str(old) if old is not None else None,
                                      "after": str(parsed) if parsed is not None else None}
                    setattr(notebook, field, parsed)
            if not changed and display_path is None:
                raise NotebookCorrectionError("訂正内容に変更がありません。")
            if display_path is not None and display_before == display_after and not changed:
                raise NotebookCorrectionError("訂正内容に変更がありません。")
            if (notebook.confirmed_systolic_blood_pressure is None) != (
                    notebook.confirmed_diastolic_blood_pressure is None):
                raise NotebookCorrectionError("血圧は収縮期・拡張期を一緒に訂正してください。")
            notebook.save()
            after = _notebook_snapshot(notebook)
            details = {
                "source": CORRECTION_SOURCE,
                "facility_user_id": notebook.facility_user_id,
                "target_date": notebook.target_date.isoformat(),
                "notebook_status": {"before": before["notebook_status"],
                                    "after": after["notebook_status"]},
                "reason": reason,
                "before": {key: value["before"] for key, value in changed.items()},
                "after": {key: value["after"] for key, value in changed.items()},
                "display_patch": ({"path": display_path, "before": display_before,
                                   "after": display_after, "value": display_value}
                                  if display_path is not None else None),
            }
            OperationHistory.objects.create(
                target_entity="No.26", target_record_id=str(notebook.pk),
                operation_type=OperationHistory.OperationType.UPDATE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
                operated_at=timezone.now(), change_details=details)
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookCorrectionError("連絡帳がありません。") from exc
    except (DatabaseError, IntegrityError) as exc:
        raise NotebookCorrectionError("訂正を保存できませんでした。変更は確定していません。") from exc


def release_published_photo(request, *, notebook_id, relation_id, reason, confirm_correction):
    reason = (reason or "").strip()
    if not reason:
        raise NotebookCorrectionError("訂正理由を入力してください。")
    if not confirm_correction:
        raise NotebookCorrectionError("公開解除を確認してから確定してください。")
    _require(request, "photo")
    actor = _actor(request)
    try:
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            lock_notebook_publication_day(notebook.target_date)
            if notebook.notebook_status != Notebook.Status.PUBLISHED:
                raise NotebookCorrectionError("公開済み連絡帳だけを訂正できます。")
            original = get_corrected_display(notebook)
            relation = NotebookPhotoRelation.objects.select_for_update().get(
                pk=relation_id, notebook=notebook,
                publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
            if (not PhotoFacilityUserRelation.objects.filter(
                    photo_id=relation.photo_id, facility_user_id=notebook.facility_user_id).exists()
                    or timezone.localdate(relation.photo.captured_at or relation.photo.created_at)
                    != notebook.target_date):
                raise NotebookCorrectionError("写真の利用者タグまたは対象日が一致しません。")
            before = {"relation_id": relation.pk, "photo_id": relation.photo_id,
                      "publish_status": relation.publish_status}
            relation.publish_status = NotebookPhotoRelation.PublishStatus.PRIVATE
            relation.save(update_fields=("publish_status",))
            photo_rows = original["photos"]
            match = next((item for item in photo_rows if item["relation_id"] == relation.pk), None)
            if match is None:
                raise NotebookCorrectionError("写真が初回公開情報にありません。")
            after_display = deepcopy(original)
            after_display["photos"] = [item for item in after_display["photos"]
                                       if item["relation_id"] != relation.pk]
            OperationHistory.objects.create(
                target_entity="No.26", target_record_id=str(notebook.pk),
                operation_type=OperationHistory.OperationType.UPDATE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
                operated_at=timezone.now(), change_details={
                    "source": CORRECTION_SOURCE, "facility_user_id": notebook.facility_user_id,
                    "target_date": notebook.target_date.isoformat(), "reason": reason,
                    "photo_action": "release", "photo_before": before,
                    "photo_after": {**before, "publish_status": relation.publish_status},
                    "display_patch": {"path": f"photos.{relation.pk}", "before": match,
                                      "after": None, "value": None},
                })
            OperationHistory.objects.create(
                target_entity="No.27", target_record_id=str(relation.pk),
                operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
                operated_at=timezone.now(), change_details={"before": before,
                    "after": {**before, "publish_status": relation.publish_status},
                    "reason": reason, "source": CORRECTION_SOURCE})
            return notebook
    except (Notebook.DoesNotExist, NotebookPhotoRelation.DoesNotExist) as exc:
        raise NotebookCorrectionError("公開中の写真を確認できません。") from exc


def replace_published_photo(request, *, notebook_id, relation_id, uploaded, reason,
                           confirm_correction):
    reason = (reason or "").strip()
    if not reason:
        raise NotebookCorrectionError("訂正理由を入力してください。")
    if not confirm_correction:
        raise NotebookCorrectionError("差替え前後を確認してから確定してください。")
    if uploaded is None:
        raise NotebookCorrectionError("差替え写真を選択してください。")
    _require(request, "photo")
    if not has_staff_permission(request, "PHOTO_MANAGE", "create"):
        raise NotebookCorrectionError("差替え写真の作成権限がありません。")
    actor = _actor(request)
    new_photo = None
    try:
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            lock_notebook_publication_day(notebook.target_date)
            if notebook.notebook_status != Notebook.Status.PUBLISHED:
                raise NotebookCorrectionError("公開済み連絡帳だけを訂正できます。")
            original = get_corrected_display(notebook)
            old = NotebookPhotoRelation.objects.select_for_update().select_related("photo").get(
                pk=relation_id, notebook=notebook,
                publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
            old_display = next((item for item in original["photos"]
                                if item["relation_id"] == old.pk), None)
            if old_display is None:
                raise NotebookCorrectionError("差替え対象写真が初回公開情報にありません。")
            if (not PhotoFacilityUserRelation.objects.filter(
                    photo=old.photo, facility_user_id=notebook.facility_user_id).exists()
                    or timezone.localdate(old.photo.captured_at or old.photo.created_at) != notebook.target_date):
                raise NotebookCorrectionError("差替え対象の利用者または対象日が一致しません。")
            new_photo = create_photo(
                request, token=issue_photo_create_token(actor_id=actor.pk), uploaded=uploaded,
                facility_users=[notebook.facility_user], comment=old.photo.comment,
                captured_at=old.photo.captured_at or old.photo.created_at,
                photo_category=old.photo.photo_category, bathing_record_id=old.photo.bathing_record_id,
            )
            new_relation = NotebookPhotoRelation.objects.select_for_update().get(
                notebook=notebook, photo=new_photo, publish_status=NotebookPhotoRelation.PublishStatus.PRIVATE)
            old_before = {"relation_id": old.pk, "photo_id": old.photo_id,
                          "publish_status": old.publish_status}
            new_before = {"relation_id": new_relation.pk, "photo_id": new_relation.photo_id,
                          "publish_status": new_relation.publish_status}
            old.publish_status = NotebookPhotoRelation.PublishStatus.PRIVATE
            new_relation.publish_status = NotebookPhotoRelation.PublishStatus.PUBLISHED
            old.save(update_fields=("publish_status",))
            new_relation.save(update_fields=("publish_status",))
            new_display = {"relation_id": new_relation.pk, "photo_id": new_photo.pk,
                           "captured_at": (new_photo.captured_at or new_photo.created_at).isoformat()}
            OperationHistory.objects.create(
                target_entity="No.26", target_record_id=str(notebook.pk),
                operation_type=OperationHistory.OperationType.UPDATE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
                operated_at=timezone.now(), change_details={
                    "source": CORRECTION_SOURCE, "facility_user_id": notebook.facility_user_id,
                    "target_date": notebook.target_date.isoformat(), "reason": reason,
                    "photo_action": "replace", "old_relation_id": old.pk,
                    "photo_before": old_before, "photo_after": {**old_before, "publish_status": old.publish_status},
                    "new_photo_id": new_photo.pk, "new_relation_id": new_relation.pk,
                    "new_display": new_display, "display_before": old_display,
                    "display_after": new_display,
                })
            for relation, before in ((old, old_before), (new_relation, new_before)):
                OperationHistory.objects.create(
                    target_entity="No.27", target_record_id=str(relation.pk),
                    operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                    actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
                    operated_at=timezone.now(), change_details={"before": before,
                        "after": {**before, "publish_status": relation.publish_status},
                        "reason": reason, "source": CORRECTION_SOURCE})
            return notebook
    except (Notebook.DoesNotExist, NotebookPhotoRelation.DoesNotExist) as exc:
        raise NotebookCorrectionError("差替え対象を確認できません。") from exc
    except (DatabaseError, IntegrityError, PhotoOperationError, NotebookCorrectionError) as exc:
        if new_photo is not None and new_photo.file_reference:
            try:
                new_photo.file_reference.storage.delete(new_photo.file_reference.name)
            except OSError:
                pass
        if isinstance(exc, NotebookCorrectionError):
            raise
        raise NotebookCorrectionError("写真差替えと監査を一体保存できませんでした。") from exc

