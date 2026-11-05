from datetime import date, datetime, timezone
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, models, transaction
from django.db.models import BigAutoField, OneToOneField, ProtectedError
from django.test import SimpleTestCase, TestCase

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
