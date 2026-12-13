"""Fail-closed staff account and role management for the A-4 screens."""

from __future__ import annotations

import hashlib
import json
import secrets

from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS, LOGIN_ALPHABET, OPERATION_FIELDS
from core.models import FunctionPermission, OperationHistory, PermissionRole, SystemUser
from core.services.staff_permissions import has_staff_permission


MANAGEMENT_LOCK_ID = 0x50524A4100000002
FUNCTION_CODES = tuple(FunctionPermission.BusinessFunction.values)
PERMISSION_VALUES = tuple(FunctionPermission.PermissionValue.values)
ROLE_MANAGER_PROTECTION = ("STAFF_ACCOUNT", "ROLE_MANAGE")
STAFF_ACCOUNT_FIELDS = ("full_name", "name_kana", "position", "email", "phone")
ROLE_FIELDS = ("role_name", "description")


class ManagementOperationError(Exception):
    """A management action was not permitted or could not be completed safely."""


class DuplicateStaffCandidates(ManagementOperationError):
    def __init__(self, candidates):
        self.candidates = list(candidates)
        super().__init__("登録内容に一致する職員アカウント候補があります。")


def _check_version(record, expected_updated_at):
    if expected_updated_at and record.updated_at.isoformat() != expected_updated_at:
        raise ManagementOperationError("表示後に状態が変更されています。最新情報を再表示してください。")


def role_permission_version(role):
    payload = [
        [row.business_function, *[_permission_snapshot(row)[field] for field in OPERATION_FIELDS], row.updated_at.isoformat()]
        for row in FunctionPermission.objects.filter(permission_role=role).order_by("business_function")
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _require_permission(request, business_function, operation):
    if (
        business_function in {"STAFF_ACCOUNT", "ROLE_MANAGE"}
        and operation in {"edit", "manage"}
        and not has_staff_permission(request, business_function, "view")
    ):
        raise ManagementOperationError("対象機能の閲覧権限がありません。")
    if not has_staff_permission(request, business_function, operation):
        raise ManagementOperationError("この操作を実行する権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise ManagementOperationError("操作者を確認できません。") from exc
    return actor


def _lock_management():
    if connection.vendor != "postgresql":
        raise ManagementOperationError("管理処理の排他制御を利用できません。")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [MANAGEMENT_LOCK_ID])


def _write_history(*, entity, record_id, operation, before, after, actor, reason=None, extra=None):
    details = {"before": before, "after": after}
    if reason:
        details["reason"] = reason.strip()
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity=entity,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details=details,
    )


def _user_snapshot(user):
    return {
        "full_name": user.full_name,
        "name_kana": user.name_kana,
        "position": user.position,
        "email": user.email,
        "phone": user.phone,
        "account_type": user.account_type,
        "permission_role_id": user.permission_role_id,
        "account_status": user.account_status,
        "credential_status": user.credential_status,
        "temporary_expires_at": user.temporary_expires_at.isoformat() if user.temporary_expires_at else None,
        "issuance_id": str(user.issuance_id) if user.issuance_id else None,
    }


def _role_snapshot(role):
    return {
        "role_name": role.role_name,
        "description": role.description,
        "target_account_group": role.target_account_group,
        "status": role.status,
    }


def _permission_snapshot(permission):
    return {field: getattr(permission, field) for field in OPERATION_FIELDS}


def _complete_role_permissions(role):
    rows = list(FunctionPermission.objects.filter(permission_role=role).order_by("business_function"))
    if len(rows) != len(FUNCTION_CODES) or {row.business_function for row in rows} != set(FUNCTION_CODES):
        raise ManagementOperationError("31機能の権限定義が揃っていないため操作できません。")
    for row in rows:
        applicable = APPLICABLE_OPERATIONS.get(row.business_function)
        if applicable is None:
            raise ManagementOperationError("承認済み機能定義を確認できません。")
        for field in OPERATION_FIELDS:
            value = getattr(row, field)
            if field not in applicable and value != FunctionPermission.PermissionValue.NOT_APPLICABLE:
                raise ManagementOperationError("対象外操作の権限定義が不整合です。")
            if field in applicable and value == FunctionPermission.PermissionValue.NOT_APPLICABLE:
                raise ManagementOperationError("適用操作の権限定義が不足しています。")
    return rows


def _manager_count(function_code):
    filters = {
        "account_type": SystemUser.AccountType.STAFF,
        "account_status": SystemUser.AccountStatus.ENABLED,
        "permission_role__target_account_group": PermissionRole.AccountGroup.STAFF,
        "permission_role__status": PermissionRole.Status.ENABLED,
        "permission_role__function_permissions__business_function": function_code,
        "permission_role__function_permissions__manage_permission": FunctionPermission.PermissionValue.ALLOW,
    }
    if function_code in ROLE_MANAGER_PROTECTION:
        filters["permission_role__function_permissions__view_permission"] = FunctionPermission.PermissionValue.ALLOW
    return SystemUser.objects.filter(**filters).distinct().count()


def _ensure_managers_remain(function_codes=ROLE_MANAGER_PROTECTION):
    if any(_manager_count(code) < 1 for code in function_codes):
        raise ManagementOperationError("職員アカウント管理・権限ロール管理の管理権限者を各1名以上維持できません。")


def _management_operator_count(function_code, *, exclude_user_ids=()):
    filters = {
        "account_type": SystemUser.AccountType.STAFF,
        "account_status": SystemUser.AccountStatus.ENABLED,
        "credential_status": SystemUser.CredentialStatus.REGULAR,
        "permission_role__target_account_group": PermissionRole.AccountGroup.STAFF,
        "permission_role__status": PermissionRole.Status.ENABLED,
        "permission_role__function_permissions__business_function": function_code,
        "permission_role__function_permissions__manage_permission": FunctionPermission.PermissionValue.ALLOW,
    }
    if function_code in ROLE_MANAGER_PROTECTION:
        filters["permission_role__function_permissions__view_permission"] = FunctionPermission.PermissionValue.ALLOW
    candidates = SystemUser.objects.filter(**filters).exclude(pk__in=exclude_user_ids).only("password").distinct()
    return sum(1 for user in candidates.iterator() if user.has_usable_password())


def _management_operator_counts(function_codes=ROLE_MANAGER_PROTECTION, *, exclude_user_ids=()):
    return {code: _management_operator_count(code, exclude_user_ids=exclude_user_ids) for code in function_codes}


def _ensure_management_operators_remain(before_counts=None, function_codes=ROLE_MANAGER_PROTECTION, *, exclude_user_ids=()):
    after_counts = _management_operator_counts(function_codes, exclude_user_ids=exclude_user_ids)
    if any(
        after_counts[code] < 1 and (before_counts is None or before_counts.get(code, 0) > 0)
        for code in function_codes
    ):
        raise ManagementOperationError("認証可能な職員アカウント・権限ロール管理者を各1名以上維持できません。")


def _staff_status_history(user):
    rows = OperationHistory.objects.filter(
        target_entity="No.1", target_record_id=str(user.pk)
    ).order_by("operated_at", "pk")
    created_status = None
    ever_enabled = False
    for row in rows:
        details = row.change_details
        if not isinstance(details, dict):
            continue
        after = details.get("after")
        if not isinstance(after, dict) or "account_status" not in after:
            continue
        status = after.get("account_status")
        if status not in SystemUser.AccountStatus.values:
            raise ManagementOperationError("職員アカウント状態の履歴を確認できません。")
        if row.operation_type == OperationHistory.OperationType.CREATE:
            if created_status is not None:
                raise ManagementOperationError("職員登録履歴が重複しています。")
            created_status = status
        elif row.operation_type != OperationHistory.OperationType.STATUS_CHANGE:
            raise ManagementOperationError("職員状態履歴の操作種別が不整合です。")
        if status == SystemUser.AccountStatus.ENABLED:
            ever_enabled = True
    if created_status is None:
        raise ManagementOperationError("職員登録履歴が不足しているため状態を判定できません。")
    return ever_enabled


def _role_was_enabled(role):
    rows = OperationHistory.objects.filter(
        target_entity="No.2", target_record_id=str(role.pk)
    ).order_by("operated_at", "pk")
    created = False
    was_enabled = False
    for row in rows:
        details = row.change_details
        if not isinstance(details, dict):
            continue
        after = details.get("after")
        if not isinstance(after, dict) or "status" not in after:
            continue
        status = after.get("status")
        if status not in PermissionRole.Status.values:
            raise ManagementOperationError("ロール状態の履歴を確認できません。")
        if row.operation_type == OperationHistory.OperationType.CREATE:
            if created:
                raise ManagementOperationError("ロール登録履歴が重複しています。")
            created = True
        elif row.operation_type != OperationHistory.OperationType.STATUS_CHANGE:
            raise ManagementOperationError("ロール状態履歴の操作種別が不整合です。")
        if status == PermissionRole.Status.ENABLED:
            was_enabled = True
    if not created:
        raise ManagementOperationError("ロール登録履歴が不足しているため状態を判定できません。")
    return was_enabled


def find_duplicate_staff_candidates(data, *, exclude_id=None):
    query = Q()
    has_term = False
    for field in ("full_name", "name_kana"):
        value = (data.get(field) or "").strip()
        if value:
            query |= Q(**{f"{field}__icontains": value})
            has_term = True
    for field in ("email", "phone"):
        value = (data.get(field) or "").strip()
        if value:
            query |= Q(**{field: value})
            has_term = True
    if not has_term:
        return SystemUser.objects.none()
    candidates = SystemUser.objects.filter(account_type=SystemUser.AccountType.STAFF).filter(query)
    if exclude_id is not None:
        candidates = candidates.exclude(pk=exclude_id)
    return candidates.select_related("permission_role").order_by("name_kana", "full_name", "pk")


def _new_login_identifier():
    return "PA-" + "".join(secrets.choice(LOGIN_ALPHABET) for _ in range(12))


def _create_permission_rows(role):
    rows = []
    for code in FUNCTION_CODES:
        applicable = APPLICABLE_OPERATIONS.get(code)
        if applicable is None:
            raise ManagementOperationError("承認済み機能定義を確認できません。")
        values = {
            field: (
                FunctionPermission.PermissionValue.DENY
                if field in applicable
                else FunctionPermission.PermissionValue.NOT_APPLICABLE
            )
            for field in OPERATION_FIELDS
        }
        rows.append(FunctionPermission(permission_role=role, business_function=code, **values))
    FunctionPermission.objects.bulk_create(rows)
    return rows


def create_staff_account(request, data, *, duplicate_resolution=None):
    actor = _require_permission(request, "STAFF_ACCOUNT", "create")
    selected_role = data.get("permission_role")
    role_id = getattr(selected_role, "pk", selected_role)
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "STAFF_ACCOUNT", "create")
            if not has_staff_permission(request, "STAFF_ACCOUNT", "view") and find_duplicate_staff_candidates(data).exists():
                raise DuplicateStaffCandidates(())
            candidates = list(find_duplicate_staff_candidates(data))
            if candidates and duplicate_resolution != "different_person":
                raise DuplicateStaffCandidates(candidates)
            if not candidates and duplicate_resolution:
                raise ManagementOperationError("登録候補の状態が変わりました。内容を確認し直してください。")
            role = PermissionRole.objects.select_for_update().get(
                pk=role_id,
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            )
            for attempt in range(5):
                identifier = _new_login_identifier()
                try:
                    with transaction.atomic():
                        user = SystemUser.objects.create_user(
                            login_identifier=identifier,
                            permission_role=role,
                            full_name=data["full_name"].strip(),
                            name_kana=(data.get("name_kana") or "").strip(),
                            position=(data.get("position") or "").strip(),
                            email=(data.get("email") or "").strip(),
                            phone=(data.get("phone") or "").strip(),
                            account_type=SystemUser.AccountType.STAFF,
                            account_status=SystemUser.AccountStatus.DISABLED,
                            credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
                        )
                        user.set_unusable_password()
                        user.save(update_fields=("password",))
                    break
                except IntegrityError:
                    if attempt == 4:
                        raise ManagementOperationError("ログイン識別子の一意性を確認できませんでした。")
            _write_history(
                entity="No.1",
                record_id=user.pk,
                operation=OperationHistory.OperationType.CREATE,
                before=None,
                after=_user_snapshot(user),
                actor=actor,
                extra={"duplicate_candidate_review": "別人確認済み" if candidates else None},
            )
            if candidates:
                _write_history(
                    entity="No.1",
                    record_id=user.pk,
                    operation=OperationHistory.OperationType.CONFIRM,
                    before=None,
                    after={"duplicate_candidate_review": "別人確認済み", "candidate_ids": [item.pk for item in candidates]},
                    actor=actor,
                )
    except DuplicateStaffCandidates:
        raise
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("職員アカウントを保存できませんでした。") from exc
    return user


def update_staff_basic(request, target_id, data, *, expected_updated_at=None):
    actor = _require_permission(request, "STAFF_ACCOUNT", "edit")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "STAFF_ACCOUNT", "edit")
            user = SystemUser.objects.select_for_update().get(pk=target_id, account_type=SystemUser.AccountType.STAFF)
            _check_version(user, expected_updated_at)
            before = _user_snapshot(user)
            for field in STAFF_ACCOUNT_FIELDS:
                setattr(user, field, (data.get(field) or "").strip())
            user.save(update_fields=(*STAFF_ACCOUNT_FIELDS, "updated_at"))
            _write_history(
                entity="No.1", record_id=user.pk, operation=OperationHistory.OperationType.UPDATE,
                before=before, after=_user_snapshot(user), actor=actor,
            )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("職員情報を保存できませんでした。") from exc
    return user


def change_staff_role(request, target_id, role_id, *, reason="", expected_updated_at=None):
    actor = _require_permission(request, "STAFF_ACCOUNT", "manage")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "STAFF_ACCOUNT", "manage")
            before_operators = _management_operator_counts()
            user = SystemUser.objects.select_for_update().get(pk=target_id, account_type=SystemUser.AccountType.STAFF)
            _check_version(user, expected_updated_at)
            if actor.pk == user.pk:
                raise ManagementOperationError("自分自身のロール割当は変更できません。")
            old_role = user.permission_role
            if old_role.pk == role_id:
                raise ManagementOperationError("現在と同じロールは割り当てられています。")
            new_role = PermissionRole.objects.select_for_update().get(
                pk=role_id,
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            )
            before = _user_snapshot(user)
            user.permission_role = new_role
            user.save(update_fields=("permission_role", "updated_at"))
            _ensure_managers_remain()
            _ensure_management_operators_remain(before_operators)
            before_rights = list(FunctionPermission.objects.filter(permission_role=old_role).order_by("business_function"))
            after_rights = list(FunctionPermission.objects.filter(permission_role=new_role).order_by("business_function"))
            _write_history(
                entity="No.1", record_id=user.pk, operation=OperationHistory.OperationType.RELATION_ADD,
                before=before, after=_user_snapshot(user), actor=actor,
                reason=reason or None,
                extra={"permission_change_summary": _permission_difference(before_rights, after_rights)},
            )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("ロール割当を変更できませんでした。") from exc
    return user


def _permission_difference(before, after):
    before_map = {row.business_function: _permission_snapshot(row) for row in before}
    after_map = {row.business_function: _permission_snapshot(row) for row in after}
    changes = []
    for code in FUNCTION_CODES:
        old_values = before_map.get(code, {})
        new_values = after_map.get(code, {})
        increased = [field for field in OPERATION_FIELDS if old_values.get(field) != new_values.get(field) and new_values.get(field) == FunctionPermission.PermissionValue.ALLOW]
        decreased = [field for field in OPERATION_FIELDS if old_values.get(field) != new_values.get(field) and new_values.get(field) != FunctionPermission.PermissionValue.ALLOW]
        if increased or decreased:
            changes.append({"business_function": code, "increased": increased, "decreased": decreased})
    return changes


def set_staff_status(request, target_id, *, enabled, reason="", expected_updated_at=None):
    actor = _require_permission(request, "STAFF_ACCOUNT", "manage")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "STAFF_ACCOUNT", "manage")
            before_operators = _management_operator_counts()
            user = SystemUser.objects.select_for_update().get(pk=target_id, account_type=SystemUser.AccountType.STAFF)
            _check_version(user, expected_updated_at)
            current = user.account_status
            desired = SystemUser.AccountStatus.ENABLED if enabled else SystemUser.AccountStatus.DISABLED
            if current == desired:
                raise ManagementOperationError("職員アカウントの状態が既に変更されています。")
            if not enabled and actor.pk == user.pk:
                raise ManagementOperationError("自分自身のアカウントは停止できません。")
            if enabled:
                was_enabled = _staff_status_history(user)
                if was_enabled:
                    action_reason = reason.strip()
                    if not action_reason:
                        raise ManagementOperationError("通常再開の理由を入力してください。")
                    action = "staff_account_resume"
                else:
                    action_reason = "初回有効化"
                    action = "staff_account_initial_enable"
            else:
                action_reason = reason.strip()
                if not action_reason:
                    raise ManagementOperationError("停止理由を入力してください。")
                action = "staff_account_suspend"
            before = _user_snapshot(user)
            user.account_status = desired
            user.save(update_fields=("account_status", "updated_at"))
            _ensure_managers_remain()
            _ensure_management_operators_remain(before_operators)
            _write_history(
                entity="No.1", record_id=user.pk, operation=OperationHistory.OperationType.STATUS_CHANGE,
                before=before, after=_user_snapshot(user), actor=actor, reason=action_reason,
                extra={"action": action},
            )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("職員状態を変更できませんでした。") from exc
    return user


def create_staff_role(request, data):
    actor = _require_permission(request, "ROLE_MANAGE", "create")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "ROLE_MANAGE", "create")
            role = PermissionRole.objects.create(
                role_name=data["role_name"].strip(),
                description=(data.get("description") or "").strip(),
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.DISABLED,
            )
            _create_permission_rows(role)
            _write_history(
                entity="No.2", record_id=role.pk, operation=OperationHistory.OperationType.CREATE,
                before=None, after=_role_snapshot(role), actor=actor,
            )
            for permission in FunctionPermission.objects.filter(permission_role=role).order_by("business_function"):
                _write_history(
                    entity="No.3", record_id=permission.pk, operation=OperationHistory.OperationType.CREATE,
                    before=None, after={"permission_role_id": role.pk, "business_function": permission.business_function,
                                        **_permission_snapshot(permission)}, actor=actor,
                )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("職員系ロールを保存できませんでした。") from exc
    return role


def update_staff_role(request, target_id, data, *, expected_updated_at=None):
    actor = _require_permission(request, "ROLE_MANAGE", "edit")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "ROLE_MANAGE", "edit")
            role = PermissionRole.objects.select_for_update().get(pk=target_id)
            _check_version(role, expected_updated_at)
            if role.target_account_group != PermissionRole.AccountGroup.STAFF:
                raise ManagementOperationError("家族・本人固定ロールは変更できません。")
            before = _role_snapshot(role)
            role.role_name = data["role_name"].strip()
            role.description = (data.get("description") or "").strip()
            role.save(update_fields=("role_name", "description", "updated_at"))
            _write_history(
                entity="No.2", record_id=role.pk, operation=OperationHistory.OperationType.UPDATE,
                before=before, after=_role_snapshot(role), actor=actor,
            )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("ロール情報を保存できませんでした。") from exc
    return role


def set_staff_role_status(request, target_id, *, enabled, reason="", expected_updated_at=None):
    actor = _require_permission(request, "ROLE_MANAGE", "manage")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "ROLE_MANAGE", "manage")
            before_operators = _management_operator_counts()
            role = PermissionRole.objects.select_for_update().get(pk=target_id)
            _check_version(role, expected_updated_at)
            if role.target_account_group != PermissionRole.AccountGroup.STAFF:
                raise ManagementOperationError("家族・本人固定ロールは変更できません。")
            desired = PermissionRole.Status.ENABLED if enabled else PermissionRole.Status.DISABLED
            if role.status == desired:
                raise ManagementOperationError("ロールの状態が既に変更されています。")
            if enabled:
                if role.system_users.exists():
                    raise ManagementOperationError("割当職員がいる無効ロールはこの画面から再有効化できません。")
                _complete_role_permissions(role)
                if _role_was_enabled(role):
                    action_reason = reason.strip()
                    if not action_reason:
                        raise ManagementOperationError("再有効化の理由を入力してください。")
                    action = "staff_role_reactivate"
                else:
                    action_reason = ""
                    action = "staff_role_initial_enable"
            else:
                if role.system_users.exists():
                    raise ManagementOperationError("職員が割り当てられているロールは無効化できません。")
                if actor.permission_role_id == role.pk:
                    raise ManagementOperationError("自分に割り当てられたロールは無効化できません。")
                action_reason = reason.strip()
                if not action_reason:
                    raise ManagementOperationError("無効化の理由を入力してください。")
                action = "staff_role_disable"
            before = _role_snapshot(role)
            role.status = desired
            role.save(update_fields=("status", "updated_at"))
            _ensure_managers_remain()
            _ensure_management_operators_remain(before_operators)
            _write_history(
                entity="No.2", record_id=role.pk, operation=OperationHistory.OperationType.STATUS_CHANGE,
                before=before, after=_role_snapshot(role), actor=actor, reason=action_reason,
                extra={"action": action},
            )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("ロール状態を変更できませんでした。") from exc
    return role


def update_role_permissions(request, target_id, permission_values, *, reason, expected_version=None):
    actor = _require_permission(request, "ROLE_MANAGE", "manage")
    if not reason or not reason.strip():
        raise ManagementOperationError("権限定義変更の理由を入力してください。")
    if set(permission_values) != set(FUNCTION_CODES):
        raise ManagementOperationError("31業務機能すべての権限定義が必要です。")
    for code, values in permission_values.items():
        if set(values) != set(OPERATION_FIELDS):
            raise ManagementOperationError("7操作すべての権限定義が必要です。")
        if any(value not in PERMISSION_VALUES for value in values.values()):
            raise ManagementOperationError("権限値が不正です。")
        applicable = APPLICABLE_OPERATIONS.get(code)
        if applicable is None:
            raise ManagementOperationError("業務機能コードが不正です。")
        for field, value in values.items():
            if field not in applicable and value != FunctionPermission.PermissionValue.NOT_APPLICABLE:
                raise ManagementOperationError("承認済みの対象外操作は変更できません。")
            if field in applicable and value == FunctionPermission.PermissionValue.NOT_APPLICABLE:
                raise ManagementOperationError("適用操作は許可または不許可を選択してください。")
    try:
        with transaction.atomic():
            _lock_management()
            actor = _require_permission(request, "ROLE_MANAGE", "manage")
            before_operators = _management_operator_counts()
            role = PermissionRole.objects.select_for_update().get(pk=target_id)
            if role.target_account_group != PermissionRole.AccountGroup.STAFF:
                raise ManagementOperationError("家族・本人固定ロールの権限定義は変更できません。")
            if actor.permission_role_id == role.pk:
                raise ManagementOperationError("自分に割り当てられたロールの権限定義は変更できません。")
            rows = list(FunctionPermission.objects.select_for_update().filter(permission_role=role).order_by("business_function"))
            if len(rows) != len(FUNCTION_CODES) or {row.business_function for row in rows} != set(FUNCTION_CODES):
                raise ManagementOperationError("31業務機能の権限定義に不足または重複があります。")
            if expected_version and role_permission_version(role) != expected_version:
                raise ManagementOperationError("権限定義の表示後に変更があります。最新内容を再表示してください。")
            before_rows = {row.business_function: row for row in rows}
            changed = []
            for code in FUNCTION_CODES:
                row = before_rows[code]
                before = _permission_snapshot(row)
                after = permission_values[code]
                if before != after:
                    for field in OPERATION_FIELDS:
                        setattr(row, field, after[field])
                    row.save(update_fields=(*OPERATION_FIELDS, "updated_at"))
                    changed.append((row, before, _permission_snapshot(row)))
            if not changed:
                raise ManagementOperationError("変更内容がありません。")
            _ensure_managers_remain()
            _ensure_management_operators_remain(before_operators)
            for row, before, after in changed:
                _write_history(
                    entity="No.3", record_id=row.pk, operation=OperationHistory.OperationType.UPDATE,
                    before=before, after=after, actor=actor, reason=reason,
                    extra={"permission_role_id": role.pk, "business_function": row.business_function},
                )
    except ManagementOperationError:
        raise
    except Exception as exc:
        raise ManagementOperationError("機能別権限定義を保存できませんでした。") from exc
    return len(changed)


def issue_credentials(request, target_id, evidence, *, reissue=False):
    from core.services.credential_issuance import issue_staff_credentials

    return issue_staff_credentials(request, target_id, evidence, reissue=reissue)


def revoke_credentials(request, target_id, evidence):
    from core.services.credential_issuance import revoke_staff_credentials

    return revoke_staff_credentials(request, target_id, evidence)
