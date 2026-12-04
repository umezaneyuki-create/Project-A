"""No.10 daily bath plan derivation and all-or-nothing day assignment."""

import json
from datetime import date

from django.core import signing
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core.models import (
    BathPlan, BathSlot, FacilityCalendar, FacilityOperationVersion, FacilityUser,
    OperationHistory, SystemUser, VisitPlanChange,
)
from core.services.facility_user_management import applicable_weekly_plan
from core.services.notebooks import lock_notebook_publication_day
from core.services.staff_permissions import has_staff_permission
from core.services.visit_schedule import derive_daily_visit


DAY_TOKEN_SALT = "project-a.bath-plan-day"
DAY_LOCK_PREFIX = "project-a:no31:"
DELETE_EMPTY_REASON = "利用者の割当解除により利用者・担当職員とも未設定になったため"


class BathPlanError(Exception):
    """A bath plan cannot be safely read or saved."""


def lock_day(target_date):
    """Use the same transaction lock as No.31 so closure and No.10 serialize."""
    if connection.vendor != "postgresql":
        raise BathPlanError("日別入浴予定の排他制御を利用できません。")
    lock_notebook_publication_day(target_date)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"{DAY_LOCK_PREFIX}{target_date.isoformat()}"])


def _lock_slot_settings():
    from core.services.bath_slots import LOCK_ID
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK_ID])


def _actor(request, operation):
    if not has_staff_permission(request, "BATH_PLAN", operation):
        raise BathPlanError("入浴予定を操作する権限がありません。")
    try:
        return SystemUser.objects.get(
            pk=request.user.pk, account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
    except SystemUser.DoesNotExist as exc:
        raise BathPlanError("操作職員を確認できません。") from exc


def _slot_version(target_date, *, lock=False):
    rows = list(BathPlan.objects.filter(target_date=target_date).select_related("bath_slot").order_by("pk"))
    versions = {row.bath_slot.setting_version_id for row in rows}
    if len(versions) > 1:
        raise BathPlanError("同じ対象日の入浴予定で設定版が混在しています。保存を中止しました。")
    if versions:
        version_id = next(iter(versions))
        slots = list(BathSlot.objects.filter(setting_version_id=version_id).order_by("slot_number", "pk"))
        if not slots:
            raise BathPlanError("既存予定が参照する入浴枠設定を確認できません。")
        return version_id, slots, rows
    if lock:
        _lock_slot_settings()
    slots_qs = BathSlot.objects.filter(is_active=True).order_by("slot_number", "pk")
    slots = list(slots_qs)
    versions = {row.setting_version_id for row in slots}
    if len(versions) != 1:
        raise BathPlanError("有効な入浴枠設定が未登録または複数版です。入浴枠設定を確認してください。")
    return next(iter(versions)), slots, rows


def _open_for_date(target_date):
    from core.services.facility_operations import evaluate_facility_opening

    decision = evaluate_facility_opening(target_date)
    return decision.in_scope and decision.operating is True


def candidates_for_day(target_date):
    from core.models import VisitPlanChange
    candidates = []
    users = FacilityUser.objects.order_by("pk")
    for user in users:
        plan = derive_daily_visit(user, target_date)
        if (plan.status in {"基本利用", "追加利用"} and plan.bathing_preference == VisitPlanChange.BathingPreference.YES
                and not plan.review_required and plan.operating is True):
            candidates.append({
                "id": user.pk, "name": user.full_name, "kind": plan.status,
                "bathing_preference": plan.bathing_preference,
                "holiday_unconfirmed": plan.holiday_unconfirmed,
            })
    return candidates


def _snapshot(rows, version_id):
    return {
        "version": str(version_id),
        "rows": [
            {"id": row.pk, "slot_id": row.bath_slot_id,
             "facility_user_id": row.facility_user_id, "assigned_staff_id": row.assigned_staff_id,
             "updated_at": row.updated_at.isoformat()}
            for row in rows
        ],
    }


def issue_day_token(request, target_date, version_id, rows):
    return signing.dumps({
        "actor": int(request.user.pk), "day": target_date.isoformat(),
        "state": _snapshot(rows, version_id),
    }, salt=DAY_TOKEN_SALT)


def _read_day_token(token, request, target_date):
    try:
        data = signing.loads(token, salt=DAY_TOKEN_SALT, max_age=3600)
    except signing.BadSignature as exc:
        raise BathPlanError("画面の確認情報が無効か期限切れです。再読み込みしてください。") from exc
    if data.get("actor") != int(request.user.pk) or data.get("day") != target_date.isoformat():
        raise BathPlanError("対象日または操作者が画面表示後に変わっています。再読み込みしてください。")
    return data.get("state")


def _plan_snapshot(plan):
    return {
        "target_date": plan.target_date.isoformat(), "bath_slot_id": plan.bath_slot_id,
        "setting_version_id": str(plan.bath_slot.setting_version_id),
        "facility_user_id": plan.facility_user_id, "assigned_staff_id": plan.assigned_staff_id,
    }


def _write_history(plan_id, operation, before, after, actor, *, reason=""):
    details = {"before": before, "after": after}
    if reason:
        details["reason"] = reason
    OperationHistory.objects.create(
        target_entity="No.10", target_record_id=str(plan_id), operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
        operated_at=timezone.now(), change_details=details,
    )


def _has_bath_record_or_deleted_record(plan_id):
    from core.models import BathRecord, OperationHistory
    if BathRecord.objects.filter(bath_plan_id=plan_id).exists():
        return True
    return OperationHistory.objects.filter(
        target_entity="No.18", operation_type=OperationHistory.OperationType.DELETE,
        change_details__before__bath_plan_id=plan_id,
    ).exists()


def save_day_plan(request, *, target_date, posted_rows, state_token, confirm_deletions=False, operation_sequence=None):
    if target_date != timezone.localdate():
        raise BathPlanError("入浴予定の割当は当日分だけ確定できます。")
    try:
        submitted = json.loads(posted_rows)
    except (TypeError, ValueError) as exc:
        raise BathPlanError("入浴予定の入力内容を確認してください。") from exc
    if not isinstance(submitted, list):
        raise BathPlanError("入浴予定の入力内容を確認してください。")
    operations = None
    if operation_sequence is not None:
        if not isinstance(operation_sequence, str) or len(operation_sequence) > 100000:
            raise BathPlanError("仮操作情報の形式または件数を確認してください。")
        try:
            operations = json.loads(operation_sequence)
        except (TypeError, ValueError) as exc:
            raise BathPlanError("仮操作情報を確認してください。") from exc
        if not isinstance(operations, list) or len(operations) > 1000:
            raise BathPlanError("仮操作情報の形式または件数を確認してください。")
    try:
        with transaction.atomic():
            actor = _actor(request, "view")
            lock_day(target_date)
            # Match No.31's parent-row lock boundary; it also stabilizes candidate inputs.
            list(FacilityUser.objects.select_for_update().order_by("pk").values_list("pk", flat=True))
            if not _open_for_date(target_date):
                raise BathPlanError("対象日は休業日のため入浴予定を確定できません。")
            _lock_slot_settings()
            version_id, slots, current_rows = _slot_version(target_date)
            expected = _read_day_token(state_token, request, target_date)
            if expected != _snapshot(current_rows, version_id):
                raise BathPlanError("画面表示後に入浴予定が変更されています。最新の状態を再読み込みしてください。")
            current_by_slot = {row.bath_slot_id: row for row in current_rows}
            slot_map = {slot.pk: slot for slot in slots}
            if len({item.get("slot_id") for item in submitted if isinstance(item, dict)}) != len(submitted):
                raise BathPlanError("同じ入浴枠が重複して送信されています。")
            if any(not isinstance(item, dict) or item.get("slot_id") not in slot_map for item in submitted):
                raise BathPlanError("対象の入浴枠を確認できません。")
            submitted_by_slot = {item["slot_id"]: item for item in submitted}
            if set(submitted_by_slot) != set(slot_map):
                raise BathPlanError("全入浴枠の状態を確認できません。画面を再読み込みしてください。")
            candidate_map = {item["id"]: item for item in candidates_for_day(target_date)}
            staff_ids = set(SystemUser.objects.filter(
                account_type=SystemUser.AccountType.STAFF,
                account_status=SystemUser.AccountStatus.ENABLED,
                credential_status=SystemUser.CredentialStatus.REGULAR,
            ).values_list("pk", flat=True))
            desired = {}
            seen_users = set()
            for slot in slots:
                item = submitted_by_slot.get(slot.pk, {})
                user_raw, staff_raw = item.get("facility_user_id"), item.get("assigned_staff_id")
                try:
                    user_id = int(user_raw) if user_raw not in (None, "") else None
                    staff_id = int(staff_raw) if staff_raw not in (None, "") else None
                except (TypeError, ValueError) as exc:
                    raise BathPlanError("利用者または担当職員を確認してください。") from exc
                if user_id is not None:
                    current = current_by_slot.get(slot.pk)
                    if user_id not in candidate_map and not (current and current.facility_user_id == user_id):
                        raise BathPlanError("入浴希望者候補が変更されています。最新の候補を確認してください。")
                    if user_id in seen_users:
                        raise BathPlanError("同じ利用者を複数の枠へ割り当てることはできません。")
                    seen_users.add(user_id)
                if staff_id is not None and staff_id not in staff_ids:
                    current = current_by_slot.get(slot.pk)
                    if not current or current.assigned_staff_id != staff_id:
                        raise BathPlanError("担当職員が有効な職員ではありません。")
                desired[slot.pk] = (user_id, staff_id)
            for slot_id, current in current_by_slot.items():
                desired_pair = desired.get(slot_id, (None, None))
                if (current.facility_user_id, current.assigned_staff_id) != desired_pair and _has_bath_record_or_deleted_record(current.pk):
                    raise BathPlanError("入浴記録がある、または記録後に削除された枠は通常変更できません。")
            if operations is not None:
                simulated = {slot.pk: (current_by_slot[slot.pk].facility_user_id if slot.pk in current_by_slot else None) for slot in slots}
                for operation in operations:
                    if not isinstance(operation, dict):
                        raise BathPlanError("仮操作情報を確認してください。")
                    kind = operation.get("type")
                    fields = {"assign": {"type", "user_id", "to"}, "move": {"type", "user_id", "from", "to"}, "release": {"type", "user_id", "from"}}
                    if kind not in fields or set(operation) != fields[kind]:
                        raise BathPlanError("仮操作の種類を確認してください。")
                    user_id = operation["user_id"]
                    src, dst = operation.get("from"), operation.get("to")
                    if type(user_id) is not int or user_id <= 0 or any(type(x) is not int or x not in slot_map for x in (src, dst) if x is not None):
                        raise BathPlanError("仮操作の利用者または枠を確認してください。")
                    if (kind in {"move", "release"} and src is None) or (kind in {"move", "assign"} and dst is None) or (src is not None and src == dst):
                        raise BathPlanError("仮操作の移動元・移動先を確認してください。")
                    for slot_id in (src, dst):
                        plan = current_by_slot.get(slot_id)
                        if plan and _has_bath_record_or_deleted_record(plan.pk):
                            raise BathPlanError("入浴記録がある、または記録後に削除された枠は通常変更できません。")
                    if kind in {"move", "release"} and simulated[src] != user_id:
                        raise BathPlanError("仮操作の移動元の利用者が一致しません。")
                    if kind == "assign" and (user_id not in candidate_map or user_id in simulated.values()):
                        raise BathPlanError("入浴希望者候補または割当状態を確認してください。")
                    if kind in {"assign", "move"} and simulated[dst] is not None:
                        raise BathPlanError("この入浴枠には別の利用者が割り当てられています。移動する場合は、先に現在の利用者の割当を解除してください。")
                    if kind == "move" and user_id not in candidate_map:
                        raise BathPlanError("入浴希望者候補が変更されています。最新の候補を確認してください。")
                    if src is not None:
                        simulated[src] = None
                    if dst is not None:
                        simulated[dst] = user_id
                if any(simulated[slot_id] != pair[0] for slot_id, pair in desired.items()):
                    raise BathPlanError("仮操作と最終割当状態が一致しません。")
            changed_ops = set()
            deletions = []
            for slot_id, (user_id, staff_id) in desired.items():
                current = current_by_slot.get(slot_id)
                before_pair = (current.facility_user_id, current.assigned_staff_id) if current else (None, None)
                if before_pair == (user_id, staff_id):
                    continue
                if operations is None and current and current.facility_user_id and user_id not in (None, current.facility_user_id):
                    # Moving directly into a user-occupied slot is prohibited.
                    if current.facility_user_id != user_id:
                        raise BathPlanError("移動先に別の利用者が割り当てられています。自動入替はできません。")
                if current is None:
                    changed_ops.add("create")
                elif user_id is None and staff_id is None:
                    changed_ops.add("delete")
                    deletions.append(slot_id)
                else:
                    changed_ops.add("edit")
            if changed_ops and not any(has_staff_permission(request, "BATH_PLAN", op) for op in changed_ops):
                raise BathPlanError("入浴予定の変更権限がありません。")
            for operation in changed_ops:
                if not has_staff_permission(request, "BATH_PLAN", operation):
                    raise BathPlanError("今回の変更内容に必要な権限がありません。")
            if deletions and not confirm_deletions:
                raise BathPlanError("利用者・担当職員とも未設定になる枠の削除を確認してください。")
            current_users = {row.facility_user_id: row.bath_slot_id for row in current_rows if row.facility_user_id}
            for slot_id, (user_id, _staff_id) in desired.items():
                if user_id and user_id in current_users and current_users[user_id] != slot_id:
                    old_desired = desired.get(current_users[user_id], (None, None))[0]
                    if old_desired == user_id:
                        raise BathPlanError("移動元の利用者を解除してから確定してください。")
            # Release changed users before applying final assignments. Keep original
            # snapshots for a single audit per final change; all writes are atomic.
            before_by_slot = {row.bath_slot_id: _plan_snapshot(row) for row in current_rows}
            original_pairs = {row.bath_slot_id: (row.facility_user_id, row.assigned_staff_id) for row in current_rows}
            original_ids = {row.bath_slot_id: row.pk for row in current_rows}
            deleted_slots = set()
            for row in current_rows:
                if not row.facility_user_id or desired[row.bath_slot_id][0] == row.facility_user_id:
                    continue
                final_user_id, final_staff_id = desired[row.bath_slot_id]
                if final_user_id is None and final_staff_id is None:
                    row.delete()
                    deleted_slots.add(row.bath_slot_id)
                else:
                    row.facility_user_id = None
                    # No.10 forbids two empty IDs even inside the transaction.
                    # The authorized actor is temporary only; final staff is set below.
                    row.assigned_staff_id = row.assigned_staff_id or final_staff_id or actor.pk
                    row.save(update_fields=("facility_user", "assigned_staff", "updated_at"))
            for slot in slots:
                current = current_by_slot.get(slot.pk)
                user_id, staff_id = desired[slot.pk]
                before_pair = original_pairs.get(slot.pk, (None, None))
                if before_pair == (user_id, staff_id):
                    continue
                before = before_by_slot.get(slot.pk)
                if slot.pk in deleted_slots:
                    _write_history(original_ids[slot.pk], OperationHistory.OperationType.DELETE, before, None, actor,
                                   reason=DELETE_EMPTY_REASON)
                    continue
                if user_id is None and staff_id is None:
                    if current:
                        pk = current.pk
                        deletion_reason = (DELETE_EMPTY_REASON if current.facility_user_id
                                           else "担当職員の割当解除により利用者・担当職員とも未設定になったため")
                        current.delete()
                        _write_history(pk, OperationHistory.OperationType.DELETE, before, None, actor,
                                       reason=deletion_reason)
                    continue
                if current:
                    current.facility_user_id, current.assigned_staff_id = user_id, staff_id
                    current.save(update_fields=("facility_user", "assigned_staff", "updated_at"))
                    operation = OperationHistory.OperationType.UPDATE
                else:
                    current = BathPlan.objects.create(
                        target_date=target_date, bath_slot=slot,
                        facility_user_id=user_id, assigned_staff_id=staff_id,
                    )
                    operation = OperationHistory.OperationType.CREATE
                _write_history(current.pk, operation, before, _plan_snapshot(current), actor)
            return True
    except BathPlanError:
        raise
    except IntegrityError as exc:
        raise BathPlanError("入浴予定が他の操作と競合しました。最新の状態を再読み込みしてください。") from exc
    except Exception as exc:
        raise BathPlanError("入浴予定またはNo.29履歴を確定できませんでした。変更は取り消されました。") from exc


def release_user_assignment(target_date, facility_user, *, actor, reason):
    """Clear today's No.10 user assignment after an approved No.9 change."""
    if target_date != timezone.localdate():
        return 0
    lock_day(target_date)
    rows = list(BathPlan.objects.select_for_update().select_related("bath_slot").filter(
        target_date=target_date, facility_user=facility_user,
    ).order_by("pk"))
    if any(_has_bath_record_or_deleted_record(row.pk) for row in rows):
        raise BathPlanError("入浴記録がある、または記録後に削除された枠は通常変更できません。")
    for row in rows:
        before = _plan_snapshot(row)
        if row.assigned_staff_id is None:
            row_id = row.pk
            row.delete()
            _write_history(row_id, OperationHistory.OperationType.DELETE, before, None, actor,
                           reason=DELETE_EMPTY_REASON)
        else:
            row.facility_user = None
            row.save(update_fields=("facility_user", "updated_at"))
            _write_history(row.pk, OperationHistory.OperationType.UPDATE, before, _plan_snapshot(row), actor, reason=reason)
    return len(rows)


def delete_day_plans_for_closure(target_date, *, actor, reason="当日緊急休業化に伴う削除"):
    lock_day(target_date)
    rows = list(BathPlan.objects.select_for_update().select_related("bath_slot").filter(
        target_date=target_date,
    ).order_by("pk"))
    for row in rows:
        before = _plan_snapshot(row)
        record_id = row.pk
        row.delete()
        _write_history(record_id, OperationHistory.OperationType.DELETE, before, None, actor, reason=reason)
    return len(rows)


def day_display(target_date):
    version_id, slots, rows = _slot_version(target_date)
    by_slot = {row.bath_slot_id: row for row in rows}
    return version_id, slots, by_slot, candidates_for_day(target_date)
