"""No.24 photo, No.25 tagging, and No.27 publication operations."""

from hashlib import sha256
import warnings
from uuid import uuid4

from django.apps import apps
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from core.models import (
    BathRecord, FacilityCalendar, FacilityUser, NotebookPhotoRelation,
    OperationHistory, Photo, PhotoFacilityUserRelation, SystemUser,
)
from core.services.notebooks import (
    lock_notebook_publication_day,
    NotebookOperationError,
    _notebook_key,
    add_notebook_relation_for_tag,
    require_notebook_delete_allowed,
    remove_notebook_relation_for_tag,
    remove_private_relations_for_photo,
)
from core.services.staff_permissions import has_staff_permission
from core.services.facility_user_management import derive_facility_user_status
from core.services.visit_schedule import derive_daily_visit


PHOTO_ENTITY = "No.24"
PHOTO_TAG_ENTITY = "No.25"
PHOTO_TOKEN_SALT = "project-a.photo-operation"
PHOTO_TOKEN_MAX_AGE = 1800
MAX_PHOTO_BYTES = 10 * 1024 * 1024
ALLOWED_FORMATS = {"JPEG": ".jpg", "PNG": ".png"}


class PhotoOperationError(Exception):
    """A photo operation cannot safely be completed."""


def _require_postgres():
    if connection.vendor != "postgresql":
        raise PhotoOperationError("写真操作に必要なDB競合保護を利用できません。")


def _lock(value):
    lock_id = int.from_bytes(sha256(value.encode("utf-8")).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])


def _require(request, operation):
    if not has_staff_permission(request, "PHOTO_MANAGE", operation):
        raise PhotoOperationError("写真の操作権限がありません。")


def _actor(request, operation):
    _require(request, operation)
    try:
        return SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except SystemUser.DoesNotExist as exc:
        raise PhotoOperationError("操作職員を確認できません。") from exc


def _published_relations(photo_id):
    """Find future No.27-like relations without putting publication state on No.24."""
    for model in apps.get_models():
        if str(model._meta.verbose_name).replace("－", "-") != "連絡帳-写真関連":
            continue
        photo_fields = [field for field in model._meta.get_fields()
                        if getattr(field, "concrete", False) and getattr(field, "is_relation", False)
                        and getattr(field, "remote_field", None)
                        and field.remote_field.model is Photo]
        if not photo_fields:
            raise PhotoOperationError("No.27との写真公開状態を確認できないため、操作を保留しました。")
        status_field = next((field.name for field in model._meta.get_fields()
                             if getattr(field, "concrete", False)
                             and field.name in {"publish_status", "publication_status"}), None)
        if status_field is None:
            raise PhotoOperationError("No.27の公開状態を確認できないため、操作を保留しました。")
        filter_key = f"{photo_fields[0].name}_id"
        try:
            queryset = model._base_manager.filter(**{filter_key: photo_id})
            if queryset.filter(**{status_field: "公開"}).exists():
                yield model, queryset, status_field, filter_key
        except Exception as exc:
            raise PhotoOperationError("No.27との写真公開状態を確認できないため、操作を保留しました。") from exc


def _has_published_relation(photo_id):
    return next(_published_relations(photo_id), None) is not None


def _require_published_permissions(request, photo_id, *, deleting=False):
    if _has_published_relation(photo_id):
        required = ("edit", "delete") if deleting else ("edit",)
        if not all(has_staff_permission(request, "PHOTO_MANAGE", op) for op in required):
            raise PhotoOperationError("公開中の写真には写真編集権限と必要な削除権限が必要です。")
        if not has_staff_permission(request, "PHOTO_PUBLISH", "publish"):
            raise PhotoOperationError("公開中の写真には写真公開権限が必要です。")


def _snapshot(photo):
    return {
        "photo_category": photo.photo_category,
        "recorder_id": photo.recorder_id,
        "bathing_record_id": photo.bathing_record_id,
        "file_reference": photo.file_reference.name,
        "comment": photo.comment,
        "captured_at": photo.captured_at.isoformat() if photo.captured_at else None,
        "created_at": photo.created_at.isoformat() if photo.created_at else None,
        "facility_user_ids": list(photo.facility_user_relations.order_by("facility_user_id")
                                   .values_list("facility_user_id", flat=True)),
    }


def _history_cutoff(entity, record_id):
    return (OperationHistory.objects.filter(target_entity=entity, target_record_id=str(record_id))
            .order_by("-pk").values_list("pk", flat=True).first() or 0)


def _history(*, entity, record_id, actor, operation, before, after, nonce, reason=None, extra=None):
    details = {"before": before, "after": after, "request_nonce": nonce}
    if reason is not None:
        details["reason"] = reason
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity=entity, target_record_id=str(record_id), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
        operated_at=timezone.now(), change_details=details,
    )


def _nonce_seen(nonce):
    return OperationHistory.objects.filter(change_details__request_nonce=nonce).exists()


def issue_photo_create_token(*, actor_id, mode=None, facility_user_id=None, target_date=None,
                             bathing_record_id=None):
    payload = {"actor_id": int(actor_id), "operation": "create", "nonce": uuid4().hex}
    if mode is not None:
        if mode not in {"normal", "individual", "bath"}:
            raise ValueError("Unsupported photo creation mode")
        payload["mode"] = mode
        if mode == "individual":
            if facility_user_id is None or target_date is None:
                raise ValueError("Individual photo requires a user and date")
            payload.update(facility_user_id=int(facility_user_id), target_date=target_date.isoformat())
        elif mode == "bath" and bathing_record_id is not None:
            if target_date is None:
                raise ValueError("A fixed bath photo requires a target date")
            payload.update(bathing_record_id=int(bathing_record_id), target_date=target_date.isoformat())
    return signing.dumps(payload,
                         salt=PHOTO_TOKEN_SALT)


def photo_target_date(*, captured_at=None, created_at=None):
    """Use the recorded capture time, falling back to the persisted creation time, in local time."""
    value = captured_at or created_at or timezone.now()
    return timezone.localdate(value)


def photo_tag_candidates(target_date, *, exclude_ids=()):
    """Return only in-service users whose derived visit status permits that photo day."""
    excluded = {int(value) for value in exclude_ids}
    candidates = []
    users = FacilityUser.objects.order_by("name_kana", "full_name", "pk")
    for user in users.iterator():
        if user.pk in excluded or derive_facility_user_status(user, target_date) != "利用中":
            continue
        if derive_daily_visit(user, target_date).status in {"基本利用", "追加利用"}:
            candidates.append(user)
    return candidates


def is_photo_tag_candidate(user, target_date):
    return (derive_facility_user_status(user, target_date) == "利用中"
            and derive_daily_visit(user, target_date).status in {"基本利用", "追加利用"})


def issue_photo_token(*, actor_id, photo, operation, tag_id=None):
    if operation not in {"comment", "tag_add", "tag_remove", "delete"}:
        raise ValueError("Unsupported photo operation")
    return signing.dumps({
        "actor_id": int(actor_id), "operation": operation, "photo_id": int(photo.pk),
        "nonce": uuid4().hex, "snapshot": _snapshot(photo),
        "photo_history_cutoff": _history_cutoff(PHOTO_ENTITY, photo.pk),
        "tag_id": int(tag_id) if tag_id is not None else None,
        "tag_history_cutoff": _history_cutoff(PHOTO_TAG_ENTITY, tag_id) if tag_id is not None else None,
    }, salt=PHOTO_TOKEN_SALT)


def _decode(request, token, operation, photo_id=None):
    try:
        payload = signing.loads(token, salt=PHOTO_TOKEN_SALT, max_age=PHOTO_TOKEN_MAX_AGE)
        if payload.get("actor_id") != int(request.user.pk) or payload.get("operation") != operation:
            raise signing.BadSignature("actor/operation mismatch")
        if photo_id is not None and payload.get("photo_id") != int(photo_id):
            raise signing.BadSignature("photo mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise PhotoOperationError("画面が古いか、操作内容を確認できません。再読み込みしてください。") from exc


def _validate_image(uploaded):
    if uploaded is None or uploaded.size > MAX_PHOTO_BYTES:
        raise PhotoOperationError("写真は10MB以下のJPEGまたはPNGを選択してください。")
    try:
        uploaded.seek(0)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(uploaded)
            image_format = image.format
            image.verify()
        uploaded.seek(0)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(uploaded)
            image.load()
        if image_format not in ALLOWED_FORMATS:
            raise PhotoOperationError("対応形式はJPEGとPNGです。")
        uploaded.seek(0)
        return ALLOWED_FORMATS[image_format]
    except PhotoOperationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise PhotoOperationError("正常なJPEGまたはPNG画像を確認できませんでした。") from exc


def create_photo(request, *, token, uploaded, facility_users, comment="", captured_at=None,
                 photo_category=Photo.Category.GENERAL, bathing_record_id=None,
                 expected_mode=None, expected_facility_user_id=None,
                 expected_bathing_record_id=None):
    _require_postgres()
    _require(request, "create")
    payload = _decode(request, token, "create")
    mode = payload.get("mode")
    if expected_mode is not None and mode != expected_mode:
        raise PhotoOperationError("写真登録の操作内容を確認できません。対象を選び直してください。")
    if mode == "individual":
        if (expected_mode != "individual" or payload.get("target_date") != timezone.localdate().isoformat()
                or payload.get("facility_user_id") != expected_facility_user_id
                or bathing_record_id is not None or photo_category != Photo.Category.GENERAL):
            raise PhotoOperationError("対象利用者または登録条件を確認できません。")
    elif mode == "normal" and (bathing_record_id is not None or photo_category != Photo.Category.GENERAL):
        raise PhotoOperationError("写真登録の操作内容を確認できません。")
    elif mode == "bath" and (bathing_record_id is None or photo_category != Photo.Category.BATHING_SKIN):
        raise PhotoOperationError("写真登録の操作内容を確認できません。")
    elif mode == "bath" and payload.get("bathing_record_id") is not None and (
            payload.get("bathing_record_id") != bathing_record_id
            or expected_bathing_record_id != bathing_record_id):
        raise PhotoOperationError("対象の入浴記録が固定条件と異なります。")
    extension = _validate_image(uploaded)
    selected_users = list(facility_users)
    facility_user_ids = sorted({int(user.pk) for user in selected_users})
    if len(facility_user_ids) != len(selected_users):
        raise PhotoOperationError("関連利用者が重複しています。")
    if photo_category not in Photo.Category.values:
        raise PhotoOperationError("写真区分を確認してください。")
    if (photo_category == Photo.Category.BATHING_SKIN) != (bathing_record_id is not None):
        raise PhotoOperationError("入浴・皮膚状態写真には対象の入浴記録が必要です。")
    stored_name = None
    photo = None
    try:
        with transaction.atomic():
            photo_date = photo_target_date(captured_at=captured_at)
            lock_notebook_publication_day(photo_date)
            actor = _actor(request, "create")
            _lock("photo-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise PhotoOperationError("この写真登録操作はすでに処理されています。")
            bathing_record = None
            if bathing_record_id is not None:
                brief = BathRecord.objects.select_related("bath_plan").filter(pk=bathing_record_id).first()
                if brief is None:
                    raise PhotoOperationError("対象の入浴記録を確認できません。")
                from core.services.bath_plans import lock_day
                lock_day(brief.bath_plan.target_date)
                bathing_record = BathRecord.objects.select_for_update(of=("self",)).select_related(
                    "bath_plan__facility_user"
                ).filter(pk=bathing_record_id).first()
                if bathing_record is None:
                    raise PhotoOperationError("対象の入浴記録が変更されています。")
                parent_user_id = bathing_record.bath_plan.facility_user_id
                if parent_user_id is None:
                    raise PhotoOperationError("入浴記録の対象利用者を確認できません。")
                if parent_user_id not in facility_user_ids:
                    facility_user_ids.append(parent_user_id)
                    facility_user_ids.sort()
                if payload.get("bathing_record_id") is not None and (
                        payload.get("bathing_record_id") != bathing_record.pk
                        or payload.get("target_date") != bathing_record.bath_plan.target_date.isoformat()):
                    raise PhotoOperationError("対象の入浴記録が固定条件と異なります。")
            if mode == "individual":
                if payload.get("target_date") != photo_date.isoformat():
                    raise PhotoOperationError("写真の対象日が固定対象日と異なります。対象を選び直してください。")
                fixed_user = FacilityUser.objects.select_for_update().filter(pk=payload["facility_user_id"]).first()
                if fixed_user is None or not is_photo_tag_candidate(fixed_user, photo_date):
                    raise PhotoOperationError("対象利用者を確認できません。")
                if fixed_user.pk in facility_user_ids:
                    raise PhotoOperationError("固定対象は追加利用者に含められません。")
                facility_user_ids.append(fixed_user.pk)
                facility_user_ids.sort()
            users = list(FacilityUser.objects.select_for_update().filter(pk__in=facility_user_ids).order_by("pk"))
            if len(users) != len(facility_user_ids):
                raise PhotoOperationError("関連利用者を確認できません。")
            if any(not is_photo_tag_candidate(user, photo_date) for user in users):
                raise PhotoOperationError("写真の対象日に来所予定がある利用者だけ関連付けできます。")
            photo = Photo(recorder=actor, bathing_record=bathing_record, photo_category=photo_category,
                          comment=(comment or "").strip(), captured_at=captured_at)
            stored_name = f"photos/{timezone.now():%Y/%m}/{uuid4().hex}{extension}"
            photo.file_reference.save(stored_name.rsplit("/", 1)[-1], uploaded, save=False)
            stored_name = photo.file_reference.name
            photo.full_clean()
            photo.save()
            persisted_photo_date = photo_target_date(captured_at=photo.captured_at, created_at=photo.created_at)
            if bathing_record is not None and payload.get("bathing_record_id") is not None and (
                    payload.get("target_date") != persisted_photo_date.isoformat()):
                raise PhotoOperationError("入浴記録と写真の対象日が一致しません。")
            if persisted_photo_date != photo_date or any(
                    not is_photo_tag_candidate(user, persisted_photo_date) for user in users):
                raise PhotoOperationError("写真の対象日が変わったか、利用者の来所予定を確認できません。")
            tags = [PhotoFacilityUserRelation(photo=photo, facility_user=user) for user in users]
            if tags:
                PhotoFacilityUserRelation.objects.bulk_create(tags)
            _history(entity=PHOTO_ENTITY, record_id=photo.pk, actor=actor,
                     operation=OperationHistory.OperationType.CREATE, before=None,
                     after=_snapshot(photo), nonce=payload["nonce"])
            for tag in tags:
                _history(entity=PHOTO_TAG_ENTITY, record_id=tag.pk, actor=actor,
                         operation=OperationHistory.OperationType.RELATION_ADD, before=None,
                         after={"photo_id": photo.pk, "facility_user_id": tag.facility_user_id},
                         nonce=payload["nonce"])
                add_notebook_relation_for_tag(tag, actor=actor)
        return photo
    except Exception as exc:
        if stored_name:
            try:
                Photo._meta.get_field("file_reference").storage.delete(stored_name)
            except OSError:
                pass
        if isinstance(exc, PhotoOperationError):
            raise
        if isinstance(exc, (DatabaseError, IntegrityError, OSError, ValueError, ValidationError,
                            NotebookOperationError)):
            raise PhotoOperationError(
                "写真・利用者関連・操作履歴を保存できませんでした。変更は取り消されました。"
            ) from exc
        raise


def _locked_photo(payload):
    photo_hint = Photo.objects.filter(pk=payload["photo_id"]).values("captured_at", "created_at").first()
    if photo_hint is None:
        raise PhotoOperationError("対象写真を確認できません。")
    lock_notebook_publication_day(timezone.localdate(photo_hint["captured_at"] or photo_hint["created_at"]))
    try:
        photo = Photo.objects.select_for_update().get(pk=payload["photo_id"])
    except Photo.DoesNotExist as exc:
        raise PhotoOperationError("対象写真を確認できません。") from exc
    if _snapshot(photo) != payload.get("snapshot"):
        raise PhotoOperationError("画面表示後に写真または関連利用者が変更されています。再読み込みしてください。")
    if OperationHistory.objects.filter(target_entity=PHOTO_ENTITY, target_record_id=str(photo.pk),
                                       pk__gt=payload.get("photo_history_cutoff", 0)).exists():
        raise PhotoOperationError("画面表示後に写真が変更されています。再読み込みしてください。")
    return photo


def edit_photo_comment(request, *, photo_id, token, comment):
    forbidden = {"recorder_id", "bathing_record_id", "bath_record_id", "photo_category",
                 "file_reference", "captured_at", "created_at"}
    if forbidden.intersection(request.POST.keys()):
        raise PhotoOperationError("変更できない写真属性が送信されたため、操作全体を拒否しました。")
    if not isinstance(comment, str):
        raise PhotoOperationError("内部コメントを確認してください。")
    _require_postgres()
    payload = _decode(request, token, "comment", photo_id)
    try:
        with transaction.atomic():
            actor = _actor(request, "edit")
            _lock("photo-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise PhotoOperationError("このコメント変更操作はすでに処理されています。")
            photo = _locked_photo(payload)
            _require_published_permissions(request, photo.pk)
            before = _snapshot(photo)
            photo.comment = comment.strip()
            if photo.comment == before["comment"]:
                return photo
            photo.save(update_fields=("comment",))
            _history(entity=PHOTO_ENTITY, record_id=photo.pk, actor=actor,
                     operation=OperationHistory.OperationType.UPDATE, before=before,
                     after=_snapshot(photo), nonce=payload["nonce"])
            return photo
    except PhotoOperationError:
        raise
    except DatabaseError as exc:
        raise PhotoOperationError("コメントと操作履歴を保存できませんでした。変更は取り消されました。") from exc


def _find_no27_tag_conflict(photo_id):
    for model in apps.get_models():
        if str(model._meta.verbose_name).replace("－", "-") != "連絡帳-写真関連":
            continue
        fields = {field.name: field for field in model._meta.get_fields()
                  if getattr(field, "concrete", False)}
        photo_field = next((field for field in fields.values() if getattr(field, "is_relation", False)
                            and getattr(field, "remote_field", None)
                            and field.remote_field.model is Photo), None)
        if photo_field is None:
            raise PhotoOperationError("No.27との関連状態を確認できないため、タグ解除を保留しました。")
        status_field = next((field.name for field in fields.values()
                             if field.name in {"publish_status", "publication_status"}), None)
        if status_field is None:
            raise PhotoOperationError("No.27の公開状態を確認できないため、タグ解除を保留しました。")
        try:
            queryset = model._base_manager.filter(**{f"{photo_field.name}_id": photo_id})
            # The No.26/27 integration is deferred. Any published No.27 for
            # this photo blocks removal until its approved flow unpublishes it.
            if queryset.filter(**{status_field: "公開"}).exists():
                raise PhotoOperationError("No.27との状態別連携が未接続のため、タグ解除を保留しました。")
        except PhotoOperationError:
            raise
        except Exception as exc:
            raise PhotoOperationError("No.27との関連状態を確認できないため、タグ解除を保留しました。") from exc


def add_photo_tag(request, *, photo_id, token, facility_user_id):
    _require_postgres()
    payload = _decode(request, token, "tag_add", photo_id)
    try:
        facility_user_id = int(facility_user_id)
        with transaction.atomic():
            actor = _actor(request, "edit")
            _lock("photo-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise PhotoOperationError("このタグ追加操作はすでに処理されています。")
            photo = _locked_photo(payload)
            _require_published_permissions(request, photo.pk)
            _lock(f"photo-tag:{photo.pk}:{facility_user_id}")
            user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
            photo_date = photo_target_date(captured_at=photo.captured_at, created_at=photo.created_at)
            if not is_photo_tag_candidate(user, photo_date):
                raise PhotoOperationError("写真の対象日に来所予定がある利用者だけ関連付けできます。")
            if PhotoFacilityUserRelation.objects.filter(photo=photo, facility_user=user).exists():
                raise PhotoOperationError("この利用者はすでに関連付けられています。")
            tag = PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=user)
            _history(entity=PHOTO_TAG_ENTITY, record_id=tag.pk, actor=actor,
                     operation=OperationHistory.OperationType.RELATION_ADD, before=None,
                     after={"photo_id": photo.pk, "facility_user_id": user.pk}, nonce=payload["nonce"])
            try:
                add_notebook_relation_for_tag(tag, actor=actor)
            except NotebookOperationError as exc:
                raise PhotoOperationError(str(exc)) from exc
            return tag
    except PhotoOperationError:
        raise
    except (FacilityUser.DoesNotExist, ValueError, IntegrityError, DatabaseError) as exc:
        raise PhotoOperationError("写真タグを追加できませんでした。対象を再確認してください。") from exc


def remove_photo_tag(request, *, photo_id, tag_id, token):
    _require_postgres()
    payload = _decode(request, token, "tag_remove", photo_id)
    if payload.get("tag_id") != int(tag_id):
        raise PhotoOperationError("対象タグを確認できません。")
    try:
        with transaction.atomic():
            actor = _actor(request, "edit")
            _lock("photo-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise PhotoOperationError("このタグ解除操作はすでに処理されています。")
            photo = _locked_photo(payload)
            _require_published_permissions(request, photo.pk)
            tag = PhotoFacilityUserRelation.objects.select_for_update().get(pk=tag_id, photo=photo)
            try:
                remove_notebook_relation_for_tag(tag, actor=actor)
            except NotebookOperationError as exc:
                raise PhotoOperationError(str(exc)) from exc
            before = {"photo_id": photo.pk, "facility_user_id": tag.facility_user_id}
            _history(entity=PHOTO_TAG_ENTITY, record_id=tag.pk, actor=actor,
                     operation=OperationHistory.OperationType.RELATION_DELETE, before=before,
                     after=None, nonce=payload["nonce"])
            tag.delete()
    except PhotoOperationError:
        raise
    except (PhotoFacilityUserRelation.DoesNotExist, ValueError, DatabaseError) as exc:
        raise PhotoOperationError("写真タグを解除できませんでした。再読み込みしてください。") from exc


def set_notebook_photo_publication(request, *, relation_id, facility_user_id, target_date,
                                  publish_status, expected_status):
    """Change one No.27 publication state without widening photo or notebook access."""
    _require_postgres()
    if publish_status not in NotebookPhotoRelation.PublishStatus.values:
        raise PhotoOperationError("写真の公開状態を確認してください。")
    if expected_status not in NotebookPhotoRelation.PublishStatus.values:
        raise PhotoOperationError("画面が古いか、写真の公開状態を確認できません。再読み込みしてください。")
    if not has_staff_permission(request, "PHOTO_PUBLISH", "publish"):
        raise PhotoOperationError("連絡帳写真の公開権限がありません。")
    try:
        with transaction.atomic():
            relation_hint = NotebookPhotoRelation.objects.select_related("notebook").filter(
                pk=relation_id
            ).first()
            if relation_hint is None:
                raise PhotoOperationError("対象の連絡帳写真がありません。")
            notebook_hint = relation_hint.notebook
            lock_notebook_publication_day(notebook_hint.target_date)
            tag = PhotoFacilityUserRelation.objects.select_for_update().filter(
                photo_id=relation_hint.photo_id,
                facility_user_id=notebook_hint.facility_user_id,
            ).first()
            if tag is None:
                raise PhotoOperationError("写真の利用者タグまたは対象日が連絡帳と一致しません。")
            lock_key = _notebook_key(notebook_hint.facility_user_id, notebook_hint.target_date)
            _lock(lock_key)
            _lock(lock_key + f":photo:{relation_hint.photo_id}")
            relation = (NotebookPhotoRelation.objects.select_for_update()
                        .select_related("notebook", "photo").get(pk=relation_id))
            notebook = relation.notebook
            if notebook.facility_user_id != int(facility_user_id) or notebook.target_date != target_date:
                raise PhotoOperationError("対象の連絡帳写真がありません。")
            if not has_staff_permission(request, "PHOTO_PUBLISH", "publish"):
                raise PhotoOperationError("連絡帳写真の公開権限がありません。")
            if notebook.notebook_status == "公開済み":
                raise PhotoOperationError("公開済み連絡帳の写真変更は通常操作では行えません。")
            if relation.publish_status != expected_status:
                raise PhotoOperationError("写真の公開状態が別の操作で変更されています。再読み込みしてください。")
            photo_date = timezone.localdate(relation.photo.captured_at or relation.photo.created_at)
            if photo_date != notebook.target_date or tag.facility_user_id != notebook.facility_user_id:
                raise PhotoOperationError("写真の利用者タグまたは対象日が連絡帳と一致しません。")
            if relation.publish_status == publish_status:
                return relation
            try:
                actor = SystemUser.objects.get(
                    pk=request.user.pk, account_type=SystemUser.AccountType.STAFF
                )
            except (AttributeError, SystemUser.DoesNotExist) as exc:
                raise PhotoOperationError("公開操作職員を確認できません。") from exc
            before = {"notebook_id": notebook.pk, "photo_id": relation.photo_id,
                      "publish_status": relation.publish_status}
            relation.publish_status = publish_status
            relation.save(update_fields=("publish_status",))
            _history(
                entity="No.27", record_id=relation.pk, actor=actor,
                operation=OperationHistory.OperationType.STATUS_CHANGE,
                before=before,
                after={**before, "publish_status": relation.publish_status},
                nonce=uuid4().hex,
                extra={"source": "A2-2連絡帳写真公開状態変更"},
            )
            return relation
    except PhotoOperationError:
        raise
    except (NotebookPhotoRelation.DoesNotExist, DatabaseError) as exc:
        raise PhotoOperationError("写真公開状態と操作履歴を保存できませんでした。変更は取り消されました。") from exc


def delete_photo(request, *, photo_id, token, reason):
    if not isinstance(reason, str) or not reason.strip():
        raise PhotoOperationError("誤登録理由を入力してください。")
    _require_postgres()
    payload = _decode(request, token, "delete", photo_id)
    try:
        with transaction.atomic():
            actor = _actor(request, "delete")
            _lock("photo-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise PhotoOperationError("この削除操作はすでに処理されています。")
            photo = _locked_photo(payload)
            _require_published_permissions(request, photo.pk, deleting=True)
            _find_no27_tag_conflict(photo.pk)
            tags = list(PhotoFacilityUserRelation.objects.select_for_update().filter(photo=photo).order_by("pk"))
            photo_date = timezone.localdate(photo.captured_at or photo.created_at)
            for tag in tags:
                try:
                    require_notebook_delete_allowed(
                        facility_user_id=tag.facility_user_id,
                        target_date=photo_date,
                        error_type=PhotoOperationError,
                    )
                except PhotoOperationError:
                    raise
                except Exception as exc:
                    raise PhotoOperationError("連絡帳への影響を確認できないため写真削除を保留しました。") from exc
            try:
                remove_private_relations_for_photo(photo, actor=actor)
            except NotebookOperationError as exc:
                raise PhotoOperationError(str(exc)) from exc
            before = _snapshot(photo)
            before["related_count"] = len(tags)
            before["related_users"] = [tag.facility_user_id for tag in tags]
            for tag in tags:
                _history(entity=PHOTO_TAG_ENTITY, record_id=tag.pk, actor=actor,
                         operation=OperationHistory.OperationType.RELATION_DELETE,
                         before={"photo_id": photo.pk, "facility_user_id": tag.facility_user_id},
                         after=None, nonce=payload["nonce"], extra={"photo_delete": True})
            _history(entity=PHOTO_ENTITY, record_id=photo.pk, actor=actor,
                     operation=OperationHistory.OperationType.DELETE, before=before,
                     after=None, nonce=payload["nonce"], reason=reason.strip(),
                     extra={"related_user_ids": [tag.facility_user_id for tag in tags]})
            for tag in tags:
                tag.delete()
            # Physical purge timing is undecided. The orphan stays inside the
            # private root, while no database-backed image route can find it.
            photo.delete()
    except PhotoOperationError:
        raise
    except (DatabaseError, ProtectedError) as exc:
        raise PhotoOperationError("写真・関連・操作履歴を削除できませんでした。変更は取り消されました。") from exc


def get_photo_for_image(request, *, photo_id):
    _require(request, "view")
    try:
        return Photo.objects.get(pk=photo_id)
    except Photo.DoesNotExist as exc:
        raise PhotoOperationError("写真を確認できません。") from exc
