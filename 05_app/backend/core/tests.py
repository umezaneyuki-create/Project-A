import hashlib
import json
import re
import threading
import time
import unittest
from collections import Counter
from datetime import date, datetime, timezone
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, close_old_connections, connection, models, transaction
from django.db.models import BigAutoField, OneToOneField, ProtectedError
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from .models import (
    BUSINESS_FUNCTION_CODES,
    FacilityUser,
    FunctionPermission,
    OperationHistory,
    PermissionRole,
    SystemLog,
)


SystemUser = get_user_model()


class ModelStructureTests(SimpleTestCase):
    def test_project_user_model_and_privilege_fields(self):
        self.assertEqual(SystemUser._meta.label, "core.SystemUser")
        self.assertEqual(SystemUser.USERNAME_FIELD, "login_identifier")
        self.assertIsInstance(SystemUser._meta.pk, BigAutoField)
        self.assertEqual(SystemUser._meta.get_field("login_identifier").max_length, 15)
        self.assertTrue(SystemUser._meta.get_field("login_identifier").unique)
        self.assertIn("password", {field.name for field in SystemUser._meta.fields})
        self.assertNotIn("last_login", {field.name for field in SystemUser._meta.fields})
        self.assertNotIn("is_active", {field.name for field in SystemUser._meta.fields})
        self.assertFalse(any(field.name in {"is_superuser", "groups", "user_permissions"} for field in SystemUser._meta.fields))

    def test_relationships_and_non_persisted_facility_status(self):
        role_field = SystemUser._meta.get_field("permission_role")
        facility_field = SystemUser._meta.get_field("facility_user")
        self.assertIsInstance(role_field, models.ForeignKey)
        self.assertFalse(role_field.null)
        self.assertEqual(role_field.remote_field.on_delete, models.PROTECT)
        self.assertIsInstance(facility_field, OneToOneField)
        self.assertTrue(facility_field.null)
        self.assertTrue(facility_field.unique)
        self.assertEqual(facility_field.remote_field.on_delete, models.PROTECT)
        self.assertIsInstance(PermissionRole._meta.pk, BigAutoField)
        self.assertIsInstance(FacilityUser._meta.pk, BigAutoField)
        self.assertNotIn("utilization_status", {field.name for field in FacilityUser._meta.fields})

    def test_issuance_id_is_nullable_unique_uuid_without_default(self):
        field = SystemUser._meta.get_field("issuance_id")
        self.assertEqual(field.get_internal_type(), "UUIDField")
        self.assertTrue(field.null)
        self.assertTrue(field.unique)
        self.assertFalse(field.has_default())


class DatabaseConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initial_model_row_counts = (
            SystemUser.objects.count(),
            PermissionRole.objects.count(),
            FacilityUser.objects.count(),
            FunctionPermission.objects.count(),
            OperationHistory.objects.count(),
            SystemLog.objects.count(),
        )
        cls.role = PermissionRole.objects.create(
            role_name="テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.facility_user = FacilityUser.objects.create(
            full_name="テスト利用者",
            name_kana="テストリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
        )

    def create_user(self, suffix, *, facility_user=None, issuance_id=None):
        return SystemUser.objects.create_user(
            login_identifier=f"PA-TEST{int(suffix):08d}",
            permission_role=self.role,
            facility_user=facility_user,
            full_name="テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.DISABLED,
            issuance_id=issuance_id,
        )

    def test_migrations_create_only_six_business_tables_and_no_seed_rows(self):
        tables = set(connection.introspection.table_names())
        expected = {
            "core_systemuser",
            "core_permissionrole",
            "core_facilityuser",
            "core_functionpermission",
            "core_operationhistory",
            "core_systemlog",
            "django_migrations",
        }
        self.assertTrue(expected.issubset(tables))
        self.assertEqual({name for name in tables if name.startswith("core_")}, expected - {"django_migrations"})
        self.assertNotIn("auth_user", tables)
        self.assertNotIn("auth_group", tables)
        self.assertNotIn("auth_permission", tables)
        self.assertEqual(self.initial_model_row_counts, (0, 0, 0, 0, 0, 0))

    def test_login_identifier_is_unique_in_database(self):
        self.create_user("00001")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_user("00001")

    def test_one_to_one_allows_null_but_rejects_a_duplicate_facility_user(self):
        self.create_user("00002")
        self.create_user("00003")
        self.create_user("00004", facility_user=self.facility_user)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_user("00005", facility_user=self.facility_user)

    def test_issuance_id_allows_multiple_nulls_and_rejects_duplicate_uuid(self):
        self.create_user("00006")
        self.create_user("00007")
        issuance_id = uuid4()
        self.create_user("00008", issuance_id=issuance_id)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_user("00009", issuance_id=issuance_id)

    def test_manager_makes_unissued_password_unusable_and_is_active_uses_business_state(self):
        user = self.create_user("00010")
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_active)
        user.account_status = SystemUser.AccountStatus.ENABLED
        self.assertTrue(user.is_active)

    def test_standard_password_field_hashes_a_supplied_password(self):
        raw_password = uuid4().hex
        user = SystemUser.objects.create_user(
            login_identifier="PA-PASS" + uuid4().hex[:8].upper(),
            password=raw_password,
            permission_role=self.role,
            full_name="テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.DISABLED,
        )
        self.assertNotEqual(user.password, raw_password)
        self.assertTrue(user.check_password(raw_password))

    def test_deleting_referenced_role_or_facility_user_is_protected(self):
        self.create_user("00011", facility_user=self.facility_user)
        with self.assertRaises(ProtectedError):
            self.role.delete()
        with self.assertRaises(ProtectedError):
            self.facility_user.delete()

    def test_role_name_is_trimmed_and_duplicate_trimmed_value_is_rejected(self):
        role = PermissionRole.objects.create(
            role_name="  テストロール  ",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.DISABLED,
        )
        self.assertEqual(role.role_name, "テストロール")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PermissionRole.objects.bulk_create(
                    [
                        PermissionRole(
                            role_name=" テストロール ",
                            target_account_group=PermissionRole.AccountGroup.STAFF,
                            status=PermissionRole.Status.DISABLED,
                        )
                    ]
                )

    def test_facility_date_integrity_constraint(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FacilityUser.objects.create(
                    full_name="不正日付テスト",
                    name_kana="フセイニッテイ",
                    care_level=FacilityUser.CareLevel.CARE_1,
                    start_date=date(2026, 1, 2),
                    suspension_start_date=date(2026, 1, 1),
                )

    def test_user_password_is_standard_unusable_hash_and_no_last_login_column(self):
        user = self.create_user("00012")
        self.assertTrue(user.password.startswith("!"))
        with connection.cursor() as cursor:
            columns = {column.name for column in connection.introspection.get_table_description(cursor, "core_systemuser")}
        self.assertIn("password", columns)
        self.assertNotIn("last_login", columns)
        self.assertNotIn("is_active", columns)

    def permission_fields(self):
        return {
            name: FunctionPermission.PermissionValue.DENY
            for name in (
                "view_permission",
                "create_permission",
                "edit_permission",
                "delete_permission",
                "confirm_permission",
                "publish_permission",
                "manage_permission",
            )
        }

    def make_permission(self, **overrides):
        values = {
            "permission_role": self.role,
            "business_function": FunctionPermission.BusinessFunction.HEALTH_RECORD,
            **self.permission_fields(),
        }
        values.update(overrides)
        return FunctionPermission.objects.create(**values)

    def test_function_permission_supports_31_codes_and_seven_independent_values(self):
        self.assertEqual(len(BUSINESS_FUNCTION_CODES), 31)
        self.assertEqual(set(BUSINESS_FUNCTION_CODES), {choice.value for choice in FunctionPermission.BusinessFunction})
        permission = self.make_permission(
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        permission.refresh_from_db()
        self.assertEqual(permission.view_permission, "ALLOW")
        self.assertEqual(permission.create_permission, "DENY")
        self.assertEqual(permission.edit_permission, "NOT_APPLICABLE")

    def test_function_permission_rejects_unknown_code_and_invalid_or_null_permission(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_permission(business_function="UNKNOWN_FUNCTION")
        for field in self.permission_fields():
            with self.subTest(field=field, invalid="value"):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.make_permission(**{field: "MAYBE"})
            with self.subTest(field=field, invalid="NULL"):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.make_permission(**{field: None})

    def test_function_permission_role_function_pair_is_unique_and_role_is_protected(self):
        self.make_permission()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_permission()
        with self.assertRaises(ProtectedError):
            self.role.delete()

    def test_operation_history_actor_conditions_and_json(self):
        actor = self.create_user("00101")
        issuance_id = str(uuid4())
        by_user = OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id="123",
            operation_type=OperationHistory.OperationType.UPDATE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=actor,
            change_details={"issuance_id": issuance_id},
            operated_at=datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc),
        )
        by_system = OperationHistory.objects.create(
            target_entity="No.3",
            target_record_id="456",
            operation_type=OperationHistory.OperationType.CREATE,
            actor_type=OperationHistory.ActorType.SYSTEM,
            actor=None,
            operated_at=datetime(2026, 11, 5, 12, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(by_user.change_details["issuance_id"], issuance_id)
        self.assertIsNone(by_system.actor_id)

    def test_operation_history_rejects_mismatched_actor_type_or_invalid_values(self):
        actor = self.create_user("00102")
        defaults = {
            "target_entity": "No.1",
            "target_record_id": "123",
            "operation_type": OperationHistory.OperationType.UPDATE,
            "actor_type": OperationHistory.ActorType.SYSTEM_USER,
            "actor": actor,
            "operated_at": datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc),
        }
        with self.assertRaises(IntegrityError), transaction.atomic():
            OperationHistory.objects.create(**{**defaults, "actor": None})
        with self.assertRaises(IntegrityError), transaction.atomic():
            OperationHistory.objects.create(**{**defaults, "actor_type": "SYSTEM"})
        with self.assertRaises(IntegrityError), transaction.atomic():
            OperationHistory.objects.create(**{**defaults, "operation_type": "OTHER"})
        with self.assertRaises(IntegrityError), transaction.atomic():
            OperationHistory.objects.create(**{**defaults, "target_entity": "   "})

    def test_operation_history_actor_fk_is_protected(self):
        actor = self.create_user("00103")
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id="123",
            operation_type=OperationHistory.OperationType.UPDATE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=actor,
            operated_at=datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc),
        )
        with self.assertRaises(ProtectedError):
            actor.delete()

    def test_system_log_checks_level_accepts_json_and_indexes_timestamp(self):
        issuance_id = str(uuid4())
        log = SystemLog.objects.create(
            occurred_at=datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc),
            log_level=SystemLog.LogLevel.ERROR,
            source="auth.issue",
            event_details="送信結果を記録",
            related_info={"issuance_id": issuance_id},
            error_info={"code": "SMTP_TIMEOUT"},
        )
        log.refresh_from_db()
        self.assertEqual(log.related_info["issuance_id"], issuance_id)
        self.assertTrue(SystemLog._meta.get_field("occurred_at").db_index)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SystemLog.objects.create(
                occurred_at=datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc),
                log_level="DEBUG",
                source="test",
                event_details="invalid level",
            )

    def test_history_composite_index_is_declared(self):
        indexes = {tuple(index.fields) for index in OperationHistory._meta.indexes}
        self.assertIn(("target_entity", "target_record_id", "operated_at"), indexes)


class InitializeFacilityCommandTests(TestCase):
    admin_name = "架空の初回管理者"
    admin_kana = "カクウノカンリシャ"
    admin_email = "initial-admin@example.test"

    def run_initialize(self, **overrides):
        options = {
            "admin_name": self.admin_name,
            "admin_name_kana": self.admin_kana,
            "admin_email": self.admin_email,
        }
        options.update(overrides)
        return call_command("initialize_facility", stdout=StringIO(), stderr=StringIO(), **options)

    def get_setup_log(self, level=SystemLog.LogLevel.INFO):
        return SystemLog.objects.get(log_level=level)

    def get_setup_id(self):
        return self.get_setup_log().related_info["initial_setup_id"]

    def test_success_creates_the_six_dec094_conditions_and_expected_record_counts(self):
        self.run_initialize()

        self.assertEqual(SystemUser.objects.count(), 1)
        self.assertEqual(PermissionRole.objects.count(), 3)
        self.assertEqual(FunctionPermission.objects.count(), 93)
        self.assertEqual(FacilityUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 97)
        self.assertEqual(SystemLog.objects.count(), 1)

        roles = {role.role_name: role for role in PermissionRole.objects.all()}
        self.assertEqual(set(roles), {"一般職員", "記録確認担当", "施設管理者"})
        self.assertTrue(all(role.target_account_group == "職員系" for role in roles.values()))
        self.assertEqual(roles["一般職員"].status, PermissionRole.Status.DISABLED)
        self.assertEqual(roles["記録確認担当"].status, PermissionRole.Status.DISABLED)
        self.assertEqual(roles["施設管理者"].status, PermissionRole.Status.ENABLED)
        self.assertFalse(SystemUser.objects.filter(permission_role=roles["一般職員"]).exists())
        self.assertFalse(SystemUser.objects.filter(permission_role=roles["記録確認担当"]).exists())

        admin = SystemUser.objects.get()
        self.assertEqual(admin.full_name, self.admin_name)
        self.assertEqual(admin.name_kana, self.admin_kana)
        self.assertEqual(admin.email, self.admin_email)
        self.assertEqual(admin.account_type, SystemUser.AccountType.STAFF)
        self.assertEqual(admin.account_status, SystemUser.AccountStatus.ENABLED)
        self.assertEqual(admin.permission_role_id, roles["施設管理者"].pk)
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertFalse(admin.has_usable_password())
        self.assertIsNone(admin.temporary_expires_at)
        self.assertIsNone(admin.issuance_id)

        setup_id = self.get_setup_id()
        setup_history = OperationHistory.objects.filter(change_details__initial_setup_id=setup_id)
        self.assertEqual(setup_history.count(), 97)
        self.assertEqual(
            Counter(setup_history.values_list("target_entity", flat=True)),
            Counter({"No.2": 3, "No.3": 93, "No.1": 1}),
        )
        self.assertTrue(
            all(
                row.operation_type == OperationHistory.OperationType.CREATE
                and row.actor_type == OperationHistory.ActorType.SYSTEM
                and row.actor_id is None
                for row in setup_history
            )
        )
        success_log = self.get_setup_log()
        self.assertEqual(success_log.related_info["result"], "success")
        self.assertEqual(success_log.related_info["operation_history_count"], 97)
        self.assertEqual(success_log.related_info["initial_setup_id"], setup_id)

        serialized_audit = json.dumps(
            list(setup_history.values_list("change_details", flat=True)),
            ensure_ascii=False,
        )
        self.assertNotIn(self.admin_email, serialized_audit)
        self.assertNotIn("password", serialized_audit.lower())
        self.assertNotIn("token", serialized_audit.lower())

    def test_all_651_permission_values_match_approved_matrix_fingerprint_and_totals(self):
        from core.management.commands.initialize_facility import (
            APPLICABLE_OPERATIONS,
            OPERATION_FIELDS,
            ROLE_NAMES,
            Command as InitializeFacilityCommand,
        )

        self.run_initialize()
        rows = list(FunctionPermission.objects.select_related("permission_role"))
        self.assertEqual(len(rows), 93)
        self.assertEqual(len(rows) * len(OPERATION_FIELDS), 651)
        self.assertEqual(len(APPLICABLE_OPERATIONS), 31)

        expected_counts = {
            "一般職員": {"ALLOW": 47, "DENY": 69, "NOT_APPLICABLE": 101},
            "記録確認担当": {"ALLOW": 69, "DENY": 47, "NOT_APPLICABLE": 101},
            "施設管理者": {"ALLOW": 45, "DENY": 71, "NOT_APPLICABLE": 101},
        }
        all_counts = Counter()
        for role_name, counts in expected_counts.items():
            role_rows = [row for row in rows if row.permission_role.role_name == role_name]
            values = [getattr(row, field) for row in role_rows for field in OPERATION_FIELDS]
            actual_counts = Counter(values)
            self.assertEqual(
                {key: actual_counts[key] for key in ("ALLOW", "DENY", "NOT_APPLICABLE")},
                counts,
            )
            all_counts.update(actual_counts)
        self.assertEqual(
            {key: all_counts[key] for key in ("ALLOW", "DENY", "NOT_APPLICABLE")},
            {"ALLOW": 161, "DENY": 187, "NOT_APPLICABLE": 303},
        )

        # Lock the complete 651-cell matrix so a single permission change is detected.
        ordered = sorted(rows, key=lambda row: (row.permission_role.role_name, row.business_function))
        canonical = "\n".join(
            "\t".join(
                [row.permission_role.role_name, row.business_function]
                + [getattr(row, field) for field in OPERATION_FIELDS]
            )
            for row in ordered
        )
        self.assertEqual(
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            "27a5754f8a4986b396f2957c87bb4f96214c6e732d4a45e9456be8213a16ff00",
        )

        manager = {row.business_function: row for row in rows if row.permission_role.role_name == "施設管理者"}
        for role_name in ("一般職員", "記録確認担当"):
            role_rows = [row for row in rows if row.permission_role.role_name == role_name]
            history = next(row for row in role_rows if row.business_function == "OPERATION_HISTORY_VIEW")
            self.assertEqual(history.view_permission, "DENY")
        self.assertEqual(manager["OPERATION_HISTORY_VIEW"].view_permission, "ALLOW")
        for feature in ("SYSTEM_LOG_VIEW", "RECORD_DATA_EXPORT"):
            row = manager[feature]
            self.assertEqual(row.view_permission, "DENY")
            if feature == "RECORD_DATA_EXPORT":
                self.assertEqual(row.manage_permission, "DENY")

        # Runtime verification also checks each cell against its approved table-derived value.
        initializer = InitializeFacilityCommand()
        for row in rows:
            expected = initializer._permission_values(row.permission_role.role_name, row.business_function)
            self.assertEqual({field: getattr(row, field) for field in OPERATION_FIELDS}, expected)

    def test_completed_setup_rerun_is_rejected_without_duplicate_business_records(self):
        self.run_initialize()
        before = (
            SystemUser.objects.count(),
            PermissionRole.objects.count(),
            FunctionPermission.objects.count(),
            OperationHistory.objects.count(),
        )
        with self.assertRaises(CommandError):
            self.run_initialize(admin_name="別の架空管理者")
        after = (
            SystemUser.objects.count(),
            PermissionRole.objects.count(),
            FunctionPermission.objects.count(),
            OperationHistory.objects.count(),
        )
        self.assertEqual(after, before)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 1)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).count(), 1)

    def test_existing_success_marker_blocks_reinitialization(self):
        SystemLog.objects.create(
            occurred_at=datetime.now(timezone.utc),
            log_level=SystemLog.LogLevel.INFO,
            source="core.initialize_facility",
            event_details="prior setup success marker",
            related_info={"initial_setup_id": str(uuid4()), "result": "success"},
        )
        with self.assertRaises(CommandError):
            self.run_initialize()
        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(FunctionPermission.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_blank_required_admin_name_is_rejected_and_error_is_logged(self):
        with self.assertRaises(CommandError):
            self.run_initialize(admin_name="   ")
        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(FunctionPermission.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        error_log = self.get_setup_log(SystemLog.LogLevel.ERROR)
        self.assertEqual(error_log.related_info["result"], "error")

    def test_login_identifier_format_and_retry_after_unique_collision(self):
        from core.management.commands.initialize_facility import Command as InitializeFacilityCommand

        candidate_ids = ["PA-AAAAAAAAAAAA", "PA-BBBBBBBBBBBB"]
        create_user = SystemUser.objects.create_user
        user_filter = SystemUser.objects.filter
        create_calls = 0

        def collide_once(**kwargs):
            nonlocal create_calls
            create_calls += 1
            if create_calls == 1:
                raise IntegrityError("simulated unique collision")
            return create_user(**kwargs)

        def mark_first_identifier_as_existing(*args, **kwargs):
            if kwargs.get("login_identifier") == candidate_ids[0]:
                return SimpleNamespace(exists=lambda: True)
            return user_filter(*args, **kwargs)

        with (
            patch.object(InitializeFacilityCommand, "_new_login_identifier", side_effect=candidate_ids) as generate,
            patch.object(SystemUser.objects, "create_user", side_effect=collide_once),
            patch.object(SystemUser.objects, "filter", side_effect=mark_first_identifier_as_existing),
        ):
            self.run_initialize()

        admin = SystemUser.objects.get()
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(create_calls, 2)
        self.assertEqual(admin.login_identifier, candidate_ids[1])
        self.assertRegex(admin.login_identifier, r"^PA-[A-HJ-KM-NP-Z2-9]{12}$")
        self.assertFalse(any(char in admin.login_identifier for char in "01ILO"))

    def test_login_identifier_collision_retries_at_most_five_times(self):
        from core.management.commands.initialize_facility import Command as InitializeFacilityCommand

        with (
            patch.object(InitializeFacilityCommand, "_new_login_identifier", return_value="PA-AAAAAAAAAAAA") as generate,
            patch.object(SystemUser.objects, "create_user", side_effect=IntegrityError("simulated collision")),
            patch.object(SystemUser.objects, "filter", return_value=SimpleNamespace(exists=lambda: True)),
        ):
            with self.assertRaises(CommandError):
                self.run_initialize()

        self.assertEqual(generate.call_count, 5)
        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_mid_setup_failure_rolls_back_every_setup_record(self):
        from core.management.commands.initialize_facility import Command as InitializeFacilityCommand

        create_permissions = InitializeFacilityCommand._create_permissions

        def create_then_fail(command, role_map):
            create_permissions(command, role_map)
            raise RuntimeError("injected setup failure")

        with patch.object(InitializeFacilityCommand, "_create_permissions", create_then_fail):
            with self.assertRaises(CommandError):
                self.run_initialize()

        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(FunctionPermission.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 0)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).count(), 1)

    def test_operation_history_failure_rolls_back_and_records_only_error_log(self):
        with patch.object(OperationHistory.objects, "bulk_create", side_effect=RuntimeError("injected history failure")):
            with self.assertRaises(CommandError):
                self.run_initialize()
        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(FunctionPermission.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 0)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).count(), 1)

    def test_success_log_failure_rolls_back_setup_before_independent_error_log(self):
        create_log = SystemLog.objects.create

        def fail_success_log(**kwargs):
            if kwargs.get("log_level") == SystemLog.LogLevel.INFO:
                raise RuntimeError("injected success log failure")
            return create_log(**kwargs)

        with patch.object(SystemLog.objects, "create", side_effect=fail_success_log):
            with self.assertRaises(CommandError):
                self.run_initialize()

        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(FunctionPermission.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 0)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).count(), 1)

    def test_error_log_failure_does_not_restore_rolled_back_setup_data(self):
        with (
            patch.object(OperationHistory.objects, "bulk_create", side_effect=RuntimeError("injected failure")),
            patch.object(SystemLog.objects, "create", side_effect=RuntimeError("injected log failure")),
        ):
            with self.assertRaises(CommandError):
                self.run_initialize()
        self.assertEqual(PermissionRole.objects.count(), 0)
        self.assertEqual(FunctionPermission.objects.count(), 0)
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(SystemLog.objects.count(), 0)


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL advisory locks are required")
class InitializeFacilityConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def test_concurrent_initialization_is_serialized_and_only_one_succeeds(self):
        from core.management.commands.initialize_facility import Command as InitializeFacilityCommand

        first_inside_transaction = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        outcomes = []
        original_create_roles = InitializeFacilityCommand._create_roles

        def pause_first_after_lock(command):
            if threading.current_thread().name == "setup-first":
                first_inside_transaction.set()
                if not release_first.wait(timeout=10):
                    raise TimeoutError("test did not release the first setup thread")
            return original_create_roles(command)

        def run_command(name, admin_name):
            close_old_connections()
            if name == "setup-second":
                second_started.set()
            try:
                call_command(
                    "initialize_facility",
                    admin_name=admin_name,
                    stdout=StringIO(),
                    stderr=StringIO(),
                )
                outcomes.append((name, "success"))
            except CommandError:
                outcomes.append((name, "rejected"))
            finally:
                close_old_connections()

        with patch.object(InitializeFacilityCommand, "_create_roles", pause_first_after_lock):
            first = threading.Thread(target=run_command, args=("setup-first", "架空管理者A"), name="setup-first")
            second = threading.Thread(target=run_command, args=("setup-second", "架空管理者B"), name="setup-second")
            first.start()
            self.assertTrue(first_inside_transaction.wait(timeout=10))
            second.start()
            self.assertTrue(second_started.wait(timeout=10))

            waiting_deadline = time.monotonic() + 10
            lock_wait_observed = False
            while time.monotonic() < waiting_deadline:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted)"
                    )
                    lock_wait_observed = cursor.fetchone()[0]
                if lock_wait_observed:
                    break
                time.sleep(0.02)
            release_first.set()
            first.join(timeout=15)
            second.join(timeout=15)

        self.assertTrue(lock_wait_observed, "second execution did not wait on the transaction advisory lock")
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(sorted(result for _, result in outcomes), ["rejected", "success"])
        self.assertEqual(PermissionRole.objects.count(), 3)
        self.assertEqual(FunctionPermission.objects.count(), 93)
        self.assertEqual(SystemUser.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.count(), 97)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 1)
