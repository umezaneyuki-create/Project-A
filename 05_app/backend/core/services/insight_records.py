"""Transactional No.23 staff insight operations with classification access."""

from datetime import date
from hashlib import sha256
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Max
from django.utils import timezone

from core.models import FacilityCalendar, FacilityUser, MealMenu, OperationHistory, OtherRecord, SystemSetting, SystemUser
from core.services.facility_user_management import derive_facility_user_status
from core.services.visit_schedule import derive_daily_visit
from core.services.notebooks import lock_notebook_publication_day, require_notebook_delete_allowed
from core.services.staff_permissions import has_staff_permission


INSIGHT_TOKEN_SALT = "project-a.insight-record-operation"
INSIGHT_TOKEN_MAX_AGE_SECONDS = 1800
INSIGHT_ENTITY = "No.23"
INSIGHT_PUBLISH_CODES = {
    OtherRecord.RecordCategory.HEALTH: "HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
    OtherRecord.RecordCategory.MEAL: "MEAL_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
    OtherRecord.RecordCategory.OTHER: "OTHER_RECORD_PUBLISH_STATUS",
}
CLASSIFICATION_FUNCTIONS = {
    OtherRecord.RecordCategory.HEALTH: ("HEALTH_RECORD",),
    OtherRecord.RecordCategory.MEAL: ("MEAL_RECORD",),
    OtherRecord.RecordCategory.OTHER: (),
}


class InsightOperationError(Exception):
    """An insight operation cannot safely be completed."""


def has_insight_permission(request, category, operation):
    if category not in OtherRecord.RecordCategory.values:
        return False
    try:
        if not has_staff_permission(request, "OTHER_RECORD", operation):
            return False
        return all(has_staff_permission(request, code, operation)
                   for code in CLASSIFICATION_FUNCTIONS[category])
    except Exception:
        return False


def allowed_categories(request, operation):
    return [category for category in OtherRecord.RecordCategory.values
            if has_insight_permission(request, category, operation)]


def _require_permission(request, category, operation):
    if not has_insight_permission(request, category, operation):
        raise InsightOperationError("この分類の気づき記録を操作する権限がありません。")


def _require_postgres():
    if connection.vendor != "postgresql":
        raise InsightOperationError("気づき記録に必要なDB競合保護を利用できません。")


def _lock(value):
    key = int.from_bytes(sha256(value.encode("utf-8")).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def _actor(request, category, operation):
    _require_permission(request, category, operation)
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise InsightOperationError("操作職員を確認できません。") from exc


def _initial_publish_status(category):
    code = INSIGHT_PUBLISH_CODES.get(category)
    if not code:
        raise InsightOperationError("公開初期値の設定を確認できません。")
    try:
        setting = SystemSetting.objects.get(setting_code=code, is_active=True)
    except SystemSetting.DoesNotExist as exc:
        raise InsightOperationError("この分類の公開初期値が未設定です。設定を確認してください。") from exc
    except Exception as exc:
        raise InsightOperationError("この分類の公開初期値を確認できません。") from exc
    if setting.setting_category != "公開初期値" or setting.setting_value not in OtherRecord.PublishStatus.values:
        raise InsightOperationError("この分類の公開初期値が不正です。設定を確認してください。")
    return setting.setting_value


def _snapshot(record):
    return {
        "record_category": record.record_category,
        "meal_menu_id": record.meal_menu_id,
        "facility_user_id": record.facility_user_id,
        "recorder_id": record.recorder_id,
        "content": record.content,
        "publish_status": record.publish_status,
        "confirmation_status": record.confirmation_status,
        "confirmer_id": record.confirmer_id,
        "confirmed_at": record.confirmed_at.isoformat() if record.confirmed_at else None,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


def _write_history(*, record_id, actor, operation, before, after, nonce, extra=None):
    details = {"before": before, "after": after, "request_nonce": nonce}
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity=INSIGHT_ENTITY,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details=details,
    )


def _nonce_seen(nonce):
    return OperationHistory.objects.filter(
        target_entity=INSIGHT_ENTITY, change_details__request_nonce=nonce,
    ).exists()


def _history_cutoff(record_id):
    return OperationHistory.objects.filter(
        target_entity=INSIGHT_ENTITY, target_record_id=str(record_id),
    ).aggregate(value=Max("pk"))["value"] or 0


def issue_insight_create_token(*, actor_id, facility_user_id, categories, target_date=None):
    target_date = target_date or timezone.localdate()
    return signing.dumps({
        "actor_id": int(actor_id), "facility_user_id": int(facility_user_id),
        "categories": list(categories), "target_date": target_date.isoformat(),
        "operation": "create", "nonce": uuid4().hex,
    }, salt=INSIGHT_TOKEN_SALT)


def issue_insight_record_token(*, actor_id, record, operation):
    if operation not in ("edit", "confirm", "publish", "delete"):
        raise ValueError("Unsupported insight operation")
    return signing.dumps({
        "actor_id": int(actor_id), "facility_user_id": record.facility_user_id,
        "category": record.record_category, "meal_menu_id": record.meal_menu_id,
        "record_id": record.pk, "operation": operation, "nonce": uuid4().hex,
        "history_cutoff": _history_cutoff(record.pk),
    }, salt=INSIGHT_TOKEN_SALT)


def _decode(request, token, operation, record_id=None):
    try:
        payload = signing.loads(token, salt=INSIGHT_TOKEN_SALT, max_age=INSIGHT_TOKEN_MAX_AGE_SECONDS)
        if payload.get("actor_id") != int(request.user.pk) or payload.get("operation") != operation:
            raise signing.BadSignature("insight token mismatch")
        if record_id is not None and payload.get("record_id") != int(record_id):
            raise signing.BadSignature("insight record mismatch")
        int(payload["nonce"], 16)
        if operation == "create":
            if not isinstance(payload.get("categories"), list) or not isinstance(payload.get("target_date"), str):
                raise signing.BadSignature("invalid categories")
        elif int(payload["history_cutoff"]) < 0:
            raise signing.BadSignature("invalid history cutoff")
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise InsightOperationError("画面が古いか、送信内容を確認できません。再読み込みしてください。") from exc


def _lock_and_get_record(payload):
    record_hint = OtherRecord.objects.filter(pk=payload["record_id"]).values_list("created_at", flat=True).first()
    if record_hint is None:
        raise InsightOperationError("対象記録を確認できません。")
    lock_notebook_publication_day(timezone.localdate(record_hint))
    try:
        record = OtherRecord.objects.select_for_update().get(pk=payload["record_id"])
    except OtherRecord.DoesNotExist as exc:
        raise InsightOperationError("対象記録を確認できません。") from exc
    if (record.facility_user_id != payload.get("facility_user_id")
            or record.record_category != payload.get("category")
            or record.meal_menu_id != payload.get("meal_menu_id")):
        raise InsightOperationError("対象記録が画面表示後に変更されています。再読み込みしてください。")
    if OperationHistory.objects.filter(
        target_entity=INSIGHT_ENTITY, target_record_id=str(record.pk), pk__gt=payload["history_cutoff"],
    ).exists():
        raise InsightOperationError("画面表示後に記録が変更されています。再読み込みしてください。")
    return record


def create_insight(request, *, token, target_date=None, record_category, meal_menu_id, content):
    payload = _decode(request, token, "create")
    today = timezone.localdate()
    target_date = target_date or today
    if target_date != today or payload.get("target_date") != today.isoformat():
        raise InsightOperationError("新規登録は当日の来所予定者に限られます。")
    if (record_category not in OtherRecord.RecordCategory.values
            or record_category not in payload["categories"]
            or not isinstance(content, str) or not content.strip()):
        raise InsightOperationError("記録分類と記録内容を確認してください。")
    if record_category == OtherRecord.RecordCategory.MEAL:
        if meal_menu_id in (None, ""):
            raise InsightOperationError("対象の食事メニューを選択してください。")
        try:
            meal_menu_id = int(meal_menu_id)
        except (TypeError, ValueError) as exc:
            raise InsightOperationError("対象の食事メニューを確認してください。") from exc
    elif meal_menu_id not in (None, ""):
        raise InsightOperationError("健康・その他分類では食事メニューを指定できません。")

    _require_postgres()
    try:
        with transaction.atomic():
            lock_notebook_publication_day(timezone.localdate())
            actor = _actor(request, record_category, "create")
            _lock("insight-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise InsightOperationError("この記録操作はすでに処理されています。")
            facility_user = FacilityUser.objects.select_for_update().get(pk=payload["facility_user_id"])
            if derive_facility_user_status(facility_user, today) != "利用中":
                raise InsightOperationError("対象利用者は本日のNo.4利用可能期間外です。")
            if FacilityCalendar.objects.filter(
                    target_date=today, day_type=FacilityCalendar.DayType.CLOSED).exists():
                raise InsightOperationError("施設が当日休業のため、記録を登録できません。")
            if derive_daily_visit(facility_user, today).status not in {"基本利用", "追加利用"}:
                raise InsightOperationError("対象利用者は本日の来所予定者ではありません。")
            menu = None
            if record_category == OtherRecord.RecordCategory.MEAL:
                menu = MealMenu.objects.select_for_update().filter(pk=meal_menu_id).first()
                if menu is None or menu.target_date != today:
                    raise InsightOperationError("本日の登録済み食事メニューを選択してください。")
            publish_status = _initial_publish_status(record_category)
            record = OtherRecord.objects.create(
                record_category=record_category, meal_menu=menu, facility_user=facility_user, recorder=actor,
                content=content.strip(), publish_status=publish_status,
                confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED,
                confirmer=None, confirmed_at=None,
            )
            if menu is not None and timezone.localdate(record.created_at) != menu.target_date:
                raise InsightOperationError("食事メニューの対象日と記録日が一致しません。")
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CREATE,
                           before=None, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except InsightOperationError:
        raise
    except FacilityUser.DoesNotExist as exc:
        raise InsightOperationError("対象利用者を確認できません。") from exc
    except IntegrityError as exc:
        raise InsightOperationError("気づき記録を保存できませんでした。") from exc
    except DatabaseError as exc:
        raise InsightOperationError("気づき記録と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def correct_insight(request, *, record_id, token, content):
    payload = _decode(request, token, "edit", record_id)
    if not isinstance(content, str) or not content.strip():
        raise InsightOperationError("記録内容を入力してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _actor(request, payload["category"], "edit")
            _lock("insight-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise InsightOperationError("この訂正操作はすでに処理されています。")
            record = _lock_and_get_record(payload)
            before = _snapshot(record)
            normalized = content.strip()
            if record.content == normalized:
                return record
            record.content = normalized
            record.publish_status = OtherRecord.PublishStatus.PRIVATE
            if record.confirmation_status == OtherRecord.ConfirmationStatus.CONFIRMED:
                record.confirmation_status = OtherRecord.ConfirmationStatus.UNCONFIRMED
                record.confirmer = None
                record.confirmed_at = None
            record.save(update_fields=("content", "publish_status", "confirmation_status", "confirmer", "confirmed_at"))
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                           before=before, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except InsightOperationError:
        raise
    except DatabaseError as exc:
        raise InsightOperationError("訂正と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def confirm_insight(request, *, record_id, token):
    payload = _decode(request, token, "confirm", record_id)
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _actor(request, payload["category"], "confirm")
            _lock("insight-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise InsightOperationError("この確認操作はすでに処理されています。")
            record = _lock_and_get_record(payload)
            if record.confirmation_status != OtherRecord.ConfirmationStatus.UNCONFIRMED:
                raise InsightOperationError("未確認の記録だけ確認できます。")
            before = _snapshot(record)
            record.confirmation_status = OtherRecord.ConfirmationStatus.CONFIRMED
            record.confirmer = actor
            record.confirmed_at = timezone.now()
            record.save(update_fields=("confirmation_status", "confirmer", "confirmed_at"))
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.CONFIRM,
                           before=before, after=_snapshot(record), nonce=payload["nonce"])
            return record
    except InsightOperationError:
        raise
    except DatabaseError as exc:
        raise InsightOperationError("確認と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def change_insight_publication(request, *, record_id, token, publish_status):
    payload = _decode(request, token, "publish", record_id)
    if publish_status not in OtherRecord.PublishStatus.values:
        raise InsightOperationError("公開状態を確認してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _actor(request, payload["category"], "publish")
            _lock("insight-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise InsightOperationError("この公開変更はすでに処理されています。")
            record = _lock_and_get_record(payload)
            if record.publish_status == publish_status:
                return record
            before = _snapshot(record)
            record.publish_status = publish_status
            record.save(update_fields=("publish_status",))
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.UPDATE,
                           before=before, after=_snapshot(record), nonce=payload["nonce"],
                           extra={"publication_only": True})
            return record
    except InsightOperationError:
        raise
    except DatabaseError as exc:
        raise InsightOperationError("公開状態と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def _require_no_notebook_impact_clear(record):
    return require_notebook_delete_allowed(
        facility_user_id=record.facility_user_id,
        target_date=timezone.localdate(record.created_at),
        error_type=InsightOperationError,
    )


def delete_insight(request, *, record_id, token, reason):
    payload = _decode(request, token, "delete", record_id)
    if not isinstance(reason, str) or not reason.strip():
        raise InsightOperationError("誤登録理由を入力してください。")
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _actor(request, payload["category"], "delete")
            _lock("insight-request:" + payload["nonce"])
            if _nonce_seen(payload["nonce"]):
                raise InsightOperationError("この削除操作はすでに処理されています。")
            record = _lock_and_get_record(payload)
            notebook_state = _require_no_notebook_impact_clear(record)
            _write_history(record_id=record.pk, actor=actor, operation=OperationHistory.OperationType.DELETE,
                           before=_snapshot(record), after=None, nonce=payload["nonce"],
                           extra={"reason": reason.strip(), "notebook_state": notebook_state})
            record.delete()
    except InsightOperationError:
        raise
    except DatabaseError as exc:
        raise InsightOperationError("削除と監査履歴の保存に失敗しました。変更は取り消されました。") from exc


def visible_insights(request, target_date):
    if not isinstance(target_date, date):
        raise InsightOperationError("対象日を確認できません。")
    categories = allowed_categories(request, "view")
    if not categories:
        return []
    return list(OtherRecord.objects.filter(
        record_category__in=categories, created_at__date=target_date,
    ).select_related("facility_user", "meal_menu", "recorder", "confirmer").order_by("created_at", "pk"))
