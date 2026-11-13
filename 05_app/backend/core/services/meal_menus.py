"""Transactional No.8 meal-menu registration, lookup, editing, and deletion."""

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from uuid import uuid4

from django.apps import apps
from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core.models import MealMenu, OperationHistory, SystemUser
from core.services.notebooks import lock_notebook_publication_day
from core.services.staff_permissions import has_staff_permission


MEAL_MENU_TOKEN_SALT = "project-a.meal-menu-operation"
MEAL_MENU_TOKEN_MAX_AGE_SECONDS = 1800
MEAL_MENU_ENTITY = "No.8"


class MealMenuOperationError(Exception):
    """A meal-menu operation could not safely be completed."""


class DuplicateMealMenuError(MealMenuOperationError):
    def __init__(self, existing):
        self.existing = existing
        super().__init__("対象日・食事区分のメニューは登録済みです。既存メニューを確認してください。")


@dataclass(frozen=True)
class MealMenuResult:
    meal_menu: MealMenu
    created: bool
    replay: bool = False


def issue_meal_menu_create_token(*, actor_id, target_date):
    return signing.dumps({
        "actor_id": int(actor_id), "operation": "create",
        "target_date": target_date.isoformat(), "nonce": uuid4().hex,
    }, salt=MEAL_MENU_TOKEN_SALT)


def issue_meal_menu_record_token(*, actor_id, meal_menu, operation):
    if operation not in ("edit", "delete"):
        raise ValueError("Unsupported meal-menu operation")
    return signing.dumps({
        "actor_id": int(actor_id), "operation": operation, "meal_menu_id": meal_menu.pk,
        "updated_at": meal_menu.updated_at.isoformat(), "nonce": uuid4().hex,
    }, salt=MEAL_MENU_TOKEN_SALT)


def _decode_token(request, token, *, operation, meal_menu_id=None):
    try:
        payload = signing.loads(token, salt=MEAL_MENU_TOKEN_SALT, max_age=MEAL_MENU_TOKEN_MAX_AGE_SECONDS)
        if (payload.get("actor_id") != int(request.user.pk)
                or payload.get("operation") != operation
                or payload.get("meal_menu_id") != meal_menu_id):
            raise signing.BadSignature("meal-menu token mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise MealMenuOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def _require_actor(request, operation):
    if not has_staff_permission(request, "MEAL_MENU", operation):
        raise MealMenuOperationError("食事メニュー操作の権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise MealMenuOperationError("操作職員を確認できません。") from exc


def _require_postgres():
    if connection.vendor != "postgresql":
        raise MealMenuOperationError("食事メニュー操作に必要なDB機能を利用できません。")


def _lock_key(value):
    return int.from_bytes(sha256(value.encode("utf-8")).digest()[:8], "big", signed=True)


def _advisory_lock(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_lock_key(value)])


def _nonce_used(nonce):
    return OperationHistory.objects.filter(
        target_entity=MEAL_MENU_ENTITY,
        change_details__request_nonce=nonce,
    ).exists()


def _snapshot(meal_menu):
    return {
        "source_document_id": meal_menu.source_document_id,
        "target_date": meal_menu.target_date.isoformat(),
        "meal_type": meal_menu.meal_type,
        "menu_content": meal_menu.menu_content,
        "notes": meal_menu.notes,
        "created_at": meal_menu.created_at.isoformat() if meal_menu.created_at else None,
        "updated_at": meal_menu.updated_at.isoformat() if meal_menu.updated_at else None,
    }


def _write_history(*, meal_menu_id, actor, operation, before, after, nonce):
    OperationHistory.objects.create(
        target_entity=MEAL_MENU_ENTITY,
        target_record_id=str(meal_menu_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": before, "after": after, "request_nonce": nonce},
    )


def _has_registered_references(meal_menu):
    """Inspect registered FK relations to No.8; any uncertain check fails closed."""
    try:
        for model in apps.get_models():
            if model is MealMenu:
                continue
            for field in model._meta.get_fields():
                if (getattr(field, "concrete", False)
                        and getattr(field, "many_to_one", False)
                        and getattr(getattr(field, "remote_field", None), "model", None) is MealMenu):
                    if model._base_manager.filter(**{field.name: meal_menu.pk}).exists():
                        return True
        return False
    except Exception as exc:
        raise MealMenuOperationError("参照状態を確認できないため、編集・削除を保留しました。") from exc


def list_meal_menus(target_date):
    if not isinstance(target_date, date):
        raise MealMenuOperationError("対象日を確認できません。")
    return MealMenu.objects.filter(target_date=target_date).select_related("source_document").order_by("meal_type", "pk")


def create_meal_menu(request, *, token, meal_type, menu_content, notes=""):
    payload = _decode_token(request, token, operation="create")
    try:
        target_date = date.fromisoformat(payload["target_date"])
    except (KeyError, TypeError, ValueError) as exc:
        raise MealMenuOperationError("登録対象日を確認できません。再読み込みしてください。") from exc
    if (meal_type not in MealMenu.MealType.values or not isinstance(menu_content, str)
            or not menu_content.strip() or not isinstance(notes, str)):
        raise MealMenuOperationError("食事区分・料理名や内容を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            lock_notebook_publication_day(target_date)
            actor = _require_actor(request, "create")
            _advisory_lock("meal-menu-request:" + payload["nonce"])
            prior = OperationHistory.objects.filter(
                target_entity=MEAL_MENU_ENTITY,
                change_details__request_nonce=payload["nonce"],
            ).first()
            if prior:
                existing = MealMenu.objects.filter(pk=prior.target_record_id).first()
                if existing:
                    return MealMenuResult(existing, created=False, replay=True)
                raise MealMenuOperationError("この登録操作は処理済みですが、対象データを確認できません。")
            _advisory_lock(f"meal-menu-key:{target_date.isoformat()}:{meal_type}")
            existing = MealMenu.objects.filter(target_date=target_date, meal_type=meal_type).first()
            if existing:
                raise DuplicateMealMenuError(existing)
            meal_menu = MealMenu(
                target_date=target_date,
                meal_type=meal_type,
                menu_content=menu_content.strip(),
                notes=notes.strip(),
                source_document=None,
            )
            meal_menu.full_clean()
            meal_menu.save()
            _write_history(
                meal_menu_id=meal_menu.pk, actor=actor, operation=OperationHistory.OperationType.CREATE,
                before=None, after=_snapshot(meal_menu), nonce=payload["nonce"],
            )
            return MealMenuResult(meal_menu, created=True)
    except DuplicateMealMenuError:
        raise
    except IntegrityError as exc:
        existing = MealMenu.objects.filter(target_date=target_date, meal_type=meal_type).first()
        if existing:
            raise DuplicateMealMenuError(existing) from exc
        raise MealMenuOperationError("登録内容を保存できませんでした。変更は取り消されました。") from exc
    except DatabaseError as exc:
        raise MealMenuOperationError("監査履歴を含む保存に失敗しました。変更は取り消されました。") from exc


def edit_meal_menu(request, *, meal_menu_id, token, menu_content, notes=""):
    payload = _decode_token(request, token, operation="edit", meal_menu_id=int(meal_menu_id))
    if not isinstance(menu_content, str) or not menu_content.strip() or not isinstance(notes, str):
        raise MealMenuOperationError("料理名・内容を入力してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            target_date = MealMenu.objects.filter(pk=meal_menu_id).values_list("target_date", flat=True).first()
            if target_date is None:
                raise MealMenuOperationError("対象メニューがありません。")
            lock_notebook_publication_day(target_date)
            actor = _require_actor(request, "edit")
            _advisory_lock("meal-menu-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise MealMenuOperationError("この編集操作はすでに処理されています。")
            meal_menu = MealMenu.objects.select_for_update().get(pk=meal_menu_id)
            if meal_menu.updated_at.isoformat() != payload.get("updated_at"):
                raise MealMenuOperationError("画面表示後にメニューが変更されています。再読み込みしてください。")
            if _has_registered_references(meal_menu):
                raise MealMenuOperationError("食事記録等から参照中のメニューは編集できません。")
            before = _snapshot(meal_menu)
            meal_menu.menu_content = menu_content.strip()
            meal_menu.notes = notes.strip()
            meal_menu.full_clean()
            meal_menu.save()
            _write_history(
                meal_menu_id=meal_menu.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                before=before, after=_snapshot(meal_menu), nonce=payload["nonce"],
            )
            return meal_menu
    except MealMenu.DoesNotExist as exc:
        raise MealMenuOperationError("対象メニューがありません。") from exc
    except DatabaseError as exc:
        raise MealMenuOperationError("変更履歴を含む編集に失敗しました。変更は取り消されました。") from exc


def delete_meal_menu(request, *, meal_menu_id, token, confirmed):
    payload = _decode_token(request, token, operation="delete", meal_menu_id=int(meal_menu_id))
    if not confirmed:
        raise MealMenuOperationError("削除の確認が必要です。")
    _require_postgres()
    try:
        with transaction.atomic():
            target_date = MealMenu.objects.filter(pk=meal_menu_id).values_list("target_date", flat=True).first()
            if target_date is None:
                raise MealMenuOperationError("対象メニューがありません。")
            lock_notebook_publication_day(target_date)
            actor = _require_actor(request, "delete")
            _advisory_lock("meal-menu-request:" + payload["nonce"])
            if _nonce_used(payload["nonce"]):
                raise MealMenuOperationError("この削除操作はすでに処理されています。")
            meal_menu = MealMenu.objects.select_for_update().get(pk=meal_menu_id)
            if meal_menu.updated_at.isoformat() != payload.get("updated_at"):
                raise MealMenuOperationError("画面表示後にメニューが変更されています。再読み込みしてください。")
            if _has_registered_references(meal_menu):
                raise MealMenuOperationError("食事記録等から参照中のメニューは削除できません。")
            before = _snapshot(meal_menu)
            _write_history(
                meal_menu_id=meal_menu.pk, actor=actor, operation=OperationHistory.OperationType.DELETE,
                before=before, after=None, nonce=payload["nonce"],
            )
            meal_menu.delete()
    except MealMenu.DoesNotExist as exc:
        raise MealMenuOperationError("対象メニューがありません。") from exc
    except DatabaseError as exc:
        raise MealMenuOperationError("削除履歴を含む処理に失敗しました。変更は取り消されました。") from exc
