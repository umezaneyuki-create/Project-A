"""Private No.7 meal-menu source registration, lookup, and file delivery."""

import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from core.meal_menu_source_storage import private_meal_menu_source_storage
from core.models import MealMenuSource, OperationHistory, SystemUser
from core.services.staff_permissions import has_staff_permission


MAX_SOURCE_BYTES = 20 * 1024 * 1024
TOKEN_SALT = "project-a.meal-menu-source-operation"
TOKEN_MAX_AGE_SECONDS = 1800
ENTITY = "No.7"
EXTENSION_FORMATS = {".pdf": "PDF", ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
METHODS = {
    MealMenuSource.RegistrationMethod.PDF,
    MealMenuSource.RegistrationMethod.IMAGE,
    MealMenuSource.RegistrationMethod.SCAN,
}


class MealMenuSourceError(Exception):
    """A source-document operation could not safely be completed."""


@dataclass(frozen=True)
class MealMenuSourceResult:
    source: MealMenuSource
    replay: bool = False


def issue_source_create_token(*, actor_id):
    return signing.dumps({"actor_id": int(actor_id), "operation": "create", "nonce": uuid4().hex}, salt=TOKEN_SALT)


def _decode_token(request, token):
    try:
        payload = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE_SECONDS)
        if payload.get("actor_id") != int(request.user.pk) or payload.get("operation") != "create":
            raise signing.BadSignature("meal-menu source token mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise MealMenuSourceError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def _require_permission(request, operation):
    if not has_staff_permission(request, "MEAL_MENU", operation):
        raise MealMenuSourceError("献立表原本を操作する権限がありません。")
    if operation == "create":
        try:
            return SystemUser.objects.get(pk=request.user.pk)
        except Exception as exc:
            raise MealMenuSourceError("操作職員を確認できません。") from exc
    return None


def _lock_nonce(nonce):
    from hashlib import sha256
    key = int.from_bytes(sha256(("meal-menu-source-request:" + nonce).encode()).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def _inspect_upload(uploaded):
    if uploaded is None or not getattr(uploaded, "name", None):
        raise MealMenuSourceError("献立表原本ファイルを選択してください。")
    if uploaded.size <= 0:
        raise MealMenuSourceError("空のファイルは登録できません。")
    if uploaded.size > MAX_SOURCE_BYTES:
        raise MealMenuSourceError("原本ファイルは20MB以下にしてください。")
    suffix = Path(uploaded.name).suffix.lower()
    expected = EXTENSION_FORMATS.get(suffix)
    if expected is None:
        raise MealMenuSourceError("PDF・JPEG・PNG形式のファイルを選択してください。")
    try:
        uploaded.seek(0)
        if expected == "PDF":
            content = uploaded.read()
            if (not content.startswith(b"%PDF-") or b"%%EOF" not in content[-2048:]
                    or not re.search(rb"/Type\s*/Catalog\b", content)
                    or not re.search(rb"/Type\s*/Pages\b", content)
                    or not re.search(rb"/Count\s*[1-9]\d*\b", content)):
                raise MealMenuSourceError("正常なPDF原本を確認できませんでした。")
            offsets = re.findall(rb"startxref\s+(\d+)\s+%%EOF", content[-4096:])
            if not offsets:
                raise MealMenuSourceError("PDFの索引構造を確認できませんでした。")
            xref_offset = int(offsets[-1])
            if xref_offset >= len(content) or not (
                    content[xref_offset:xref_offset + 4] == b"xref"
                    or (re.match(rb"\d+\s+\d+\s+obj\b", content[xref_offset:xref_offset + 64])
                        and re.search(rb"/Type\s*/XRef\b", content[xref_offset:xref_offset + 1024]))):
                raise MealMenuSourceError("PDFの索引構造を確認できませんでした。")
            detected_extension = ".pdf"
        else:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                image = Image.open(uploaded)
                image_format = image.format
                image.verify()
            if image_format != expected:
                raise MealMenuSourceError("拡張子と画像内容が一致しません。")
            uploaded.seek(0)
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                image = Image.open(uploaded)
                image.load()
            detected_extension = ".jpg" if image_format == "JPEG" else ".png"
        uploaded.seek(0)
        return detected_extension
    except MealMenuSourceError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise MealMenuSourceError("正常なPDF・JPEG・PNG原本を確認できませんでした。") from exc


def _snapshot(source):
    return {
        "target_month": source.target_month,
        "document_name": source.document_name,
        "provider_name": source.provider_name,
        "original_file_reference": source.original_file_reference,
        "registration_method": source.registration_method,
        "notes": source.notes,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
    }


def _write_history(*, source, actor, nonce):
    OperationHistory.objects.create(
        target_entity=ENTITY,
        target_record_id=str(source.pk),
        operation_type=OperationHistory.OperationType.CREATE,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": None, "after": _snapshot(source), "request_nonce": nonce},
    )


def create_meal_menu_source(request, *, token, target_month, document_name, registration_method,
                            uploaded, provider_name="", notes=""):
    if connection.vendor != "postgresql":
        raise MealMenuSourceError("献立表原本の登録に必要なDB機能を利用できません。")
    payload = _decode_token(request, token)
    actor = _require_permission(request, "create")
    if not isinstance(target_month, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", target_month):
        raise MealMenuSourceError("対象年月をYYYY-MM形式で入力してください。")
    if not isinstance(document_name, str) or not document_name.strip():
        raise MealMenuSourceError("資料名を入力してください。")
    if registration_method not in METHODS:
        raise MealMenuSourceError("原本登録方法を確認してください。")
    if not isinstance(provider_name, str) or not isinstance(notes, str):
        raise MealMenuSourceError("提供元名称・備考を確認してください。")
    extension = _inspect_upload(uploaded)
    stored_name = f"meal-menu-sources/{target_month[:4]}/{target_month[5:]}/{uuid4().hex}{extension}"
    saved_name = None
    try:
        # Store under a random key before inserting the row; any DB/audit failure
        # removes this exact object as compensation.
        saved_name = private_meal_menu_source_storage.save(stored_name, uploaded)
        with transaction.atomic():
            _lock_nonce(payload["nonce"])
            previous = OperationHistory.objects.filter(
                target_entity=ENTITY, change_details__request_nonce=payload["nonce"]
            ).first()
            if previous:
                existing = MealMenuSource.objects.filter(pk=previous.target_record_id).first()
                if existing:
                    private_meal_menu_source_storage.delete(saved_name)
                    saved_name = None
                    return MealMenuSourceResult(existing, replay=True)
                raise MealMenuSourceError("この登録操作は処理済みですが、原本を確認できません。")
            source = MealMenuSource(
                target_month=target_month,
                document_name=document_name.strip(),
                provider_name=provider_name.strip(),
                original_file_reference=saved_name,
                registration_method=registration_method,
                notes=notes.strip(),
            )
            source.full_clean()
            source.save()
            _write_history(source=source, actor=actor, nonce=payload["nonce"])
        return MealMenuSourceResult(source)
    except MealMenuSourceError:
        if saved_name:
            private_meal_menu_source_storage.delete(saved_name)
        raise
    except (DatabaseError, IntegrityError, OSError, ValueError, ValidationError) as exc:
        if saved_name:
            try:
                private_meal_menu_source_storage.delete(saved_name)
            except OSError:
                pass
        raise MealMenuSourceError("原本・献立表資料・操作履歴を保存できませんでした。変更は取り消されました。") from exc


def list_meal_menu_sources(*, target_month=None):
    queryset = MealMenuSource.objects.all().order_by("-target_month", "-created_at", "-pk")
    if target_month:
        queryset = queryset.filter(target_month=target_month)
    return queryset


def get_meal_menu_source(request, *, source_id):
    _require_permission(request, "view")
    try:
        return MealMenuSource.objects.get(pk=source_id)
    except MealMenuSource.DoesNotExist as exc:
        raise MealMenuSourceError("献立表資料を確認できません。") from exc


def open_meal_menu_source(request, *, source_id):
    source = get_meal_menu_source(request, source_id=source_id)
    try:
        return source, private_meal_menu_source_storage.open(source.original_file_reference, "rb")
    except (OSError, ValueError) as exc:
        raise MealMenuSourceError("原本ファイルがありません。管理者に確認してください。") from exc
