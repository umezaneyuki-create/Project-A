from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from django.utils import timezone

from .models import (
    FacilityUser,
    FunctionPermission,
    HealthMeasurementRecord,
    HealthRecord,
    OperationHistory,
    PermissionRole,
    SystemSetting,
    SystemUser,
    WaterRecord,
)


class RemainingHealthVoiceFieldTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="残り健康入力テスト",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-REMAINH00001", password="Test-Health-Only-2026!",
            permission_role=self.role, full_name="架空の健康入力職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="HEALTH_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.ALLOW,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.user = FacilityUser.objects.create(
            full_name="架空の健康入力対象者", name_kana="カクウノケンコウニュウリョク",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today,
        )
        for code in (
            "HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
            "HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_STATUS",
        ):
            SystemSetting.objects.create(
                setting_code=code, setting_name=code, setting_category="公開初期値",
                setting_value="非公開", value_type="区分", is_active=True,
            )

    def _save_note(self, note, *, record=None):
        from .services.health_records import issue_health_special_note_token, save_health_special_note

        token = issue_health_special_note_token(
            actor_id=self.staff.pk, facility_user_id=self.user.pk,
            target_date=self.today, health_record=record,
        )
        return save_health_special_note(
            SimpleNamespace(user=self.staff), facility_user_id=self.user.pk,
            target_date=self.today, special_note=note, token=token,
        )

    def test_health_note_create_makes_only_minimal_no16_and_audits(self):
        result = self._save_note("朝の様子を確認")
        record = result.record
        self.assertTrue(result.created)
        self.assertEqual(record.special_note, "朝の様子を確認")
        self.assertEqual(record.confirmation_status, HealthRecord.ConfirmationStatus.UNCONFIRMED)
        self.assertIsNone(record.confirmed_by_id)
        self.assertIsNone(record.confirmed_at)
        self.assertIsNone(record.confirmed_temperature)
        self.assertIsNone(record.confirmed_temperature_source_id)
        self.assertEqual(record.special_note_publish_status, HealthRecord.PublishStatus.PRIVATE)
        self.assertFalse(HealthMeasurementRecord.objects.exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16").count(), 1)

    def test_health_note_edit_changes_only_note_and_noop_does_not_add_history(self):
        record = HealthRecord.objects.create(
            facility_user=self.user, target_date=self.today,
            confirmed_temperature=Decimal("36.7"), confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(), special_note="旧記録",
        )
        source = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=timezone.now(), measured_by=self.staff,
            temperature=Decimal("36.7"),
        )
        record.confirmed_temperature_source = source
        record.save(update_fields=("confirmed_temperature_source",))
        before = OperationHistory.objects.filter(target_entity="No.16").count()
        self._save_note("新しい記録", record=record)
        record.refresh_from_db()
        self.assertEqual(record.special_note, "新しい記録")
        self.assertEqual(record.confirmed_temperature, Decimal("36.7"))
        self.assertEqual(record.confirmed_temperature_source_id, source.pk)
        self.assertEqual(record.confirmation_status, HealthRecord.ConfirmationStatus.CONFIRMED)
        self.assertEqual(record.confirmed_by_id, self.staff.pk)
        self.assertEqual(record.confirmation_comment, "")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16").count(), before + 1)
        self._save_note("新しい記録", record=record)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16").count(), before + 1)

    def test_individual_adoption_saves_comment_in_same_no16_history(self):
        record = HealthRecord.objects.create(facility_user=self.user, target_date=self.today)
        measurement = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=timezone.now(), measured_by=self.staff,
            temperature=Decimal("37.1"),
        )
        from .services.health_records import adopt_health_measurement, issue_health_adoption_token

        token = issue_health_adoption_token(
            actor_id=self.staff.pk, health_record=record, measurement=measurement, group="temperature",
        )
        adopt_health_measurement(
            SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=measurement.pk, group="temperature", token=token,
            confirmation_comment="  個別に確認  ",
        )
        record.refresh_from_db()
        self.assertEqual(record.confirmed_temperature, Decimal("37.1"))
        self.assertEqual(record.confirmation_comment, "個別に確認")
        history = OperationHistory.objects.get(target_entity="No.16", operation_type=OperationHistory.OperationType.CONFIRM)
        self.assertEqual(history.change_details["before"]["confirmation_comment"], "")
        self.assertEqual(history.change_details["after"]["confirmation_comment"], "個別に確認")

    def test_failed_individual_adoption_does_not_save_comment(self):
        record = HealthRecord.objects.create(facility_user=self.user, target_date=self.today)
        measurement = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=timezone.now(), measured_by=self.staff, pulse=72,
        )
        from .services.health_records import HealthRecordOperationError, adopt_health_measurement, issue_health_adoption_token

        token = issue_health_adoption_token(
            actor_id=self.staff.pk, health_record=record, measurement=measurement, group="temperature",
        )
        with self.assertRaises(HealthRecordOperationError):
            adopt_health_measurement(
                SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, group="temperature", token=token,
                confirmation_comment="保存されてはいけない",
            )
        record.refresh_from_db()
        self.assertEqual(record.confirmation_comment, "")
        self.assertEqual(record.confirmation_status, HealthRecord.ConfirmationStatus.UNCONFIRMED)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.16", operation_type="確認").exists())


class RemainingWaterVoiceFieldTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="残り水分入力テスト",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-REMAINW00001", password="Test-Water-Only-2026!",
            permission_role=self.role, full_name="架空の水分入力職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="WATER_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.user = FacilityUser.objects.create(
            full_name="架空の水分入力対象者", name_kana="カクウノスイブンニュウリョク",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today,
        )
        SystemSetting.objects.create(
            setting_code="WATER_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
            setting_name="水分特記初期公開", setting_category="公開初期値",
            setting_value="非公開", value_type="区分", is_active=True,
        )

    def _entry(self, *, entry_type="note_only", cup_count=None, token=None):
        from .services.water_records import issue_water_entry_token, register_water_entry

        token = token or issue_water_entry_token(actor_id=self.staff.pk, facility_user_id=self.user.pk)
        return register_water_entry(
            SimpleNamespace(user=self.staff), self.user.pk, token,
            entry_type=entry_type, cup_count=cup_count, drink_type="水",
            special_note="飲水を促した",
        )

    def test_note_only_water_record_needs_no_conversion_and_is_not_aggregated(self):
        result = self._entry()
        record = result.record
        self.assertIsNone(record.cup_count)
        self.assertIsNone(record.cup_ml)
        self.assertEqual(record.note_confirmation_status, WaterRecord.NoteConfirmationStatus.UNCONFIRMED)
        self.assertIsNone(record.note_confirmed_by_id)
        self.assertIsNone(record.note_confirmed_at)
        self.assertEqual(record.note_publish_status, WaterRecord.NotePublishStatus.PRIVATE)
        from .services.water_records import water_day_summary

        summary = water_day_summary(self.user)
        self.assertEqual(summary["cup_count"], 0)
        self.assertEqual(summary["estimated_ml"], 0)
        self.assertIsNone(summary["last_water"])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 1)

    def test_cups_and_note_uses_current_conversion_and_is_idempotent(self):
        setting = SystemSetting.objects.create(
            setting_code="WATER_CUP_STANDARD_ML", setting_name="標準杯", setting_category="水分",
            setting_value="250", value_type="整数", unit="mL", is_active=True,
        )
        from .services.water_records import issue_water_entry_token

        token = issue_water_entry_token(actor_id=self.staff.pk, facility_user_id=self.user.pk)
        first = self._entry(entry_type="cups_and_note", cup_count=2, token=token)
        second = self._entry(entry_type="cups_and_note", cup_count=2, token=token)
        self.assertEqual(first.record.pk, second.record.pk)
        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual((first.record.cup_count, first.record.cup_ml), (2, 250))
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 1)
        setting.setting_value = "300"
        setting.save(update_fields=("setting_value",))
        first.record.refresh_from_db()
        self.assertEqual(first.record.cup_ml, 250)

    def test_create_only_page_does_not_disclose_existing_note_or_summary(self):
        record = WaterRecord.objects.create(
            facility_user=self.user, recorded_by=self.staff, cup_count=None, cup_ml=None,
            special_note="SENSITIVE_TEST_NOTE_391", note_publish_status=WaterRecord.NotePublishStatus.PRIVATE,
            note_confirmation_status=WaterRecord.NoteConfirmationStatus.UNCONFIRMED,
        )
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        client = self.client
        client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier, "password": "Test-Water-Only-2026!",
        })
        response = client.get(f"/staff/water-records/{self.user.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "SENSITIVE_TEST_NOTE_391")
        self.assertNotContains(response, "合計")
        self.assertNotContains(response, "未確認")
        self.assertContains(response, "特記事項")

    def test_cups_and_note_requires_valid_conversion_but_note_only_does_not(self):
        from .services.water_records import WaterRecordOperationError

        with self.assertRaises(WaterRecordOperationError):
            self._entry(entry_type="cups_and_note", cup_count=1)
        self.assertFalse(WaterRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.20").exists())
        self._entry(entry_type="note_only")
        self.assertEqual(WaterRecord.objects.count(), 1)

    def test_no_view_and_no_create_denies_water_page(self):
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.create_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission", "create_permission"))
        self.client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier, "password": "Test-Water-Only-2026!",
        })
        response = self.client.get(f"/staff/water-records/{self.user.pk}/")
        self.assertEqual(response.status_code, 403)
