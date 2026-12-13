from __future__ import annotations

import secrets
from collections import Counter
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core.models import FunctionPermission, OperationHistory, PermissionRole, SystemLog, SystemUser
from core.services.family_roles import (
    FAMILY_ROLE_NAME,
    expected_family_permission_values,
    get_valid_family_role,
)


ROLE_GENERAL = "一般職員"
ROLE_REVIEWER = "記録確認担当"
ROLE_MANAGER = "施設管理者"
ROLE_NAMES = (ROLE_GENERAL, ROLE_REVIEWER, ROLE_MANAGER)
EXPECTED_PERMISSION_COUNTS = {
    ROLE_GENERAL: {"ALLOW": 47, "DENY": 69, "NOT_APPLICABLE": 101},
    ROLE_REVIEWER: {"ALLOW": 69, "DENY": 47, "NOT_APPLICABLE": 101},
    ROLE_MANAGER: {"ALLOW": 45, "DENY": 71, "NOT_APPLICABLE": 101},
}

OPERATION_FIELDS = (
    "view_permission",
    "create_permission",
    "edit_permission",
    "delete_permission",
    "confirm_permission",
    "publish_permission",
    "manage_permission",
)

# DEC-093: operations that exist for each business function.
APPLICABLE_OPERATIONS = {
    "HEALTH_RECORD": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission")),
    "BATH_RECORD": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission")),
    "MEAL_RECORD": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission")),
    "WATER_RECORD": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission")),
    "ACTIVITY_RECORD": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission")),
    "ACTIVITY_OBSERVATION": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "publish_permission")),
    "OTHER_RECORD": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission")),
    "PHOTO_MANAGE": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission")),
    "NOTEBOOK_MANAGE": frozenset(("view_permission", "create_permission", "edit_permission", "confirm_permission", "publish_permission")),
    "MESSAGE_MANAGE": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission")),
    "PHOTO_PUBLISH": frozenset(("publish_permission",)),
    "ACTIVITY_PLAN": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission")),
    "MEAL_MENU": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission")),
    "VISIT_CHANGE": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "manage_permission")),
    "BATH_PLAN": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission")),
    "CALENDAR_EXCEPTION": frozenset(("view_permission", "create_permission", "edit_permission", "delete_permission", "manage_permission")),
    "STAFF_ACCOUNT": frozenset(("view_permission", "create_permission", "edit_permission", "manage_permission")),
    "ROLE_MANAGE": frozenset(("view_permission", "create_permission", "edit_permission", "manage_permission")),
    "OPERATION_HISTORY_VIEW": frozenset(("view_permission",)),
    "SYSTEM_LOG_VIEW": frozenset(("view_permission",)),
    "RECORD_DATA_EXPORT": frozenset(("view_permission", "manage_permission")),
    "NOTEBOOK_SYSTEM_SETTING": frozenset(("view_permission", "manage_permission")),
    "FACILITY_OPERATION_SETTING": frozenset(("view_permission", "manage_permission")),
    "BATH_RECORD_SETTING": frozenset(("view_permission", "manage_permission")),
    "FAMILY_EXPIRY_SETTING": frozenset(("view_permission", "manage_permission")),
    "BATH_SLOT_SETTING": frozenset(("view_permission", "manage_permission")),
    "CLIENT_MANAGE": frozenset(("view_permission", "create_permission", "edit_permission", "manage_permission")),
    "BASIC_WEEKLY_PLAN": frozenset(("view_permission", "create_permission", "edit_permission", "manage_permission")),
    "FAMILY_ACCOUNT": frozenset(("view_permission", "create_permission", "edit_permission", "manage_permission")),
    "ACTIVITY_MASTER": frozenset(("view_permission", "create_permission", "edit_permission", "manage_permission")),
    "PAST_SCHEDULE_CORRECTION": frozenset(("view_permission", "confirm_permission", "manage_permission")),
}

# DEC-090: explicitly allowed operations by role. DEC-104 adds the one
# facility-manager permission for operation-history viewing.
ROLE_ALLOWED_OPERATIONS = {
    ROLE_GENERAL: {
        "HEALTH_RECORD": {"view_permission", "create_permission", "edit_permission"},
        "BATH_RECORD": {"view_permission", "create_permission", "edit_permission"},
        "MEAL_RECORD": {"view_permission", "create_permission", "edit_permission"},
        "WATER_RECORD": {"view_permission", "create_permission", "edit_permission"},
        "ACTIVITY_RECORD": {"view_permission", "create_permission", "edit_permission"},
        "ACTIVITY_OBSERVATION": {"view_permission", "create_permission", "edit_permission"},
        "OTHER_RECORD": {"view_permission", "create_permission", "edit_permission"},
        "PHOTO_MANAGE": {"view_permission", "create_permission", "edit_permission"},
        "NOTEBOOK_MANAGE": {"view_permission", "create_permission", "edit_permission"},
        "MESSAGE_MANAGE": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "ACTIVITY_PLAN": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "MEAL_MENU": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "VISIT_CHANGE": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "BATH_PLAN": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
    },
    ROLE_REVIEWER: {
        "HEALTH_RECORD": {"view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission"},
        "BATH_RECORD": {"view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission"},
        "MEAL_RECORD": {"view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission"},
        "WATER_RECORD": {"view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission"},
        "ACTIVITY_RECORD": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "ACTIVITY_OBSERVATION": {"view_permission", "create_permission", "edit_permission", "delete_permission", "publish_permission"},
        "OTHER_RECORD": {"view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission"},
        "PHOTO_MANAGE": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "NOTEBOOK_MANAGE": {"view_permission", "create_permission", "edit_permission", "confirm_permission", "publish_permission"},
        "MESSAGE_MANAGE": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "PHOTO_PUBLISH": {"publish_permission"},
        "ACTIVITY_PLAN": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "MEAL_MENU": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "VISIT_CHANGE": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
        "BATH_PLAN": {"view_permission", "create_permission", "edit_permission", "delete_permission"},
    },
    ROLE_MANAGER: {
        "VISIT_CHANGE": {"view_permission", "manage_permission"},
        "CALENDAR_EXCEPTION": {"view_permission", "create_permission", "edit_permission", "delete_permission", "manage_permission"},
        "STAFF_ACCOUNT": {"view_permission", "create_permission", "edit_permission", "manage_permission"},
        "ROLE_MANAGE": {"view_permission", "create_permission", "edit_permission", "manage_permission"},
        "OPERATION_HISTORY_VIEW": {"view_permission"},
        "NOTEBOOK_SYSTEM_SETTING": {"view_permission", "manage_permission"},
        "FACILITY_OPERATION_SETTING": {"view_permission", "manage_permission"},
        "BATH_RECORD_SETTING": {"view_permission", "manage_permission"},
        "FAMILY_EXPIRY_SETTING": {"view_permission", "manage_permission"},
        "BATH_SLOT_SETTING": {"view_permission", "manage_permission"},
        "CLIENT_MANAGE": {"view_permission", "create_permission", "edit_permission", "manage_permission"},
        "BASIC_WEEKLY_PLAN": {"view_permission", "create_permission", "edit_permission", "manage_permission"},
        "FAMILY_ACCOUNT": {"view_permission", "create_permission", "edit_permission", "manage_permission"},
        "ACTIVITY_MASTER": {"view_permission", "create_permission", "edit_permission", "manage_permission"},
        "PAST_SCHEDULE_CORRECTION": {"view_permission", "confirm_permission", "manage_permission"},
    },
}

ADVISORY_LOCK_NAMESPACE = 0x50524A41  # "PRJA"
ADVISORY_LOCK_NAME = 0x494E4954  # "INIT"
LOGIN_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SETUP_ID_KEY = "initial_setup_id"
FAMILY_SETUP_ID_KEY = "family_fixed_role_setup_id"


class SetupStateError(Exception):
    """Raised when the database is not in a valid first-run state."""


class Command(BaseCommand):
    help = "Create the initial staff roles, permissions, and facility manager account once."

    def add_arguments(self, parser):
        parser.add_argument("--admin-name", required=True)
        parser.add_argument("--admin-name-kana", default="")
        parser.add_argument("--admin-email", default="")

    def handle(self, *args, **options):
        setup_id = uuid4()
        if connection.vendor != "postgresql":
            raise CommandError("初回セットアップにはPostgreSQLが必要です。")

        try:
            admin_name = options["admin_name"]
            if not isinstance(admin_name, str) or not admin_name.strip():
                raise SetupStateError("初回管理者の氏名は必須です。")

            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(%s, %s)",
                        [ADVISORY_LOCK_NAMESPACE, ADVISORY_LOCK_NAME],
                    )

                self._assert_pristine_setup_state()
                role_map = self._create_roles()
                permissions = self._create_permissions(role_map)
                family_setup_id = uuid4()
                family_role = self._create_family_role()
                family_permissions = self._create_family_permissions(family_role)
                self._create_family_role_history(family_setup_id, family_role, family_permissions)
                admin = self._create_admin_user(
                    role_map[ROLE_MANAGER],
                    full_name=admin_name,
                    name_kana=options.get("admin_name_kana", ""),
                    email=options.get("admin_email", ""),
                )
                self._create_operation_history(setup_id, role_map, permissions, admin)
                self._validate_six_conditions(setup_id, role_map, admin)
                self._validate_family_role(family_setup_id, family_role, family_permissions)
                self._create_success_log(setup_id, family_setup_id, role_map, family_role, admin)
        except Exception as exc:
            self._write_error_log(setup_id, exc)
            if isinstance(exc, CommandError):
                raise
            raise CommandError(f"初回セットアップを完了できませんでした。処理ID: {setup_id}") from None
        self.stdout.write(self.style.SUCCESS(f"初回セットアップが完了しました。処理ID: {setup_id}"))

    def _assert_pristine_setup_state(self):
        if PermissionRole.objects.exists() or FunctionPermission.objects.exists() or SystemUser.objects.exists():
            raise SetupStateError("既存のロール・権限設定・利用者があるため初期化できません。")
        setup_history_lookup = {f"change_details__{SETUP_ID_KEY}__isnull": False}
        if OperationHistory.objects.filter(**setup_history_lookup).exists():
            raise SetupStateError("初回セットアップの操作履歴が既に存在します。")
        completed_setup_lookup = {
            f"related_info__{SETUP_ID_KEY}__isnull": False,
            "related_info__result": "success",
            "log_level": SystemLog.LogLevel.INFO,
        }
        if SystemLog.objects.filter(**completed_setup_lookup).exists():
            raise SetupStateError("初回セットアップの完了ログが既に存在します。")

    def _create_roles(self):
        role_map = {}
        for name in ROLE_NAMES:
            role_map[name] = PermissionRole.objects.create(
                role_name=name,
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=(
                    PermissionRole.Status.ENABLED
                    if name == ROLE_MANAGER
                    else PermissionRole.Status.DISABLED
                ),
            )
        return role_map

    def _create_family_role(self):
        return PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
            description="家族・本人アカウント用の固定ロール（施設画面から変更不可）",
        )

    def _create_family_permissions(self, role):
        if set(APPLICABLE_OPERATIONS) != {choice.value for choice in FunctionPermission.BusinessFunction}:
            raise SetupStateError("承認済み業務機能コードと物理モデルが一致しません。")
        rows = [
            FunctionPermission(
                permission_role=role,
                business_function=business_function,
                **expected_family_permission_values(business_function),
            )
            for business_function in FunctionPermission.BusinessFunction.values
        ]
        if len(rows) != len(APPLICABLE_OPERATIONS):
            raise SetupStateError("家族・本人固定ロールのNo.3設定件数が一致しません。")
        FunctionPermission.objects.bulk_create(rows)
        return rows

    def _create_family_role_history(self, setup_id, role, permissions):
        records = [
            OperationHistory(
                target_entity="No.2",
                target_record_id=str(role.pk),
                operation_type=OperationHistory.OperationType.CREATE,
                actor_type=OperationHistory.ActorType.SYSTEM,
                actor=None,
                operated_at=timezone.now(),
                change_details={
                    FAMILY_SETUP_ID_KEY: str(setup_id),
                    "after": {
                        "role_name": role.role_name,
                        "target_account_group": role.target_account_group,
                        "status": role.status,
                        "fixed_role": True,
                    },
                },
            )
        ]
        records.extend(
            OperationHistory(
                target_entity="No.3",
                target_record_id=str(row.pk),
                operation_type=OperationHistory.OperationType.CREATE,
                actor_type=OperationHistory.ActorType.SYSTEM,
                actor=None,
                operated_at=timezone.now(),
                change_details={
                    FAMILY_SETUP_ID_KEY: str(setup_id),
                    "after": {
                        "permission_role_id": row.permission_role_id,
                        "business_function": row.business_function,
                        **{field: getattr(row, field) for field in OPERATION_FIELDS},
                    },
                },
            )
            for row in permissions
        )
        if len(records) != 1 + len(APPLICABLE_OPERATIONS):
            raise SetupStateError("家族・本人固定ロールのNo.29履歴件数が一致しません。")
        OperationHistory.objects.bulk_create(records)

    def _permission_values(self, role_name, business_function):
        applicable = APPLICABLE_OPERATIONS[business_function]
        allowed = ROLE_ALLOWED_OPERATIONS[role_name].get(business_function, set())
        return {
            field: (
                FunctionPermission.PermissionValue.NOT_APPLICABLE
                if field not in applicable
                else FunctionPermission.PermissionValue.ALLOW
                if field in allowed
                else FunctionPermission.PermissionValue.DENY
            )
            for field in OPERATION_FIELDS
        }

    def _create_permissions(self, role_map):
        if set(APPLICABLE_OPERATIONS) != {choice.value for choice in FunctionPermission.BusinessFunction}:
            raise SetupStateError("承認済み業務機能コードと物理モデルが一致しません。")

        records = []
        for role_name in ROLE_NAMES:
            for business_function in FunctionPermission.BusinessFunction.values:
                values = self._permission_values(role_name, business_function)
                records.append(
                    FunctionPermission(
                        permission_role=role_map[role_name],
                        business_function=business_function,
                        **values,
                    )
                )
        if len(records) != 93:
            raise SetupStateError("機能別権限設定の件数が93件ではありません。")
        for role_name in ROLE_NAMES:
            counts = Counter(
                getattr(record, field)
                for record in records
                if record.permission_role_id == role_map[role_name].pk
                for field in OPERATION_FIELDS
            )
            if {key: counts[key] for key in ("ALLOW", "DENY", "NOT_APPLICABLE")} != EXPECTED_PERMISSION_COUNTS[role_name]:
                raise SetupStateError("権限値の集計が承認済み初期値と一致しません。")
        FunctionPermission.objects.bulk_create(records)
        return records

    def _new_login_identifier(self):
        return "PA-" + "".join(secrets.choice(LOGIN_ALPHABET) for _ in range(12))

    def _create_admin_user(self, role, *, full_name, name_kana, email):
        for attempt in range(5):
            login_identifier = self._new_login_identifier()
            try:
                with transaction.atomic():
                    user = SystemUser.objects.create_user(
                        login_identifier=login_identifier,
                        permission_role=role,
                        full_name=full_name,
                        name_kana=name_kana,
                        email=email,
                        account_type=SystemUser.AccountType.STAFF,
                        account_status=SystemUser.AccountStatus.ENABLED,
                        credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
                        temporary_expires_at=None,
                        issuance_id=None,
                    )
            except IntegrityError:
                if SystemUser.objects.filter(login_identifier=login_identifier).exists():
                    continue
                raise
            user.set_unusable_password()
            user.save(update_fields=["password"])
            return user
        raise SetupStateError("ログイン識別子の一意性を5回以内に確保できませんでした。")

    def _create_operation_history(self, setup_id, role_map, permissions, admin):
        records = []
        for role_name, role in role_map.items():
            records.append(
                OperationHistory(
                    target_entity="No.2",
                    target_record_id=str(role.pk),
                    operation_type=OperationHistory.OperationType.CREATE,
                    actor_type=OperationHistory.ActorType.SYSTEM,
                    actor=None,
                    operated_at=timezone.now(),
                    change_details={
                        SETUP_ID_KEY: str(setup_id),
                        "after": {
                            "role_name": role_name,
                            "target_account_group": role.target_account_group,
                            "status": role.status,
                        },
                    },
                )
            )
        for permission in permissions:
            records.append(
                OperationHistory(
                    target_entity="No.3",
                    target_record_id=str(permission.pk),
                    operation_type=OperationHistory.OperationType.CREATE,
                    actor_type=OperationHistory.ActorType.SYSTEM,
                    actor=None,
                    operated_at=timezone.now(),
                    change_details={
                        SETUP_ID_KEY: str(setup_id),
                        "after": {
                            "permission_role_id": permission.permission_role_id,
                            "business_function": permission.business_function,
                            **{field: getattr(permission, field) for field in OPERATION_FIELDS},
                        },
                    },
                )
            )
        records.append(
            OperationHistory(
                target_entity="No.1",
                target_record_id=str(admin.pk),
                operation_type=OperationHistory.OperationType.CREATE,
                actor_type=OperationHistory.ActorType.SYSTEM,
                actor=None,
                operated_at=timezone.now(),
                change_details={
                    SETUP_ID_KEY: str(setup_id),
                    "after": {
                        "login_identifier": admin.login_identifier,
                        "account_type": admin.account_type,
                        "account_status": admin.account_status,
                        "permission_role_id": admin.permission_role_id,
                        "credential_status": admin.credential_status,
                    },
                },
            )
        )
        if len(records) != 97:
            raise SetupStateError("初期セットアップ履歴の件数が97件ではありません。")
        OperationHistory.objects.bulk_create(records)
        return records

    def _validate_six_conditions(self, setup_id, role_map, admin):
        roles = list(PermissionRole.objects.filter(
            target_account_group=PermissionRole.AccountGroup.STAFF,
        ).order_by("role_name"))
        if len(roles) != 3 or {role.role_name for role in roles} != set(ROLE_NAMES):
            raise SetupStateError("初期職員ロール3件が正しく作成されていません。")
        if any(role.target_account_group != PermissionRole.AccountGroup.STAFF for role in roles):
            raise SetupStateError("初期職員ロールの対象アカウントグループが不正です。")

        permission_rows = list(
            FunctionPermission.objects.filter(
                permission_role__target_account_group=PermissionRole.AccountGroup.STAFF,
            ).select_related("permission_role").order_by(
                "permission_role__role_name", "business_function"
            )
        )
        if len(permission_rows) != 93 or len({(row.permission_role_id, row.business_function) for row in permission_rows}) != 93:
            raise SetupStateError("機能別権限設定が93件ではありません。")
        for row in permission_rows:
            expected = self._permission_values(row.permission_role.role_name, row.business_function)
            if any(getattr(row, field) != value for field, value in expected.items()):
                raise SetupStateError("651権限値が承認済み初期値と一致しません。")

        for role_name in (ROLE_GENERAL, ROLE_REVIEWER):
            role = role_map[role_name]
            if role.status != PermissionRole.Status.DISABLED or SystemUser.objects.filter(permission_role=role).exists():
                raise SetupStateError("一般職員・記録確認担当の初期状態が不正です。")
        manager_role = role_map[ROLE_MANAGER]
        if manager_role.status != PermissionRole.Status.ENABLED:
            raise SetupStateError("施設管理者ロールが有効ではありません。")

        if (
            SystemUser.objects.count() != 1
            or admin.permission_role_id != manager_role.pk
            or admin.account_type != SystemUser.AccountType.STAFF
            or admin.account_status != SystemUser.AccountStatus.ENABLED
        ):
            raise SetupStateError("初回管理者の有効状態または施設管理者ロール割当が不正です。")
        if (
            admin.credential_status != SystemUser.CredentialStatus.NOT_ISSUED
            or admin.has_usable_password()
            or admin.temporary_expires_at is not None
            or admin.issuance_id is not None
        ):
            raise SetupStateError("初回管理者が認証可能な状態になっています。")

        required_management = {
            ("STAFF_ACCOUNT", "view_permission"),
            ("STAFF_ACCOUNT", "manage_permission"),
            ("ROLE_MANAGE", "view_permission"),
            ("ROLE_MANAGE", "manage_permission"),
        }
        manager_permissions = {
            row.business_function: row for row in permission_rows if row.permission_role_id == manager_role.pk
        }
        if any(
            getattr(manager_permissions[feature], field)
            != FunctionPermission.PermissionValue.ALLOW
            for feature, field in required_management
        ):
            raise SetupStateError("初回管理者が必要な管理権限を持っていません。")

        setup_history_lookup = {f"change_details__{SETUP_ID_KEY}": str(setup_id)}
        histories = list(
            OperationHistory.objects.filter(**setup_history_lookup).order_by("target_entity", "target_record_id")
        )
        if len(histories) != 97 or any(
            row.operation_type != OperationHistory.OperationType.CREATE
            or row.actor_type != OperationHistory.ActorType.SYSTEM
            or row.actor_id is not None
            for row in histories
        ):
            raise SetupStateError("No.29の初回セットアップ履歴が登録対象と一致しません。")
        expected_targets = {
            ("No.2", str(role.pk)) for role in roles
        } | {
            ("No.3", str(row.pk)) for row in permission_rows
        } | {("No.1", str(admin.pk))}
        if {(row.target_entity, row.target_record_id) for row in histories} != expected_targets:
            raise SetupStateError("No.29履歴の対象レコードが初期登録レコードと一致しません。")

    def _validate_family_role(self, setup_id, role, permissions):
        current = get_valid_family_role()
        if current is None or current.pk != role.pk or len(permissions) != len(APPLICABLE_OPERATIONS):
            raise SetupStateError("家族・本人固定ロールまたはNo.3設定が不正です。")
        expected = list(FunctionPermission.objects.filter(permission_role=role))
        if len(expected) != len(APPLICABLE_OPERATIONS):
            raise SetupStateError("家族・本人固定ロールのNo.3設定が不足しています。")
        histories = list(OperationHistory.objects.filter(**{f"change_details__{FAMILY_SETUP_ID_KEY}": str(setup_id)}))
        expected_targets = {("No.2", str(role.pk))} | {("No.3", str(row.pk)) for row in expected}
        if len(histories) != len(expected_targets) or {
            (row.target_entity, row.target_record_id) for row in histories
        } != expected_targets:
            raise SetupStateError("家族・本人固定ロールのNo.29登録履歴が一致しません。")
        if any(
            row.operation_type != OperationHistory.OperationType.CREATE
            or row.actor_type != OperationHistory.ActorType.SYSTEM
            or row.actor_id is not None
            for row in histories
        ):
            raise SetupStateError("家族・本人固定ロールのNo.29実行主体が不正です。")

    def _create_success_log(self, setup_id, family_setup_id, role_map, family_role, admin):
        SystemLog.objects.create(
            occurred_at=timezone.now(),
            log_level=SystemLog.LogLevel.INFO,
            source="core.initialize_facility",
            event_details="Initial facility setup completed.",
            related_info={
                SETUP_ID_KEY: str(setup_id),
                FAMILY_SETUP_ID_KEY: str(family_setup_id),
                "result": "success",
                "permission_role_ids": {name: role.pk for name, role in role_map.items()},
                "family_fixed_role_id": family_role.pk,
                "family_fixed_role_permission_count": len(APPLICABLE_OPERATIONS),
                "system_user_id": admin.pk,
                "operation_history_count": 97,
            },
        )

    def _write_error_log(self, setup_id, error):
        try:
            with transaction.atomic():
                SystemLog.objects.create(
                    occurred_at=timezone.now(),
                    log_level=SystemLog.LogLevel.ERROR,
                    source="core.initialize_facility",
                    event_details="Initial facility setup failed; setup data was rolled back.",
                    related_info={SETUP_ID_KEY: str(setup_id), "result": "error"},
                    error_info={"exception_type": type(error).__name__},
                )
        except Exception:
            # Error logging is best-effort and must never resurrect rolled-back data.
            return
