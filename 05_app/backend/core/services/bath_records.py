"""Transactional No.18 bathing record operations for A-1."""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core.models import (
    BathPlan, BathRecord, FacilityUser, OperationHistory,
    SystemSetting, SystemUser,
)
from core.services.bath_plans import BathPlanError, _open_for_date, lock_day
from core.services.facility_user_management import derive_facility_user_status
from core.services.visit_schedule import derive_daily_visit
from core.services.staff_permissions import has_staff_permission


PUBLISH_DEFAULT_CODE = "BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"


class BathRecordError(Exception):
    """A No.18 operation cannot be safely completed."""


def _actor(request, operation):
    if not has_staff_permission(request, "BATH_RECORD", operation):
        raise BathRecordError("この入浴記録操作を実行する権限がありません。")
    try:
        return SystemUser.objects.get(
            pk=request.user.pk,
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
    except SystemUser.DoesNotExist as exc:
        raise BathRecordError("操作職員を確認できません。") from exc


def _lock_day_and_users(target_date):
    if connection.vendor != "postgresql":
        raise BathRecordError("入浴記録の競合保護を利用できません。")
    try:
        lock_day(target_date)
    except BathPlanError as exc:
        raise BathRecordError(str(exc)) from exc
    # Same No.4 parent-row boundary and ordering as No.31 / No.10.
    list(FacilityUser.objects.select_for_update().order_by("pk").values_list("pk", flat=True))


def _record_snapshot(record):
    return {
        "bath_plan_id": record.bath_plan_id,
        "recorded_by_id": record.recorded_by_id,
        "implementation_status": record.implementation_status,
        "started_at": record.started_at.isoformat() if record.started_at else None,
        "ended_at": record.ended_at.isoformat() if record.ended_at else None,
        "not_performed_reason": record.not_performed_reason,
        "skin_status": record.skin_status,
        "special_note": record.special_note,
        "special_note_publish_status": record.special_note_publish_status,
        "confirmation_status": record.confirmation_status,
        "confirmed_by_id": record.confirmed_by_id,
        "confirmed_at": record.confirmed_at.isoformat() if record.confirmed_at else None,
        "confirmation_comment": record.confirmation_comment,
        "confirmation_comment_publish_status": record.confirmation_comment_publish_status,
    }


def _history(record, actor, operation, before, after, *, reason="", extra=None):
    details = {"before": before, "after": after}
    if reason:
        details["reason"] = reason
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity="No.18", target_record_id=str(record.pk), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
        operated_at=timezone.now(), change_details=details,
    )


def _publish_default():
    try:
        setting = SystemSetting.objects.get(setting_code=PUBLISH_DEFAULT_CODE, is_active=True)
    except SystemSetting.DoesNotExist as exc:
        raise BathRecordError("入浴記録の特記事項公開初期値が未登録または無効です。設定を確認してください。") from exc
    except Exception as exc:
        raise BathRecordError("入浴記録の特記事項公開初期値を確認できません。") from exc
    if setting.setting_category != "公開初期値" or setting.setting_value not in BathRecord.PublishStatus.values:
        raise BathRecordError("入浴記録の特記事項公開初期値が不正です。設定を確認してください。")
    return setting.setting_value


def _open_for_day(target_date):
    return _open_for_date(target_date)


def _validate_payload(*, status, started_at, ended_at, reason, skin_status, special_note):
    if status not in BathRecord.ImplementationStatus.values:
        raise BathRecordError("実施状態を選択してください。")
    if status == BathRecord.ImplementationStatus.PERFORMED:
        if started_at is None or ended_at is None:
            raise BathRecordError("実施の場合は開始・終了時刻を入力してください。")
        reason = ""
    else:
        if not reason or not reason.strip():
            raise BathRecordError("未実施理由を入力してください。")
        started_at = ended_at = None
    if skin_status not in (None, "", *BathRecord.SkinStatus.values):
        raise BathRecordError("皮膚状態を確認してください。")
    skin_status = skin_status or None
    if skin_status == BathRecord.SkinStatus.ABNORMAL and not (special_note or "").strip():
        raise BathRecordError("皮膚状態が異常ありの場合は特記事項を入力してください。")
    return status, started_at, ended_at, (reason or "").strip(), skin_status, (special_note or "").strip()


def _load_plan_for_today(plan_id):
    try:
        return (BathPlan.objects.select_for_update(of=("self",)).select_related("facility_user", "assigned_staff", "bath_slot")
                .get(pk=plan_id, target_date=timezone.localdate()))
    except BathPlan.DoesNotExist as exc:
        raise BathRecordError("本日の入浴予定がありません。") from exc


def create_record(request, *, plan_id, implementation_status, started_at=None, ended_at=None,
                  not_performed_reason="", skin_status=None, special_note=""):
    today = timezone.localdate()
    status, started_at, ended_at, reason, skin_status, special_note = _validate_payload(
        status=implementation_status, started_at=started_at, ended_at=ended_at,
        reason=not_performed_reason, skin_status=skin_status, special_note=special_note,
    )
    try:
        with transaction.atomic():
            actor = _actor(request, "create")
            _lock_day_and_users(today)
            plan = _load_plan_for_today(plan_id)
            if not plan.facility_user_id or not plan.assigned_staff_id:
                raise BathRecordError("利用者と担当職員の両方が設定された入浴予定だけ記録できます。")
            if plan.assigned_staff_id != actor.pk:
                raise BathRecordError("入浴予定の担当職員本人だけが記録できます。")
            if derive_facility_user_status(plan.facility_user, today) != "利用中":
                raise BathRecordError("本日のNo.4利用可能期間外のため、入浴記録を作成できません。")
            daily_visit = derive_daily_visit(plan.facility_user, today)
            if daily_visit.status in {"当日欠席", "休業", "対象外", "来所予定なし", "予定欠席"}:
                raise BathRecordError("本日の来所予定がないため、入浴記録を作成できません。")
            if not _open_for_day(today):
                raise BathRecordError("施設が当日休業のため、入浴記録を作成できません。")
            if BathRecord.objects.filter(bath_plan=plan).exists():
                raise BathRecordError("この入浴予定には入浴記録が既にあります。")
            publish_status = _publish_default()
            record = BathRecord.objects.create(
                bath_plan=plan, recorded_by=actor, implementation_status=status,
                started_at=started_at, ended_at=ended_at, not_performed_reason=reason,
                skin_status=skin_status, special_note=special_note,
                special_note_publish_status=publish_status,
                confirmation_status=BathRecord.ConfirmationStatus.UNCONFIRMED,
                confirmation_comment_publish_status=BathRecord.PublishStatus.PRIVATE,
            )
            _history(record, actor, OperationHistory.OperationType.CREATE, None, _record_snapshot(record))
            return record
    except IntegrityError as exc:
        raise BathRecordError("この入浴予定には入浴記録が既にあります。") from exc


def edit_record(request, *, record_id, implementation_status, started_at=None, ended_at=None,
                not_performed_reason="", skin_status=None, special_note="", confirmation_comment=""):
    with transaction.atomic():
        actor = _actor(request, "edit") if has_staff_permission(request, "BATH_RECORD", "edit") else _actor(request, "confirm")
        record = BathRecord.objects.select_related("bath_plan").get(pk=record_id)
        _lock_day_and_users(record.bath_plan.target_date)
        record = BathRecord.objects.select_for_update(of=("self",)).select_related("bath_plan", "recorded_by", "confirmed_by").get(pk=record_id)
        if record.recorded_by_id != actor.pk:
            if not has_staff_permission(request, "BATH_RECORD", "confirm"):
                raise BathRecordError("入浴記録は記録職員本人または確認権限者が訂正できます。")
        before = _record_snapshot(record)
        was_confirmed = record.confirmation_status == BathRecord.ConfirmationStatus.CONFIRMED
        if was_confirmed and record.special_note and not (special_note or "").strip():
            special_note = f"{actor.full_name}により特記事項が削除されました。"
        payload = _validate_payload(
            status=implementation_status, started_at=started_at, ended_at=ended_at,
            reason=not_performed_reason, skin_status=skin_status, special_note=special_note,
        )
        status, started_at, ended_at, reason, skin_status, special_note = payload
        note_changed = record.special_note != special_note
        changed = any((
            record.implementation_status != status, record.started_at != started_at,
            record.ended_at != ended_at, record.not_performed_reason != reason,
            record.skin_status != skin_status, note_changed,
            record.confirmation_comment != (confirmation_comment or "").strip(),
        ))
        if not changed:
            return record
        record.implementation_status = status
        record.started_at, record.ended_at = started_at, ended_at
        record.not_performed_reason, record.skin_status = reason, skin_status
        record.special_note = special_note
        record.confirmation_comment = (confirmation_comment or "").strip()
        if note_changed and record.confirmation_status == BathRecord.ConfirmationStatus.CONFIRMED:
            record.confirmation_status = BathRecord.ConfirmationStatus.UNCONFIRMED
            record.confirmed_by = None
            record.confirmed_at = None
            record.special_note_publish_status = BathRecord.PublishStatus.PRIVATE
            record.confirmation_comment_publish_status = BathRecord.PublishStatus.PRIVATE
        try:
            record.full_clean()
        except ValidationError as exc:
            raise BathRecordError("入力内容が入浴記録の条件と一致しません。") from exc
        record.save()
        _history(record, actor, OperationHistory.OperationType.UPDATE, before, _record_snapshot(record),
                 extra={"previous_confirmed_by_id": before["confirmed_by_id"],
                        "previous_confirmed_at": before["confirmed_at"]})
        return record


def confirm_record(request, *, record_id, confirmation_comment=""):
    with transaction.atomic():
        actor = _actor(request, "confirm")
        record = BathRecord.objects.select_related("bath_plan").get(pk=record_id)
        _lock_day_and_users(record.bath_plan.target_date)
        record = BathRecord.objects.select_for_update(of=("self",)).select_related("bath_plan").get(pk=record_id)
        if record.confirmation_status == BathRecord.ConfirmationStatus.CONFIRMED:
            raise BathRecordError("この入浴記録は既に確認済みです。")
        before = _record_snapshot(record)
        record.confirmation_status = BathRecord.ConfirmationStatus.CONFIRMED
        record.confirmed_by = actor
        record.confirmed_at = timezone.now()
        record.confirmation_comment = (confirmation_comment or "").strip()
        record.confirmation_comment_publish_status = BathRecord.PublishStatus.PRIVATE
        try:
            record.full_clean()
        except ValidationError as exc:
            raise BathRecordError("確認内容を保存できません。") from exc
        record.save()
        _history(record, actor, OperationHistory.OperationType.CONFIRM, before, _record_snapshot(record))
        return record


def change_publication(request, *, record_id, special_note_publish_status, confirmation_comment_publish_status="非公開"):
    with transaction.atomic():
        actor = _actor(request, "publish")
        record = BathRecord.objects.select_related("bath_plan").get(pk=record_id)
        _lock_day_and_users(record.bath_plan.target_date)
        record = BathRecord.objects.select_for_update(of=("self",)).get(pk=record_id)
        if special_note_publish_status not in BathRecord.PublishStatus.values:
            raise BathRecordError("公開状態を確認してください。")
        if confirmation_comment_publish_status not in BathRecord.PublishStatus.values:
            raise BathRecordError("確認コメントの公開状態を確認してください。")
        before = _record_snapshot(record)
        if (record.special_note_publish_status == special_note_publish_status
                and record.confirmation_comment_publish_status == confirmation_comment_publish_status):
            return record
        record.special_note_publish_status = special_note_publish_status
        record.confirmation_comment_publish_status = confirmation_comment_publish_status
        try:
            record.full_clean()
        except ValidationError as exc:
            raise BathRecordError("公開状態を保存できません。") from exc
        record.save(update_fields=("special_note_publish_status", "confirmation_comment_publish_status", "updated_at"))
        _history(record, actor, OperationHistory.OperationType.UPDATE, before, _record_snapshot(record))
        return record


def delete_record(request, *, record_id, reason):
    if not reason or not reason.strip():
        raise BathRecordError("誤記録の削除理由を入力してください。")
    with transaction.atomic():
        actor = _actor(request, "delete")
        record = BathRecord.objects.select_related("bath_plan", "recorded_by", "confirmed_by").get(pk=record_id)
        _lock_day_and_users(record.bath_plan.target_date)
        record = BathRecord.objects.select_for_update(of=("self",)).select_related("bath_plan", "recorded_by", "confirmed_by").get(pk=record_id)
        if record.photos.exists():
            raise BathRecordError("写真が参照している入浴記録は削除できません。")
        # Fail closed if a future No.26 model is present but its state cannot be checked.
        from django.apps import apps
        for model in apps.get_models():
            if str(model._meta.verbose_name).replace("－", "-" ) != "連絡帳-入浴関連":
                continue
            links = [f for f in model._meta.get_fields() if getattr(f, "concrete", False)
                     and getattr(f, "is_relation", False) and getattr(f, "remote_field", None)
                     and f.remote_field.model is BathRecord]
            if not links:
                raise BathRecordError("No.26との連携状態を確認できないため削除を保留しました。")
            state = next((f.name for f in model._meta.get_fields() if getattr(f, "concrete", False)
                          and f.name in {"confirmation_status", "publish_status", "publication_status"}), None)
            if state is None:
                raise BathRecordError("No.26の確認・公開状態を確認できないため削除を保留しました。")
            relation = model._base_manager.filter(**{f"{links[0].name}_id": record.pk})
            if relation.exclude(**{state: "未確認"}).exists():
                raise BathRecordError("確認済みまたは公開済みのNo.26連携があるため削除できません。")
        snapshot = _record_snapshot(record)
        snapshot.update({"recorded_at": record.recorded_at.isoformat(), "created_at": record.created_at.isoformat()})
        record_id = record.pk
        record.delete()
        OperationHistory.objects.create(
            target_entity="No.18", target_record_id=str(record_id),
            operation_type=OperationHistory.OperationType.DELETE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
            operated_at=timezone.now(), change_details={"before": snapshot, "after": None,
                                                        "reason": reason.strip()},
        )
        return record_id

