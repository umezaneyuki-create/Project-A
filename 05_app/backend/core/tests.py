import hashlib
import csv
import json
import re
import threading
import time
import unittest
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, close_old_connections, connection, models, transaction
from django.db.models import BigAutoField, OneToOneField, ProtectedError
from django.http import HttpResponse
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.test.utils import override_settings
from django.utils import timezone as django_timezone

from .models import (
    BathSlot,
    BathPlan,
    BathRecord,
    ContactMessage,
    ContactMessageDraft,
    ContactMessageDraftRecipient,
    ActivityMaster,
    ActivityPlan,
    ActivityRecord,
    ActivityObservationRecord,
    BUSINESS_FUNCTION_CODES,
    FacilityUser,
    FunctionPermission,
    HolidayDetail,
    HolidayYear,
    HealthMeasurementRecord,
    HealthRecord,
    LoginAttemptState,
    MealMenu,
    MealMenuSource,
    MealRecord,
    Notebook,
    NotebookPhotoRelation,
    OtherRecord,
    OperationHistory,
    Photo,
    PhotoFacilityUserRelation,
    PermissionRole,
    SystemLog,
    FacilityCalendar,
    FacilityOperationVersion,
    SystemSetting,
    WaterRecord,
    VisitPlanChange,
    WeeklyPlanVersion,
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


class FacilitySettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="設定管理テスト",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.user = SystemUser.objects.create_user(
            login_identifier="PA-SETTINGS0001",
            password="Facility-Settings-Test-Password-1",
            permission_role=cls.role,
            full_name="設定管理テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for code in ("BASIC_WEEKLY_PLAN", "FACILITY_OPERATION_SETTING", "BATH_RECORD_SETTING"):
            FunctionPermission.objects.create(
                permission_role=cls.role,
                business_function=code,
                view_permission=FunctionPermission.PermissionValue.ALLOW,
                create_permission=FunctionPermission.PermissionValue.ALLOW,
                edit_permission=FunctionPermission.PermissionValue.DENY,
                delete_permission=FunctionPermission.PermissionValue.DENY,
                confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                manage_permission=FunctionPermission.PermissionValue.ALLOW,
            )
        cls.facility_user = FacilityUser.objects.create(
            full_name="設定対象利用者",
            name_kana="セッテイタイショウリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2026, 11, 1),
        )

    def setUp(self):
        from types import SimpleNamespace
        self.request = SimpleNamespace(user=self.user)

    def _weekly_values(self, effective_date=date(2026, 11, 1)):
        from core.services.facility_operations import WEEKLY_FIELDS
        return {"effective_date": effective_date, **{name: WeeklyPlanVersion.DayValue.YES for name in WEEKLY_FIELDS}}

    def _operation_values(self, effective_date=None):
        from core.services.facility_operations import OPERATION_FIELDS
        return {
            "effective_date": effective_date or django_timezone.localdate(),
            **{name: FacilityOperationVersion.DayValue.OPEN for name in OPERATION_FIELDS},
            "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
        }

    def test_no37_requires_all_fourteen_explicit_values_and_prevents_duplicate_registered_version(self):
        from core.services.facility_operations import FacilityOperationError, register_weekly_plan
        values = self._weekly_values()
        with self.assertRaises(FacilityOperationError):
            register_weekly_plan(self.request, self.facility_user, {k: v for k, v in values.items() if k != "bathing_sat"})
        first = register_weekly_plan(self.request, self.facility_user, values)
        self.assertEqual(first.bathing_sat, "○")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37").count(), 1)
        with self.assertRaises(FacilityOperationError):
            register_weekly_plan(self.request, self.facility_user, values)
        first.version_status = WeeklyPlanVersion.VersionStatus.RETRACTED
        first.save(update_fields=("version_status",))
        second = register_weekly_plan(self.request, self.facility_user, values)
        self.assertNotEqual(first.pk, second.pk)

    def test_no38_initial_registration_is_explicit_and_cannot_be_repeated(self):
        from core.services.facility_operations import FacilityOperationError, register_initial_operation_version
        values = self._operation_values()
        version = register_initial_operation_version(self.request, values)
        self.assertEqual(version.holiday_policy, "原則休業")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.38").count(), 1)
        with self.assertRaises(FacilityOperationError):
            register_initial_operation_version(self.request, values)

    def test_no31_exception_overrides_weekday_and_holiday_data_is_marked_unconfirmed(self):
        from core.services.facility_operations import evaluate_facility_day, register_initial_operation_version, register_weekly_plan
        today = django_timezone.localdate()
        register_weekly_plan(self.request, self.facility_user, self._weekly_values())
        register_initial_operation_version(self.request, self._operation_values(today))
        target = today + timedelta(days=1)
        result = evaluate_facility_day(self.facility_user, target)
        self.assertTrue(result.in_service)
        self.assertTrue(result.operating)
        self.assertTrue(result.holiday_unconfirmed)
        FacilityCalendar.objects.create(target_date=target, day_type=FacilityCalendar.DayType.CLOSED)
        result = evaluate_facility_day(self.facility_user, target)
        self.assertFalse(result.operating)
        self.assertEqual(result.reason, "施設カレンダー例外")

    def test_confirmed_holiday_uses_policy_without_opening_a_closed_weekday(self):
        from core.services.facility_operations import evaluate_facility_day, register_initial_operation_version, register_weekly_plan
        today = django_timezone.localdate()
        target = today + timedelta(days=(7 - today.weekday()) % 7)
        self.facility_user.start_date = today
        self.facility_user.save(update_fields=("start_date",))
        register_weekly_plan(self.request, self.facility_user, self._weekly_values(today))
        values = self._operation_values(today)
        weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[target.weekday()]
        register_initial_operation_version(self.request, values)
        self.assertFalse(evaluate_facility_day(self.facility_user, target, confirmed_holidays=(target,), holiday_data_confirmed=True).operating)
        FacilityOperationVersion.objects.update(holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN)
        self.assertTrue(evaluate_facility_day(self.facility_user, target, confirmed_holidays=(target,), holiday_data_confirmed=True).operating)
        FacilityOperationVersion.objects.update(**{weekday: FacilityOperationVersion.DayValue.CLOSED})
        self.assertFalse(evaluate_facility_day(self.facility_user, target, confirmed_holidays=(target,), holiday_data_confirmed=True).operating)

    def test_no31_unique_date_and_extra_open_exception(self):
        from core.services.facility_operations import evaluate_facility_day, register_initial_operation_version, register_weekly_plan
        today = django_timezone.localdate()
        target = today + timedelta(days=1)
        self.facility_user.start_date = today
        self.facility_user.save(update_fields=("start_date",))
        register_weekly_plan(self.request, self.facility_user, self._weekly_values(today))
        values = self._operation_values(today)
        weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[target.weekday()]
        values[weekday] = FacilityOperationVersion.DayValue.CLOSED
        register_initial_operation_version(self.request, values)
        FacilityCalendar.objects.create(target_date=target, day_type=FacilityCalendar.DayType.EXTRA_OPEN)
        self.assertTrue(evaluate_facility_day(self.facility_user, target).operating)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FacilityCalendar.objects.create(target_date=target, day_type=FacilityCalendar.DayType.CLOSED)

    def test_no4_service_period_and_weekly_version_selection_are_date_based(self):
        from core.services.facility_operations import evaluate_facility_day, register_initial_operation_version, register_weekly_plan
        today = django_timezone.localdate()
        self.facility_user.start_date = today
        self.facility_user.save(update_fields=("start_date",))
        register_initial_operation_version(self.request, self._operation_values(today))
        monday = today + timedelta(days=(7 - today.weekday()) % 7)
        old = self._weekly_values(today)
        old[f"attendance_{('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')[monday.weekday()]}"] = WeeklyPlanVersion.DayValue.NO
        register_weekly_plan(self.request, self.facility_user, old)
        new = self._weekly_values(monday + timedelta(days=1))
        register_weekly_plan(self.request, self.facility_user, new)
        register_weekly_plan(self.request, self.facility_user, self._weekly_values(today + timedelta(days=8)))
        self.facility_user.suspension_start_date = today + timedelta(days=5)
        self.facility_user.resumption_date = today + timedelta(days=8)
        self.facility_user.end_date = today + timedelta(days=10)
        self.facility_user.save(update_fields=("suspension_start_date", "resumption_date", "end_date"))
        self.assertFalse(evaluate_facility_day(self.facility_user, today - timedelta(days=1)).in_service)
        self.assertFalse(evaluate_facility_day(self.facility_user, monday).attendance)
        self.assertFalse(evaluate_facility_day(self.facility_user, today + timedelta(days=6)).in_service)
        self.assertTrue(evaluate_facility_day(self.facility_user, today + timedelta(days=8)).in_service)
        self.assertFalse(evaluate_facility_day(self.facility_user, today + timedelta(days=11)).in_service)

    def test_no4_start_and_resumption_dates_require_same_day_no37_version(self):
        from core.services.facility_operations import evaluate_facility_day, register_initial_operation_version, register_weekly_plan
        today = django_timezone.localdate()
        self.facility_user.start_date = today
        self.facility_user.save(update_fields=("start_date",))
        register_initial_operation_version(self.request, self._operation_values(today))
        register_weekly_plan(self.request, self.facility_user, self._weekly_values(today - timedelta(days=1)))
        self.assertFalse(evaluate_facility_day(self.facility_user, today).in_service)
        register_weekly_plan(self.request, self.facility_user, self._weekly_values(today))
        self.assertTrue(evaluate_facility_day(self.facility_user, today).in_service)

    def test_water_setting_range_same_value_and_audit_are_atomic(self):
        from core.services.facility_operations import FacilityOperationError, save_water_cup_ml
        setting, changed = save_water_cup_ml(self.request, "150")
        self.assertTrue(changed)
        self.assertEqual(setting.setting_value, "150")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 1)
        _, changed = save_water_cup_ml(self.request, "150")
        self.assertFalse(changed)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 1)
        for invalid in ("0", "1001", "1.5", "abc"):
            with self.subTest(invalid=invalid), self.assertRaises(FacilityOperationError):
                save_water_cup_ml(self.request, invalid)

    def test_settings_pages_require_permissions_and_expose_only_initial_or_water_setting(self):
        self.client.force_login(self.user)
        operation = self.client.get("/staff/settings/facility-operation/")
        water = self.client.get("/staff/settings/water-cup/")
        self.assertEqual(operation.status_code, 200)
        self.assertContains(operation, "初回登録")
        self.assertEqual(operation.context["form"].fields["sunday"].choices[0][0], "")
        self.assertEqual(operation.context["form"].fields["holiday_policy"].choices[0][0], "")
        self.assertEqual(water.status_code, 200)
        self.assertContains(water, "水分1杯の標準換算量")
        self.assertNotContains(water, "連絡帳自動公開時刻")

    def test_water_setting_requires_preview_then_confirm_and_does_not_change_old_records(self):
        self.client.force_login(self.user)
        from core.models import WaterRecord
        old_record = WaterRecord.objects.create(
            facility_user=self.facility_user, recorded_by=self.user, cup_count=2, cup_ml=200,
        )
        preview = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "water", "milliliters": "250",
        })
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "変更前")
        self.assertContains(preview, "未設定")
        self.assertContains(preview, "250")
        self.assertContains(preview, "新規水分記録へ適用")
        self.assertContains(preview, "過去の水分記録の換算量は変更しません")
        self.assertContains(preview, "確定して保存")
        self.assertContains(preview, "data-confirm-cancel")
        self.assertFalse(SystemSetting.objects.filter(setting_code="WATER_CUP_STANDARD_ML").exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.32").exists())

        canceled = self.client.get("/staff/settings/water-cup/")
        self.assertEqual(canceled.status_code, 200)
        self.assertFalse(SystemSetting.objects.filter(setting_code="WATER_CUP_STANDARD_ML").exists())

        confirmation = preview.context["confirmation"]
        payload = {
            "setting_action": "water", "confirmation_step": "confirm",
            "confirmation_token": confirmation["token"],
            **{item["name"]: item["value"] for item in confirmation["fields"]},
        }
        saved = self.client.post("/staff/settings/water-cup/", payload)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(SystemSetting.objects.get(setting_code="WATER_CUP_STANDARD_ML").setting_value, "250")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 1)
        old_record.refresh_from_db()
        self.assertEqual((old_record.cup_count, old_record.cup_ml), (2, 200))

        same_preview = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "water", "milliliters": "250",
        })
        same_confirmation = same_preview.context["confirmation"]
        self.client.post("/staff/settings/water-cup/", {
            "setting_action": "water", "confirmation_step": "confirm",
            "confirmation_token": same_confirmation["token"],
            **{item["name"]: item["value"] for item in same_confirmation["fields"]},
        })
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 1)

    def test_water_setting_invalid_or_unconfirmed_values_are_not_saved(self):
        self.client.force_login(self.user)
        invalid = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "water", "milliliters": "1001",
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertFalse(SystemSetting.objects.filter(setting_code="WATER_CUP_STANDARD_ML").exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.32").exists())

        direct = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "water", "confirmation_step": "confirm", "milliliters": "250",
        })
        self.assertEqual(direct.status_code, 200)
        self.assertFalse(SystemSetting.objects.filter(setting_code="WATER_CUP_STANDARD_ML").exists())

    def test_health_threshold_preview_confirms_all_nine_values_before_atomic_save(self):
        from core.services.facility_operations import HEALTH_THRESHOLD_FIELDS
        self.client.force_login(self.user)
        values = {field: "" for field in HEALTH_THRESHOLD_FIELDS}
        values.update({"temperature_lower": "35.0", "temperature_upper": "38.0",
                       "systolic_lower": "90", "systolic_upper": "140"})
        preview = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "health", **values,
        })
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(len(preview.context["confirmation"]["rows"]), 9)
        self.assertContains(preview, "当日の健康測定における「要確認」表示")
        self.assertContains(preview, "No.16確定値")
        self.assertContains(preview, "測定値")
        self.assertContains(preview, "未設定")
        self.assertFalse(SystemSetting.objects.filter(setting_category="健康測定").exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.32").exists())

        canceled = self.client.get("/staff/settings/water-cup/")
        self.assertEqual(canceled.status_code, 200)
        self.assertFalse(SystemSetting.objects.filter(setting_category="健康測定").exists())

        confirmation = preview.context["confirmation"]
        payload = {
            "setting_action": "health", "confirmation_step": "confirm",
            "confirmation_token": confirmation["token"],
            **{item["name"]: item["value"] for item in confirmation["fields"]},
        }
        saved = self.client.post("/staff/settings/water-cup/", payload)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(SystemSetting.objects.filter(setting_category="健康測定", is_active=True).count(), 4)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 4)

    def test_health_threshold_confirmation_rejects_missing_tampered_and_expired_tokens(self):
        from django.core import signing
        from core.services.facility_operations import HEALTH_THRESHOLD_FIELDS
        self.client.force_login(self.user)
        values = {field: "" for field in HEALTH_THRESHOLD_FIELDS}
        values["temperature_lower"] = "35.5"
        preview = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "health", **values,
        })
        self.assertEqual(preview.status_code, 200)
        confirmation = preview.context["confirmation"]
        base_payload = {
            "setting_action": "health", "confirmation_step": "confirm",
            **{item["name"]: item["value"] for item in confirmation["fields"]},
        }

        attempts = [
            {**base_payload},
            {**base_payload, "confirmation_token": confirmation["token"][:-1] +
             ("A" if confirmation["token"][-1] != "A" else "B")},
        ]
        signed_data = signing.loads(
            confirmation["token"], salt="core.water-cup-setting-confirmation",
        )
        with patch("django.core.signing.time.time", return_value=1):
            expired_token = signing.dumps(
                signed_data, salt="core.water-cup-setting-confirmation",
            )
        attempts.append({**base_payload, "confirmation_token": expired_token})

        for payload in attempts:
            with self.subTest(token=payload.get("confirmation_token", "missing")):
                response = self.client.post("/staff/settings/water-cup/", payload)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(SystemSetting.objects.filter(setting_category="健康測定").exists())
                self.assertFalse(OperationHistory.objects.filter(target_entity="No.32").exists())

    def test_view_only_bath_record_settings_user_has_home_link_but_cannot_post(self):
        FunctionPermission.objects.filter(
            permission_role=self.role, business_function="BATH_RECORD_SETTING",
        ).update(manage_permission=FunctionPermission.PermissionValue.DENY)
        self.client.force_login(self.user)
        home = self.client.get("/staff/")
        self.assertContains(home, "入浴・記録設定（水分・健康基準値）")
        self.assertEqual(self.client.get("/staff/settings/water-cup/").status_code, 200)
        denied = self.client.post("/staff/settings/water-cup/", {
            "setting_action": "water", "milliliters": "250",
        })
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(SystemSetting.objects.filter(setting_code="WATER_CUP_STANDARD_ML").exists())

    def test_bath_record_settings_without_view_permission_has_no_home_link_or_direct_get(self):
        FunctionPermission.objects.filter(
            permission_role=self.role, business_function="BATH_RECORD_SETTING",
        ).update(view_permission=FunctionPermission.PermissionValue.DENY,
                 manage_permission=FunctionPermission.PermissionValue.DENY)
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get("/staff/"), "入浴・記録設定（水分・健康基準値）")
        self.assertEqual(self.client.get("/staff/settings/water-cup/").status_code, 403)

    def test_missing_permission_refuses_write_without_creating_records(self):
        from core.services.facility_operations import FacilityOperationError, save_water_cup_ml
        FunctionPermission.objects.filter(permission_role=self.role, business_function="BATH_RECORD_SETTING").update(
            manage_permission=FunctionPermission.PermissionValue.DENY
        )
        with self.assertRaises(FacilityOperationError):
            save_water_cup_ml(self.request, "250")
        self.assertFalse(SystemSetting.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.32").exists())

    def test_audit_failure_rolls_back_setting_write(self):
        from core.services.facility_operations import save_water_cup_ml
        with patch("core.services.facility_operations.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                save_water_cup_ml(self.request, "200")
        self.assertFalse(SystemSetting.objects.filter(setting_code="WATER_CUP_STANDARD_ML").exists())

    def test_health_thresholds_are_optional_independent_and_audited_only_when_changed(self):
        from core.services.facility_operations import HEALTH_THRESHOLD_FIELDS, health_threshold_settings, save_health_thresholds
        values = {key: None for key in HEALTH_THRESHOLD_FIELDS}
        values.update({"temperature_lower": Decimal("35.0"), "temperature_upper": Decimal("38.0"),
                       "systolic_lower": 90, "systolic_upper": 140, "oxygen_saturation_lower": 92})
        saved = save_health_thresholds(self.request, values)
        self.assertEqual(saved["temperature_lower"], "35.0")
        self.assertEqual(saved["systolic_lower"], "90")
        self.assertEqual(saved["pulse_lower"], "")
        self.assertEqual(SystemSetting.objects.filter(setting_category="健康測定", is_active=True).count(), 5)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 5)
        save_health_thresholds(self.request, values)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 5)
        values["temperature_lower"] = None
        save_health_thresholds(self.request, values)
        disabled = SystemSetting.objects.get(setting_code="健康_体温_下限")
        self.assertFalse(disabled.is_active)
        self.assertNotEqual(disabled.setting_value, "")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 6)

    def test_health_threshold_settings_and_no29_history_roll_back_together(self):
        from core.services.facility_operations import HEALTH_THRESHOLD_FIELDS, save_health_thresholds
        values = {key: None for key in HEALTH_THRESHOLD_FIELDS}
        values["temperature_lower"] = Decimal("35.5")
        with patch("core.services.facility_operations.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                save_health_thresholds(self.request, values)
        self.assertFalse(SystemSetting.objects.filter(setting_category="健康測定").exists())

    def test_health_threshold_form_validates_pairs_formats_and_no_medical_defaults(self):
        from core.forms import HealthThresholdForm
        valid = HealthThresholdForm({"temperature_lower": "35.5", "systolic_lower": "90", "oxygen_saturation_lower": "0"})
        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertNotIn("confirm_health_settings", valid.fields)
        bad_pair = HealthThresholdForm({"pulse_lower": "80", "pulse_upper": "80"})
        self.assertFalse(bad_pair.is_valid())
        bad_fraction = HealthThresholdForm({"temperature_lower": "35.55"})
        self.assertFalse(bad_fraction.is_valid())
        bad_spo2 = HealthThresholdForm({"oxygen_saturation_lower": "101"})
        self.assertFalse(bad_spo2.is_valid())
        self.assertIsNone(HealthThresholdForm().initial.get("temperature_lower"))


class BathSlotSettingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager_role = PermissionRole.objects.create(
            role_name="入浴枠管理テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.manager = SystemUser.objects.create_user(
            login_identifier="PA-BATHMANAGE01", password="Bath-Slot-Manager-Password-1",
            permission_role=cls.manager_role, full_name="入浴枠管理職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=cls.manager_role, business_function="BATH_SLOT_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        cls.viewer_role = PermissionRole.objects.create(
            role_name="入浴枠閲覧テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.viewer = SystemUser.objects.create_user(
            login_identifier="PA-BATHVIEWER01", password="Bath-Slot-Viewer-Password-1",
            permission_role=cls.viewer_role, full_name="入浴枠閲覧職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=cls.viewer_role, business_function="BATH_SLOT_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            manage_permission=FunctionPermission.PermissionValue.DENY,
            create_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )

    def setUp(self):
        self.request = SimpleNamespace(user=self.manager)

    @staticmethod
    def values(**overrides):
        values = {
            "overall_start": "09:00", "overall_end": "12:00", "break_enabled": False,
            "break_start": "", "break_end": "", "standard_minutes": 60,
        }
        return {**values, **overrides}

    def preview(self, values=None):
        from core.services.bath_slots import create_preview_token
        return create_preview_token(actor_id=self.manager.pk, values=values or self.values())

    def save(self, values=None, token=None):
        from core.services.bath_slots import confirm_settings
        values = values or self.values()
        if token is None:
            _normalized, _slots, token = self.preview(values)
        return confirm_settings(self.request, values, token)

    def test_t19_1_01_no_break_generation_creates_complete_sequential_slots(self):
        from core.services.bath_slots import normalize_values
        normalized, slots = normalize_values(self.values())
        self.assertEqual([slot["slot_number"] for slot in slots], [1, 2, 3])
        self.assertEqual([(slot["start_time"].strftime("%H:%M"), slot["end_time"].strftime("%H:%M")) for slot in slots],
                         [("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00")])
        self.assertEqual({slot["slot_type"] for slot in slots}, {BathSlot.SlotType.NONE})

    def test_t19_1_02_break_splits_morning_and_afternoon_without_overlap(self):
        from core.services.bath_slots import normalize_values
        _normalized, slots = normalize_values(self.values(
            overall_end="16:00", break_enabled=True, break_start="12:00", break_end="13:00",
        ))
        self.assertEqual([slot["slot_type"] for slot in slots], [BathSlot.SlotType.AM] * 3 + [BathSlot.SlotType.PM] * 3)
        self.assertFalse(any(slot["start_time"].strftime("%H:%M") < "13:00" and slot["end_time"].strftime("%H:%M") > "12:00" for slot in slots))
        self.assertEqual([slot["slot_number"] for slot in slots], list(range(1, 7)))

    def test_t19_1_03_break_disabled_ignores_and_clears_saved_break_values(self):
        from core.services.bath_slots import normalize_values
        normalized, slots = normalize_values(self.values(break_start="10:00", break_end="11:00"))
        self.assertEqual((normalized["break_start"], normalized["break_end"]), ("", ""))
        self.assertTrue(all(slot["slot_type"] == BathSlot.SlotType.NONE for slot in slots))

    def test_t19_1_04_fractional_tail_is_not_created_or_shortened(self):
        from core.services.bath_slots import normalize_values
        _normalized, slots = normalize_values(self.values(overall_end="11:30"))
        self.assertEqual(len(slots), 2)
        self.assertEqual(slots[-1]["end_time"].strftime("%H:%M"), "11:00")

    def test_t19_1_05_requires_at_least_one_complete_slot(self):
        from core.services.bath_slots import BathSlotOperationError, normalize_values
        with self.assertRaises(BathSlotOperationError):
            normalize_values(self.values(overall_end="09:45", standard_minutes=60))
        self.assertFalse(SystemSetting.objects.exists())
        self.assertFalse(BathSlot.objects.exists())

    def test_t19_1_06_invalid_time_break_and_duration_are_rejected_without_writes(self):
        from core.services.bath_slots import BathSlotOperationError, normalize_values
        invalid = (
            self.values(overall_start="12:00", overall_end="09:00"),
            self.values(break_enabled=True, break_start="08:00", break_end="10:00"),
            self.values(break_enabled=True, break_start="11:30", break_end="11:00"),
            self.values(standard_minutes=0),
        )
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(BathSlotOperationError):
                normalize_values(candidate)
        self.assertFalse(SystemSetting.objects.exists())
        self.assertFalse(BathSlot.objects.exists())
        self.assertFalse(OperationHistory.objects.exists())

    def test_t19_1_07_preview_does_not_change_no32_no35_or_no29(self):
        before = (SystemSetting.objects.count(), BathSlot.objects.count(), OperationHistory.objects.count())
        normalized, slots, token = self.preview()
        self.assertTrue(normalized)
        self.assertEqual(len(slots), 3)
        self.assertTrue(token)
        self.assertEqual((SystemSetting.objects.count(), BathSlot.objects.count(), OperationHistory.objects.count()), before)

    def test_t19_1_08_new_version_keeps_old_rows_and_disables_old_version(self):
        first = self.save()
        first_id = first["setting_version_id"]
        original = list(BathSlot.objects.filter(setting_version_id=first_id).values_list("pk", "start_time", "end_time"))
        second_values = self.values(overall_end="13:00")
        second = self.save(second_values)
        self.assertNotEqual(first_id, second["setting_version_id"])
        old_rows = list(BathSlot.objects.filter(setting_version_id=first_id).order_by("slot_number"))
        self.assertEqual([(row.pk, row.start_time, row.end_time) for row in old_rows], original)
        self.assertTrue(all(not row.is_active for row in old_rows))
        self.assertEqual(BathSlot.objects.filter(setting_version_id=second["setting_version_id"], is_active=True).count(), 4)
        self.assertEqual(SystemSetting.objects.filter(setting_code__startswith="BATH_SLOT_", is_active=True).count(), 6)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.35").count(), 10)

    def test_t19_3_23_no32_audit_values_match_the_single_generated_no35_version(self):
        from core.services.bath_slots import SETTING_FIELDS, normalize_values
        values = self.values(overall_end="13:00", break_enabled=True,
                             break_start="11:00", break_end="12:00", standard_minutes=30)
        normalized, expected_slots = normalize_values(values)
        saved = self.save(values)
        version_id = str(saved["setting_version_id"])
        actual_slots = list(BathSlot.objects.filter(is_active=True, setting_version_id=version_id)
                            .order_by("slot_number").values_list("slot_number", "start_time", "end_time", "slot_type"))
        expected = [(row["slot_number"], row["start_time"], row["end_time"], row["slot_type"])
                    for row in expected_slots]
        self.assertEqual(actual_slots, expected)
        setting_history = list(OperationHistory.objects.filter(target_entity="No.32").values_list("change_details", flat=True))
        self.assertEqual(len(setting_history), len(SETTING_FIELDS))
        actual_settings = {item["after"]["setting_code"]: item["after"]["setting_value"]
                           for item in setting_history}
        expected_settings = {
            SETTING_FIELDS[name][0]: (str(value).lower() if name == "break_enabled" else str(value))
            for name, value in normalized.items()
        }
        self.assertEqual(actual_settings, expected_settings)
        slot_history = list(OperationHistory.objects.filter(
            target_entity="No.35", operation_type=OperationHistory.OperationType.CREATE,
        ).values_list("change_details", flat=True))
        self.assertEqual(len(slot_history), len(expected_slots))
        self.assertEqual({row["after"]["setting_version_id"] for row in slot_history}, {version_id})

    def test_t19_1_09_view_and_manage_permissions_are_distinct(self):
        self.client.force_login(self.viewer)
        response = self.client.get("/staff/settings/bath-slots/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="action"')
        self.assertEqual(self.client.post("/staff/settings/bath-slots/", {}).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get("/staff/settings/bath-slots/").status_code, 200)
        values = self.values()
        preview = self.client.post("/staff/settings/bath-slots/", {**values, "action": "preview"})
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "生成プレビュー")
        token_match = re.search(rb'name="preview_token" value="([^"]+)"', preview.content)
        self.assertIsNotNone(token_match)
        saved = self.client.post("/staff/settings/bath-slots/", {
            **values, "action": "save", "preview_token": token_match.group(1).decode("ascii"),
        })
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(saved["Location"], "/staff/settings/bath-slots/?saved=1")
        self.assertContains(self.client.get(saved["Location"]), "入浴枠設定を保存しました。")
        self.assertEqual(BathSlot.objects.filter(is_active=True).count(), 3)

    def test_t19_1_10_direct_invalid_write_is_denied_server_side(self):
        self.client.force_login(self.viewer)
        response = self.client.post("/staff/settings/bath-slots/", {"action": "save", "standard_minutes": "0"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SystemSetting.objects.exists())
        self.assertFalse(BathSlot.objects.exists())
        self.assertFalse(OperationHistory.objects.exists())

    def test_t19_1_11_audit_failure_rolls_back_settings_slots_and_histories(self):
        from core.models import OperationHistory as HistoryModel
        original_create = HistoryModel.objects.create
        call_count = {"value": 0}

        def fail_after_new_slot_write(**kwargs):
            call_count["value"] += 1
            if call_count["value"] == 7:
                raise RuntimeError("injected audit failure")
            return original_create(**kwargs)

        with patch("core.services.bath_slots.OperationHistory.objects.create", side_effect=fail_after_new_slot_write):
            with self.assertRaises(RuntimeError):
                self.save()
        self.assertEqual(call_count["value"], 7)
        self.assertFalse(SystemSetting.objects.filter(setting_code__startswith="BATH_SLOT_").exists())
        self.assertFalse(BathSlot.objects.exists())
        self.assertFalse(OperationHistory.objects.exists())

    def test_t19_1_12_stale_preview_is_rejected_after_another_settings_commit(self):
        from core.services.bath_slots import BathSlotOperationError
        old_values = self.values()
        _normalized, _slots, stale_token = self.preview(old_values)
        self.save(self.values(overall_end="13:00"))
        active_before = list(BathSlot.objects.filter(is_active=True).values_list("pk", flat=True))
        histories_before = OperationHistory.objects.count()
        with self.assertRaisesRegex(BathSlotOperationError, "プレビュー後に設定が変更"):
            self.save(old_values, stale_token)
        self.assertEqual(list(BathSlot.objects.filter(is_active=True).values_list("pk", flat=True)), active_before)
        self.assertEqual(OperationHistory.objects.count(), histories_before)


class BathSlotConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        from core.services.bath_slots import create_preview_token
        role = PermissionRole.objects.create(
            role_name="入浴枠競合テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-BATHRACE0001", password="Bath-Race-Password-1", permission_role=role,
            full_name="入浴枠競合職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED, credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=role, business_function="BATH_SLOT_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.values_a = {"overall_start": "09:00", "overall_end": "12:00", "break_enabled": False,
                         "break_start": "", "break_end": "", "standard_minutes": 60}
        self.values_b = {**self.values_a, "overall_end": "13:00"}
        _normalized, _slots, self.token_a = create_preview_token(actor_id=self.staff.pk, values=self.values_a)
        _normalized, _slots, self.token_b = create_preview_token(actor_id=self.staff.pk, values=self.values_b)

    def test_t19_1_12_two_concurrent_confirms_serialize_and_reject_stale_preview(self):
        from core.services.bath_slots import BathSlotOperationError, confirm_settings
        barrier = threading.Barrier(2)
        results = []

        def worker(values, token):
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                result = confirm_settings(request, values, token)
                results.append(("saved", result["setting_version_id"]))
            except BathSlotOperationError as exc:
                results.append(("rejected", str(exc)))
            except Exception as exc:  # Captured for assertion in the parent thread.
                results.append(("error", repr(exc)))
            finally:
                close_old_connections()

        first = threading.Thread(target=worker, args=(self.values_a, self.token_a))
        second = threading.Thread(target=worker, args=(self.values_b, self.token_b))
        first.start()
        second.start()
        first.join(timeout=20)
        second.join(timeout=20)
        self.assertFalse(first.is_alive() or second.is_alive(), "settings confirmation threads did not finish")
        self.assertEqual(sorted(item[0] for item in results), ["rejected", "saved"], results)
        self.assertEqual(SystemSetting.objects.filter(setting_code__startswith="BATH_SLOT_", is_active=True).count(), 6)
        active = list(BathSlot.objects.filter(is_active=True))
        self.assertEqual(len({row.setting_version_id for row in active}), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.35", operation_type="登録").count(), len(active))
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.35", operation_type="状態変更").count(), 0)


class FacilityUserManagementFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="利用者管理テスト",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-ABCDEF234567",
            password="Facility-Management-Test-Password-1",
            permission_role=cls.role,
            full_name="利用者管理テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for code in ("CLIENT_MANAGE", "BASIC_WEEKLY_PLAN", "FAMILY_ACCOUNT"):
            FunctionPermission.objects.create(
                permission_role=cls.role,
                business_function=code,
                view_permission=FunctionPermission.PermissionValue.ALLOW,
                create_permission=FunctionPermission.PermissionValue.ALLOW,
                edit_permission=FunctionPermission.PermissionValue.ALLOW,
                delete_permission=FunctionPermission.PermissionValue.DENY,
                confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                manage_permission=FunctionPermission.PermissionValue.ALLOW,
            )

    def setUp(self):
        from types import SimpleNamespace
        self.request = SimpleNamespace(user=self.staff)
        self.client.force_login(self.staff)
        self.client.force_login(self.staff)

    def _create_user(self, name="模擬利用者", kana="モギリヨウシャ", **extra):
        from core.services.facility_user_management import create_facility_user
        values = {
            "full_name": name,
            "name_kana": kana,
            "care_level": FacilityUser.CareLevel.CARE_1,
            "date_of_birth": None,
            "gender": "",
            "resident_address": "",
            "body_condition": "",
            "cognitive_condition": "",
            "health_notes": "",
            "care_notes": "",
            "remarks": "",
        }
        values.update(extra)
        return create_facility_user(self.request, values)

    def _weekly_post(self, effective_date, value=WeeklyPlanVersion.DayValue.YES):
        from core.services.facility_operations import WEEKLY_FIELDS
        return {"stage": "input", "effective_date": effective_date.isoformat(), **{key: value for key in WEEKLY_FIELDS}}

    def _confirm_weekly(self, user, review_response, **confirmations):
        data = {
            "stage": "confirm",
            "review_token": review_response.context["review_token"],
            "confirm_save": "on",
            **confirmations,
        }
        return self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", data)

    def test_create_page_saves_no4_with_null_start_date_and_audit(self):
        self.client.force_login(self.staff)
        response = self.client.post("/staff/facility-users/new/", {
            "full_name": "架空テスト利用者",
            "name_kana": "カクウテストリヨウシャ",
            "care_level": FacilityUser.CareLevel.CARE_2,
            "confirm_registration": "on",
        })
        user = FacilityUser.objects.get(full_name="架空テスト利用者")
        self.assertRedirects(response, f"/staff/facility-users/{user.pk}/")
        self.assertIsNone(user.start_date)
        from core.services.facility_user_management import derive_facility_user_status
        self.assertEqual(derive_facility_user_status(user), "利用開始前")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.4", target_record_id=str(user.pk)).count(), 1)
        self.assertFalse(SystemUser.objects.filter(facility_user=user).exists())

    def test_create_form_requires_name_kana_and_care_level(self):
        self.client.force_login(self.staff)
        response = self.client.post("/staff/facility-users/new/", {"confirm_registration": "on"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FacilityUser.objects.count(), 0)

    def test_create_audit_failure_rolls_back_no4(self):
        from core.services.facility_user_management import create_facility_user
        values = {
            "full_name": "監査失敗利用者", "name_kana": "カンサシッパイ", "care_level": FacilityUser.CareLevel.CARE_1,
        }
        with patch("core.services.facility_user_management.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                create_facility_user(self.request, values)
        self.assertFalse(FacilityUser.objects.filter(full_name="監査失敗利用者").exists())

    def test_list_defaults_to_current_users_and_distinguishes_unset_weekdays(self):
        in_use = self._create_user("利用中の人", "リヨウチュウ")
        in_use.start_date = django_timezone.localdate()
        in_use.save(update_fields=("start_date",))
        future = self._create_user("開始前の人", "カイシマエ")
        future.start_date = django_timezone.localdate() + timedelta(days=2)
        future.save(update_fields=("start_date",))
        self.client.force_login(self.staff)
        response = self.client.get("/staff/facility-users/")
        self.assertContains(response, "利用中の人")
        self.assertNotContains(response, "開始前の人")
        self.assertContains(response, "未設定")
        before = self.client.get("/staff/facility-users/", {"before_start": "on"})
        self.assertContains(before, "開始前の人")

    def test_list_search_and_state_filters_use_derived_status(self):
        self._create_user("利用中対象", "リヨウチュウタイショウ")
        ended = self._create_user("終了対象", "シュウリョウタイショウ")
        ended.start_date = django_timezone.localdate() - timedelta(days=10)
        ended.end_date = django_timezone.localdate() - timedelta(days=2)
        ended.save(update_fields=("start_date", "end_date"))
        self.client.force_login(self.staff)
        response = self.client.get("/staff/facility-users/", {"name_kana": "シュウ", "statuses": ["利用終了"]})
        self.assertContains(response, "終了対象")
        self.assertNotContains(response, "利用中対象")

    def test_detail_shows_four_sections_and_unregistered_family_account(self):
        user = self._create_user()
        self.client.force_login(self.staff)
        response = self.client.get(f"/staff/facility-users/{user.pk}/")
        self.assertContains(response, "① 基本情報・利用状態")
        self.assertContains(response, "② ケア情報")
        self.assertContains(response, "③-A 利用期間")
        self.assertContains(response, "③-B 基本利用曜日")
        self.assertContains(response, "④ 家族窓口情報")
        self.assertContains(response, "アカウント未登録")

    def test_weekly_input_validates_all_fourteen_and_builds_review_warnings(self):
        from core.forms import WeeklyPlanInitialForm
        fields = dict(WeeklyPlanInitialForm.DAY_FIELDS)
        form = WeeklyPlanInitialForm()
        self.assertEqual(form.fields["attendance_sun"].choices[0][0], "")
        missing = WeeklyPlanInitialForm({"effective_date": django_timezone.localdate().isoformat()})
        self.assertFalse(missing.is_valid())
        all_off = {"effective_date": django_timezone.localdate().isoformat(), **{field: "－" for field in fields}}
        all_off_form = WeeklyPlanInitialForm(all_off)
        self.assertTrue(all_off_form.is_valid())
        self.assertEqual(len(all_off_form.empty_days), 7)
        mismatch = {"effective_date": django_timezone.localdate().isoformat(), **{field: "－" for field in fields}, "attendance_mon": "－", "bathing_mon": "○"}
        mismatch_form = WeeklyPlanInitialForm(mismatch)
        self.assertTrue(mismatch_form.is_valid())
        self.assertEqual(mismatch_form.mismatch_days, ["月曜日"])
        self.assertIn("この設定は保存できますが", mismatch_form.warnings[0])

    def test_weekly_post_creates_no37_audit_and_does_not_copy_start_date(self):
        user = self._create_user()
        self.client.force_login(self.staff)
        effective_date = django_timezone.localdate() + timedelta(days=5)
        response = self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", self._weekly_post(effective_date))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["weekly_stage"], "review")
        self.assertContains(response, "保存前確認")
        self.assertContains(response, "No.9予定の変更対象はありません")
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37").count(), 0)
        response = self._confirm_weekly(user, response)
        self.assertRedirects(response, f"/staff/facility-users/{user.pk}/")
        version = WeeklyPlanVersion.objects.get(facility_user=user)
        self.assertEqual(version.effective_date, effective_date)
        user.refresh_from_db()
        self.assertIsNone(user.start_date)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37", target_record_id=str(version.pk)).count(), 1)
        detail = self.client.get(f"/staff/facility-users/{user.pk}/")
        self.assertEqual(detail.context["start_form"].initial, {})

    def test_weekly_review_requires_explicit_confirmation_for_all_empty_weekdays(self):
        from core.forms import WeeklyPlanInitialForm
        from core.services.facility_operations import WEEKLY_FIELDS
        user = self._create_user()
        self.client.force_login(self.staff)
        values = {"stage": "input", "effective_date": django_timezone.localdate().isoformat(), **{field: "－" for field in WEEKLY_FIELDS}}
        review = self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", values)
        self.assertEqual(review.status_code, 200)
        self.assertEqual(len(review.context["review_empty_days"]), 7)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 0)
        blocked = self._confirm_weekly(user, review)
        self.assertEqual(blocked.status_code, 200)
        self.assertTrue(blocked.context["review_form"].errors)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 0)
        saved = self._confirm_weekly(user, review, confirm_all_empty="on")
        self.assertEqual(saved.status_code, 302)
        version = WeeklyPlanVersion.objects.get(facility_user=user)
        self.assertTrue(all(getattr(version, field) == WeeklyPlanVersion.DayValue.NO for field in WEEKLY_FIELDS))

    def test_weekly_review_warns_for_mismatch_then_saves_original_values(self):
        from core.services.facility_operations import WEEKLY_FIELDS
        user = self._create_user()
        self.client.force_login(self.staff)
        values = {"stage": "input", "effective_date": django_timezone.localdate().isoformat(), **{field: "－" for field in WEEKLY_FIELDS}}
        values["bathing_mon"] = "○"
        review = self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", values)
        self.assertEqual(review.status_code, 200)
        self.assertContains(review, "この設定は保存できますが")
        self.assertContains(review, "該当曜日：月曜日")
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 0)
        blocked = self._confirm_weekly(user, review)
        self.assertEqual(blocked.status_code, 200)
        self.assertTrue(blocked.context["review_form"].errors)
        saved = self._confirm_weekly(user, review, confirm_all_empty="on", confirm_mismatch="on")
        self.assertEqual(saved.status_code, 302)
        version = WeeklyPlanVersion.objects.get(facility_user=user)
        self.assertEqual(version.attendance_mon, WeeklyPlanVersion.DayValue.NO)
        self.assertEqual(version.bathing_mon, WeeklyPlanVersion.DayValue.YES)

    def test_weekly_review_token_tampering_and_duplicate_confirmation_do_not_duplicate(self):
        user = self._create_user()
        self.client.force_login(self.staff)
        review = self.client.post(
            f"/staff/facility-users/{user.pk}/weekly-plan/",
            self._weekly_post(django_timezone.localdate()),
        )
        token = review.context["review_token"]
        tampered = self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", {
            "stage": "confirm", "review_token": token[:-1] + ("x" if token[-1] != "x" else "y"), "confirm_save": "on",
        })
        self.assertEqual(tampered.status_code, 200)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 0)
        self.assertEqual(self._confirm_weekly(user, review).status_code, 302)
        duplicate = self._confirm_weekly(user, review)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37").count(), 1)

    def test_weekly_review_can_return_to_input_without_saving(self):
        user = self._create_user()
        self.client.force_login(self.staff)
        review = self.client.post(
            f"/staff/facility-users/{user.pk}/weekly-plan/",
            self._weekly_post(django_timezone.localdate() + timedelta(days=4)),
        )
        edit = self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", {
            "stage": "edit", "review_token": review.context["review_token"],
        })
        self.assertEqual(edit.status_code, 200)
        self.assertEqual(edit.context["weekly_stage"], "input")
        self.assertTrue(edit.context["weekly_form"].is_bound)
        self.assertEqual(edit.context["weekly_form"].cleaned_data["attendance_mon"], WeeklyPlanVersion.DayValue.YES)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=user).count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37").count(), 0)

    def test_weekly_audit_failure_rolls_back_no37(self):
        from core.services.facility_operations import WEEKLY_FIELDS, register_weekly_plan
        user = self._create_user()
        values = {"effective_date": django_timezone.localdate(), **{key: "○" for key in WEEKLY_FIELDS}}
        with patch("core.services.facility_operations.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                register_weekly_plan(self.request, user, values, initial_only=True)
        self.assertFalse(WeeklyPlanVersion.objects.filter(facility_user=user).exists())

    def test_start_date_requires_matching_registered_no37_and_is_audited(self):
        from core.services.facility_user_management import FacilityUserOperationError, register_facility_user_start_date
        user = self._create_user()
        start = django_timezone.localdate() + timedelta(days=3)
        with self.assertRaises(FacilityUserOperationError):
            register_facility_user_start_date(self.request, user.pk, start)
        self.assertIsNone(FacilityUser.objects.get(pk=user.pk).start_date)
        self.client.force_login(self.staff)
        response = self.client.post(f"/staff/facility-users/{user.pk}/weekly-plan/", self._weekly_post(start))
        self.assertEqual(response.status_code, 200)
        response = self._confirm_weekly(user, response)
        self.assertEqual(response.status_code, 302)
        response = self.client.post(f"/staff/facility-users/{user.pk}/start-date/", {
            "start_date": start.isoformat(), "confirm_start": "on",
        })
        self.assertRedirects(response, f"/staff/facility-users/{user.pk}/")
        user.refresh_from_db()
        self.assertEqual(user.start_date, start)
        history = OperationHistory.objects.filter(target_entity="No.4", target_record_id=str(user.pk)).latest("pk")
        self.assertEqual(history.operation_type, OperationHistory.OperationType.STATUS_CHANGE)
        self.assertEqual(history.change_details["after"]["start_date"], start.isoformat())

    def test_start_date_uses_edit_permission_without_requiring_manage(self):
        from core.services.facility_operations import WEEKLY_FIELDS, register_weekly_plan
        from core.services.facility_user_management import register_facility_user_start_date
        FunctionPermission.objects.filter(permission_role=self.role, business_function="CLIENT_MANAGE").update(
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        direct_user = self._create_user("直接登録", "チョクセツ")
        start = django_timezone.localdate() + timedelta(days=2)
        register_weekly_plan(self.request, direct_user, {"effective_date": start, **{field: "○" for field in WEEKLY_FIELDS}}, initial_only=True)
        saved = register_facility_user_start_date(self.request, direct_user.pk, start)
        self.assertEqual(saved.start_date, start)

        view_user = self._create_user("画面登録", "ガメン")
        register_weekly_plan(self.request, view_user, {"effective_date": start, **{field: "○" for field in WEEKLY_FIELDS}}, initial_only=True)
        self.client.force_login(self.staff)
        detail = self.client.get(f"/staff/facility-users/{view_user.pk}/")
        self.assertIsNotNone(detail.context["start_form"])
        response = self.client.post(f"/staff/facility-users/{view_user.pk}/start-date/", {
            "start_date": start.isoformat(), "confirm_start": "on",
        })
        self.assertRedirects(response, f"/staff/facility-users/{view_user.pk}/")
        view_user.refresh_from_db()
        self.assertEqual(view_user.start_date, start)

    def test_start_date_denies_manage_only_and_preserves_no4_and_no29(self):
        from core.services.facility_operations import WEEKLY_FIELDS, register_weekly_plan
        from core.services.facility_user_management import FacilityUserOperationError, register_facility_user_start_date
        FunctionPermission.objects.filter(permission_role=self.role, business_function="CLIENT_MANAGE").update(
            edit_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )
        user = self._create_user("管理のみ", "カンリノミ")
        start = django_timezone.localdate() + timedelta(days=1)
        register_weekly_plan(self.request, user, {"effective_date": start, **{field: "○" for field in WEEKLY_FIELDS}}, initial_only=True)
        history_count = OperationHistory.objects.filter(target_entity="No.4", target_record_id=str(user.pk)).count()
        with self.assertRaises(FacilityUserOperationError):
            register_facility_user_start_date(self.request, user.pk, start)
        self.client.force_login(self.staff)
        response = self.client.post(f"/staff/facility-users/{user.pk}/start-date/", {
            "start_date": start.isoformat(), "confirm_start": "on",
        })
        self.assertEqual(response.status_code, 403)
        user.refresh_from_db()
        self.assertIsNone(user.start_date)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.4", target_record_id=str(user.pk)).count(), history_count)

    def test_start_date_audit_failure_rolls_back_date(self):
        from core.services.facility_user_management import register_facility_user_start_date
        user = self._create_user()
        start = django_timezone.localdate()
        from core.services.facility_operations import WEEKLY_FIELDS, register_weekly_plan
        register_weekly_plan(self.request, user, {"effective_date": start, **{key: "○" for key in WEEKLY_FIELDS}}, initial_only=True)
        with patch("core.services.facility_user_management.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                register_facility_user_start_date(self.request, user.pk, start)
        user.refresh_from_db()
        self.assertIsNone(user.start_date)

    def test_permission_denial_blocks_direct_urls_and_service_writes(self):
        from core.services.facility_user_management import FacilityUserOperationError, create_facility_user
        FunctionPermission.objects.filter(permission_role=self.role, business_function="CLIENT_MANAGE").update(
            view_permission=FunctionPermission.PermissionValue.DENY,
            create_permission=FunctionPermission.PermissionValue.DENY,
        )
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get("/staff/facility-users/").status_code, 403)
        self.assertEqual(self.client.get("/staff/facility-users/new/").status_code, 403)
        with self.assertRaises(FacilityUserOperationError):
            create_facility_user(self.request, {"full_name": "拒否", "name_kana": "キョヒ", "care_level": FacilityUser.CareLevel.CARE_1})
        self.assertEqual(FacilityUser.objects.count(), 0)


class VisitScheduleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = django_timezone.localdate()
        cls.role = PermissionRole.objects.create(
            role_name="来所予定テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-VISIT0000001", password="Visit-Schedule-Test-Password-1",
            permission_role=cls.role, full_name="来所予定職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for code in ("VISIT_CHANGE", "BASIC_WEEKLY_PLAN"):
            FunctionPermission.objects.create(
                permission_role=cls.role, business_function=code,
                view_permission=FunctionPermission.PermissionValue.ALLOW,
                create_permission=FunctionPermission.PermissionValue.ALLOW,
                edit_permission=FunctionPermission.PermissionValue.ALLOW,
                delete_permission=FunctionPermission.PermissionValue.ALLOW,
                confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                manage_permission=FunctionPermission.PermissionValue.ALLOW,
            )
        cls.facility_user = FacilityUser.objects.create(
            full_name="来所対象利用者", name_kana="ライショタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=cls.today - timedelta(days=30),
        )
        FacilityOperationVersion.objects.create(
            effective_date=cls.today - timedelta(days=30),
            sunday=FacilityOperationVersion.DayValue.OPEN,
            monday=FacilityOperationVersion.DayValue.OPEN,
            tuesday=FacilityOperationVersion.DayValue.OPEN,
            wednesday=FacilityOperationVersion.DayValue.OPEN,
            thursday=FacilityOperationVersion.DayValue.OPEN,
            friday=FacilityOperationVersion.DayValue.OPEN,
            saturday=FacilityOperationVersion.DayValue.OPEN,
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
        )

    def setUp(self):
        self.request = SimpleNamespace(user=self.staff)

    def _weekly(self, effective_date, *, attendance=WeeklyPlanVersion.DayValue.YES,
                bathing=WeeklyPlanVersion.DayValue.YES, weekday=None):
        from core.services.facility_operations import WEEKLY_FIELDS
        values = {field: attendance for field in WEEKLY_FIELDS if field.startswith("attendance_")}
        values.update({field: bathing for field in WEEKLY_FIELDS if field.startswith("bathing_")})
        if weekday is not None:
            short = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[weekday.weekday()]
            values[f"attendance_{short}"] = attendance
            values[f"bathing_{short}"] = bathing
        return {"effective_date": effective_date, **values}

    def _change(self, target_date, category, *, bathing=None):
        return VisitPlanChange.objects.create(
            facility_user=self.facility_user, target_date=target_date,
            change_category=category, bathing_preference=bathing,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="利用予定の申請", is_active=True,
        )

    def test_no9_has_only_the_twelve_approved_attributes_and_partial_unique_active_rule(self):
        fields = {field.name for field in VisitPlanChange._meta.local_fields}
        self.assertEqual(fields, {
            "id", "facility_user", "target_date", "change_category", "bathing_preference",
            "applicant_type", "applicant_name", "reason", "supplement", "is_active",
            "created_at", "updated_at",
        })
        self._change(self.today, VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._change(self.today, VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
        self.assertFalse(any(field.name in {"daily_state", "processed", "confirmed"} for field in VisitPlanChange._meta.local_fields))

    def test_no37_weekday_change_deactivates_only_the_approved_scheduled_absence(self):
        from core.services.facility_operations import register_weekly_plan
        target = self.today + timedelta(days=2)
        old = self._weekly(self.today - timedelta(days=1), weekday=target)
        register_weekly_plan(self.request, self.facility_user, old)
        absence = self._change(target, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)
        other = self._change(target, VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
                             bathing=VisitPlanChange.BathingPreference.NO)
        new = self._weekly(target, weekday=target, attendance=WeeklyPlanVersion.DayValue.NO)
        register_weekly_plan(self.request, self.facility_user, new)
        absence.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(absence.is_active)
        self.assertTrue(other.is_active)
        history = OperationHistory.objects.get(target_entity="No.9", target_record_id=str(absence.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.STATUS_CHANGE)
        self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM)
        self.assertIsNone(history.actor_id)

    def test_no37_additional_use_matching_bath_is_deactivated_but_mismatch_is_retained_for_review(self):
        from core.services.facility_operations import register_weekly_plan
        target = self.today + timedelta(days=3)
        register_weekly_plan(self.request, self.facility_user, self._weekly(
            self.today - timedelta(days=1), attendance=WeeklyPlanVersion.DayValue.NO,
            bathing=WeeklyPlanVersion.DayValue.NO,
        ))
        matched = self._change(target, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                               bathing=VisitPlanChange.BathingPreference.YES)
        mismatch_target = target + timedelta(days=1)
        mismatch = self._change(mismatch_target, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                                bathing=VisitPlanChange.BathingPreference.NO)
        new_values = self._weekly(target, attendance=WeeklyPlanVersion.DayValue.YES,
                                  bathing=WeeklyPlanVersion.DayValue.YES)
        register_weekly_plan(self.request, self.facility_user, new_values)
        matched.refresh_from_db()
        mismatch.refresh_from_db()
        self.assertFalse(matched.is_active)
        self.assertTrue(mismatch.is_active)
        from core.services.visit_schedule import derive_daily_visit
        derived = derive_daily_visit(self.facility_user, mismatch_target)
        self.assertTrue(derived.review_required)
        self.assertIn("入浴希望", derived.review_reason)
        self.assertEqual(VisitPlanChange.objects.filter(
            target_date=target, change_category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            is_active=False,
        ).count(), 1)

    def test_no37_keeps_additional_when_weekday_stays_no_and_preserves_same_day_absence(self):
        from core.services.facility_operations import register_weekly_plan
        from core.services.visit_schedule import recheck_target_day

        tomorrow = self.today + timedelta(days=1)
        today_key = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[self.today.weekday()]
        prior_values = self._weekly(self.today - timedelta(days=1),
                                    attendance=WeeklyPlanVersion.DayValue.NO,
                                    bathing=WeeklyPlanVersion.DayValue.NO)
        prior_values[f"attendance_{today_key}"] = WeeklyPlanVersion.DayValue.YES
        register_weekly_plan(self.request, self.facility_user, prior_values)

        scheduled_absence = self._change(self.today, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)
        same_day_absence = self._change(self.today, VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
        additional_use = self._change(tomorrow, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                                      bathing=VisitPlanChange.BathingPreference.NO)
        register_weekly_plan(self.request, self.facility_user, self._weekly(
            self.today, attendance=WeeklyPlanVersion.DayValue.NO,
            bathing=WeeklyPlanVersion.DayValue.NO,
        ))

        scheduled_absence.refresh_from_db()
        same_day_absence.refresh_from_db()
        additional_use.refresh_from_db()
        self.assertFalse(scheduled_absence.is_active)  # ○→－ scheduled absence rule
        self.assertTrue(same_day_absence.is_active)  # weekday change must not cancel same-day absence
        self.assertTrue(additional_use.is_active)  # basic attendance remains － on the target weekday
        self.assertEqual(recheck_target_day(), 0)

    def test_today_recheck_is_idempotent_and_refuses_historical_target(self):
        from core.services.visit_schedule import VisitScheduleOperationError, recheck_target_day
        old_values = self._weekly(self.today - timedelta(days=1), attendance=WeeklyPlanVersion.DayValue.NO)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **{
            key: value for key, value in old_values.items() if key != "effective_date"
        }, effective_date=old_values["effective_date"])
        current_values = self._weekly(self.today, attendance=WeeklyPlanVersion.DayValue.YES)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **{
            key: value for key, value in current_values.items() if key != "effective_date"
        }, effective_date=current_values["effective_date"])
        change = self._change(self.today, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                              bathing=VisitPlanChange.BathingPreference.YES)
        self.assertEqual(recheck_target_day(), 1)
        self.assertEqual(recheck_target_day(), 0)
        change.refresh_from_db()
        self.assertFalse(change.is_active)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(change.pk),
        ).count(), 1)
        with self.assertRaises(VisitScheduleOperationError):
            recheck_target_day(self.today - timedelta(days=1))

    def test_today_recheck_retains_bathing_mismatch_and_adds_no_history(self):
        from core.services.visit_schedule import derive_daily_visit, recheck_target_day

        prior = self._weekly(self.today - timedelta(days=1),
                             attendance=WeeklyPlanVersion.DayValue.NO,
                             bathing=WeeklyPlanVersion.DayValue.NO)
        current = self._weekly(self.today, attendance=WeeklyPlanVersion.DayValue.YES,
                               bathing=WeeklyPlanVersion.DayValue.YES)
        for values in (prior, current):
            fields = {key: value for key, value in values.items() if key != "effective_date"}
            WeeklyPlanVersion.objects.create(
                facility_user=self.facility_user, effective_date=values["effective_date"], **fields,
            )
        change = self._change(self.today, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                              bathing=VisitPlanChange.BathingPreference.NO)

        self.assertEqual(recheck_target_day(), 0)
        change.refresh_from_db()
        daily = derive_daily_visit(self.facility_user, self.today)
        self.assertTrue(change.is_active)
        self.assertTrue(daily.review_required)
        self.assertIn("入浴希望", daily.review_reason)
        self.assertFalse(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(change.pk),
        ).exists())

    def test_today_recheck_does_not_change_historical_no9_or_its_history(self):
        from core.services.visit_schedule import _write_history, recheck_target_day

        yesterday = self.today - timedelta(days=1)
        prior = self._weekly(yesterday, attendance=WeeklyPlanVersion.DayValue.YES,
                             bathing=WeeklyPlanVersion.DayValue.YES)
        current = self._weekly(self.today, attendance=WeeklyPlanVersion.DayValue.NO,
                               bathing=WeeklyPlanVersion.DayValue.NO)
        for values in (prior, current):
            fields = {key: value for key, value in values.items() if key != "effective_date"}
            WeeklyPlanVersion.objects.create(
                facility_user=self.facility_user, effective_date=values["effective_date"], **fields,
            )
        historical = self._change(yesterday, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)
        _write_history(change=historical, operation=OperationHistory.OperationType.CREATE,
                       before=None, after={"is_active": True})
        history_before = list(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(historical.pk),
        ).values_list("pk", "operation_type", "change_details"))
        current_day = self._change(self.today, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)

        self.assertEqual(recheck_target_day(), 1)
        historical.refresh_from_db()
        current_day.refresh_from_db()
        self.assertTrue(historical.is_active)
        self.assertFalse(current_day.is_active)
        self.assertEqual(list(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(historical.pk),
        ).values_list("pk", "operation_type", "change_details")), history_before)

    def test_no37_no9_and_no29_roll_back_together_when_auto_history_fails(self):
        from core.services.facility_operations import register_weekly_plan
        target = self.today + timedelta(days=1)
        old = self._weekly(self.today - timedelta(days=2), weekday=target)
        register_weekly_plan(self.request, self.facility_user, old)
        absence = self._change(target, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)
        new = self._weekly(target, weekday=target, attendance=WeeklyPlanVersion.DayValue.NO)
        before_versions = WeeklyPlanVersion.objects.filter(facility_user=self.facility_user).count()
        before_no37_history = OperationHistory.objects.filter(target_entity="No.37").count()
        with patch("core.services.visit_schedule._write_history", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                register_weekly_plan(self.request, self.facility_user, new)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=self.facility_user).count(), before_versions)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37").count(), before_no37_history)
        absence.refresh_from_db()
        self.assertTrue(absence.is_active)
        self.assertFalse(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(absence.pk),
        ).exists())

    def test_no9_registration_cancel_and_audit_share_facility_user_lock_and_atomic_writes(self):
        from core.services.visit_schedule import cancel_visit_change, create_visit_change
        target = self.today
        weekly_values = self._weekly(target, attendance=WeeklyPlanVersion.DayValue.NO)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **{
            key: value for key, value in weekly_values.items() if key != "effective_date"
        }, effective_date=target)
        extra = create_visit_change(
            self.request, facility_user_id=self.facility_user.pk, target_date=target,
            category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY, applicant_name="申請者",
            reason="追加利用", bathing_preference=VisitPlanChange.BathingPreference.NO,
        )
        absence = create_visit_change(
            self.request, facility_user_id=self.facility_user.pk, target_date=target,
            category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY, applicant_name="申請者",
            reason="当日欠席",
        )
        from core.services.visit_schedule import derive_daily_visit
        self.assertEqual(derive_daily_visit(self.facility_user, target).status, "当日欠席")
        extra.refresh_from_db()
        self.assertTrue(extra.is_active)
        with self.assertRaises(Exception):
            create_visit_change(
                self.request, facility_user_id=self.facility_user.pk, target_date=target,
                category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                applicant_type=VisitPlanChange.ApplicantType.FAMILY, applicant_name="申請者",
                reason="重複",
            )
        cancel_visit_change(self.request, change_id=absence.pk, reason="取消訂正")
        absence.refresh_from_db()
        self.assertFalse(absence.is_active)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(absence.pk),
        ).count(), 2)

    def test_unauthorized_a3_access_does_not_start_catchup(self):
        self.client.force_login(self.staff)
        FunctionPermission.objects.filter(permission_role=self.role, business_function="VISIT_CHANGE").update(
            view_permission=FunctionPermission.PermissionValue.DENY,
        )
        with patch("core.views.recheck_target_day") as recheck:
            response = self.client.get("/staff/visit-schedule/", {"date": self.today.isoformat()})
        self.assertEqual(response.status_code, 403)
        recheck.assert_not_called()

    def test_visit_schedule_separates_attendance_absence_and_no_visit_candidates(self):
        target = self.today + timedelta(days=2)
        basic = self.facility_user
        additional = FacilityUser.objects.create(
            full_name="追加利用者", name_kana="ツイカリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        absent = FacilityUser.objects.create(
            full_name="予定欠席者", name_kana="ヨテイケッセキシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        no_visit = FacilityUser.objects.create(
            full_name="来所予定なし利用者", name_kana="ライショヨテイナシ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        review_only = FacilityUser.objects.create(
            full_name="対象外の要確認利用者", name_kana="タイショウガイヨウカクニン",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=30), end_date=self.today,
        )
        for user, attendance, bathing in (
            (basic, WeeklyPlanVersion.DayValue.YES, WeeklyPlanVersion.DayValue.YES),
            (additional, WeeklyPlanVersion.DayValue.NO, WeeklyPlanVersion.DayValue.NO),
            (absent, WeeklyPlanVersion.DayValue.YES, WeeklyPlanVersion.DayValue.YES),
            (no_visit, WeeklyPlanVersion.DayValue.NO, WeeklyPlanVersion.DayValue.NO),
        ):
            WeeklyPlanVersion.objects.create(facility_user=user, **self._weekly(
                target, attendance=attendance, bathing=bathing,
            ))
        VisitPlanChange.objects.create(
            facility_user=additional, target_date=target,
            change_category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            bathing_preference=VisitPlanChange.BathingPreference.YES,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="追加利用", is_active=True,
        )
        VisitPlanChange.objects.create(
            facility_user=absent, target_date=target,
            change_category=VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
            bathing_preference=None, applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="予定欠席", is_active=True,
        )
        VisitPlanChange.objects.create(
            facility_user=review_only, target_date=target,
            change_category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
            bathing_preference=VisitPlanChange.BathingPreference.NO,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="期間外の既存変更", is_active=True,
        )

        self.client.force_login(self.staff)
        response = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})

        self.assertEqual(response.status_code, 200)
        attendance_names = {visit.facility_user.full_name for visit in response.context["attendance_visits"]}
        absence_names = {visit.facility_user.full_name for visit in response.context["absence_visits"]}
        addition_candidates = {
            visit.facility_user.full_name for visit in response.context["additional_candidates"]
        }
        review_names = {visit.facility_user.full_name for visit in response.context["review_visits"]}
        self.assertEqual(attendance_names, {"来所対象利用者", "追加利用者"})
        self.assertEqual(absence_names, {"予定欠席者"})
        self.assertNotIn("来所予定なし利用者", attendance_names)
        self.assertNotIn("追加利用者", addition_candidates)
        self.assertIn("来所予定なし利用者", addition_candidates)
        self.assertIn("対象外の要確認利用者", review_names)
        self.assertEqual(response.context["attendance_count"], 2)
        self.assertEqual(response.context["additional_count"], 1)
        self.assertEqual(response.context["bathing_count"], 2)
        self.assertEqual(response.context["scheduled_absence_count"], 1)

    def test_visit_schedule_search_filters_list_but_not_summary_counts(self):
        target = self.today + timedelta(days=1)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.YES,
        ))
        second = FacilityUser.objects.create(
            full_name="別の基本利用者", name_kana="ベツノキホンリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        WeeklyPlanVersion.objects.create(facility_user=second, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.NO,
        ))
        self.client.force_login(self.staff)

        response = self.client.get("/staff/visit-schedule/", {
            "date": target.isoformat(), "q": "来所対象", "tab": "attendance",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual([v.facility_user.full_name for v in response.context["attendance_visits"]], ["来所対象利用者"])
        self.assertEqual(response.context["attendance_count"], 2)
        self.assertEqual(response.context["bathing_count"], 1)
        self.assertContains(response, "利用者名")

    def test_visit_schedule_additional_modal_uses_existing_no9_service_and_forced_category(self):
        target = self.today + timedelta(days=1)
        candidate = FacilityUser.objects.create(
            full_name="追加モーダル対象", name_kana="ツイカモーダルタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        WeeklyPlanVersion.objects.create(facility_user=candidate, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.NO,
            bathing=WeeklyPlanVersion.DayValue.NO,
        ))
        self.client.force_login(self.staff)

        response = self.client.post("/staff/visit-schedule/", {
            "action": "create", "operation_type": "additional", "target_date": target.isoformat(),
            "facility_user_id": str(candidate.pk), "change_category": VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
            "bathing_preference": VisitPlanChange.BathingPreference.YES,
            "applicant_type": VisitPlanChange.ApplicantType.FAMILY, "applicant_name": "申請者",
            "reason": "追加利用の申請", "supplement": "",
        })

        self.assertEqual(response.status_code, 302)
        change = VisitPlanChange.objects.get(facility_user=candidate, target_date=target)
        self.assertEqual(change.change_category, VisitPlanChange.ChangeCategory.ADDITIONAL_USE)
        self.assertEqual(change.bathing_preference, VisitPlanChange.BathingPreference.YES)
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(change.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).exists())

    def test_visit_schedule_future_absence_modal_refuses_additional_use_as_absence(self):
        target = self.today + timedelta(days=1)
        additional = FacilityUser.objects.create(
            full_name="未来追加利用者", name_kana="ミライツイカリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        WeeklyPlanVersion.objects.create(facility_user=additional, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.NO,
            bathing=WeeklyPlanVersion.DayValue.NO,
        ))
        existing = VisitPlanChange.objects.create(
            facility_user=additional, target_date=target,
            change_category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            bathing_preference=VisitPlanChange.BathingPreference.NO,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="追加利用", is_active=True,
        )
        self.client.force_login(self.staff)

        response = self.client.post("/staff/visit-schedule/", {
            "action": "create", "operation_type": "absence", "target_date": target.isoformat(),
            "facility_user_id": str(additional.pk), "change_category": VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
            "applicant_type": VisitPlanChange.ApplicantType.FAMILY, "applicant_name": "申請者",
            "reason": "欠席", "supplement": "",
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "対象日の来所状態を確認できないため")
        self.assertEqual(VisitPlanChange.objects.filter(facility_user=additional, target_date=target).count(), 1)
        existing.refresh_from_db()
        self.assertTrue(existing.is_active)

    def test_visit_schedule_basic_rows_have_detail_controls_and_hide_redundant_base_text(self):
        target = self.today + timedelta(days=1)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.YES,
        ))
        self.client.force_login(self.staff)

        response = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'data-open-visit-detail="{self.facility_user.pk}"')
        self.assertContains(response, "詳細・変更")
        self.assertNotContains(response, "基本設定に基づく予定")
        self.assertContains(response, "visit-detail-template-")

    def test_visit_schedule_detail_has_state_appropriate_actions_and_fixed_user_flow(self):
        target = self.today + timedelta(days=1)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.YES,
        ))
        self.client.force_login(self.staff)

        response = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-detail-operation="absence"')
        self.assertContains(response, 'data-detail-operation="bathing"')
        self.assertContains(response, 'name="source_detail" id="visit-source-detail"')
        self.assertContains(response, 'id="visit-user-fixed"')
        self.assertContains(response, "利用者別詳細から選択された対象者です")

    def test_visit_schedule_rejects_operation_not_allowed_for_current_visit_state(self):
        target = self.today + timedelta(days=1)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.YES,
        ))
        self.client.force_login(self.staff)

        response = self.client.post("/staff/visit-schedule/", {
            "action": "create", "operation_type": "additional", "target_date": target.isoformat(),
            "facility_user_id": str(self.facility_user.pk), "change_category": VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            "bathing_preference": VisitPlanChange.BathingPreference.YES,
            "applicant_type": VisitPlanChange.ApplicantType.FAMILY, "applicant_name": "申請者",
            "reason": "対象外操作の確認", "supplement": "",
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "対象日の来所状態を確認できないため")
        self.assertFalse(VisitPlanChange.objects.filter(facility_user=self.facility_user, target_date=target).exists())

    def test_visit_schedule_absence_post_without_bathing_keeps_existing_validation_and_value(self):
        target = self.today + timedelta(days=1)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.YES,
        ))
        self.client.force_login(self.staff)

        response = self.client.post("/staff/visit-schedule/", {
            "action": "create", "operation_type": "absence", "target_date": target.isoformat(),
            "facility_user_id": str(self.facility_user.pk), "change_category": VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
            "applicant_type": VisitPlanChange.ApplicantType.FAMILY, "applicant_name": "申請者",
            "reason": "欠席登録", "supplement": "",
        })

        self.assertEqual(response.status_code, 302)
        change = VisitPlanChange.objects.get(facility_user=self.facility_user, target_date=target)
        self.assertEqual(change.change_category, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE)
        self.assertIsNone(change.bathing_preference)

    def test_visit_schedule_reason_and_supplement_textareas_keep_limits_and_autogrow_hooks(self):
        from core.forms import VisitPlanChangeForm

        target = self.today + timedelta(days=1)
        self.client.force_login(self.staff)

        response = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})
        form = VisitPlanChangeForm(target_date=target)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(form.fields["reason"].max_length, 1000)
        self.assertEqual(form.fields["supplement"].max_length, 2000)
        self.assertEqual(form.fields["reason"].widget.attrs["rows"], 3)
        self.assertEqual(form.fields["supplement"].widget.attrs["rows"], 3)
        self.assertContains(response, "visit-autogrow")
        self.assertContains(response, "textarea.addEventListener('input', () => resizeTextarea(textarea))")
        self.assertContains(response, "requestAnimationFrame(() => document.querySelectorAll('.visit-autogrow').forEach(resizeTextarea))")
        self.assertContains(response, "visit-schedule-experience.css?v=1.2")

    def test_visit_schedule_invalid_detail_submission_preserves_user_and_input(self):
        target = self.today + timedelta(days=1)
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user, **self._weekly(
            target, attendance=WeeklyPlanVersion.DayValue.YES,
            bathing=WeeklyPlanVersion.DayValue.YES,
        ))
        self.client.force_login(self.staff)
        response = self.client.post("/staff/visit-schedule/", {
            "action": "create", "operation_type": "absence", "source_detail": "1",
            "target_date": target.isoformat(), "facility_user_id": str(self.facility_user.pk),
            "applicant_type": VisitPlanChange.ApplicantType.FAMILY,
            "applicant_name": "入力保持の申請者", "reason": "", "supplement": "保持する補足",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_modal"], "absence")
        self.assertTrue(response.context["source_detail"])
        self.assertEqual(response.context["form"].data["facility_user_id"], str(self.facility_user.pk))
        self.assertEqual(response.context["form"].data["target_date"], target.isoformat())
        self.assertContains(response, "入力保持の申請者")
        self.assertContains(response, "保持する補足")
        self.assertTrue(response.context["form"].errors)
        self.assertFalse(VisitPlanChange.objects.filter(facility_user=self.facility_user, target_date=target).exists())


class VisitScheduleConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def test_concurrent_daily_rechecks_commit_one_no9_transition_and_one_no29_row(self):
        today = django_timezone.localdate()
        role = PermissionRole.objects.create(
            role_name="来所並行テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        user = FacilityUser.objects.create(
            full_name="並行対象", name_kana="ヘイコウタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=today - timedelta(days=20),
        )
        yesterday = today - timedelta(days=1)
        old_values = {"facility_user": user, "effective_date": yesterday,
                      **{field: "－" for field in (
                          "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
                          "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun",
                          "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri",
                          "bathing_sat",
                      )}}
        WeeklyPlanVersion.objects.create(**old_values)
        day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[today.weekday()]
        WeeklyPlanVersion.objects.create(
            facility_user=user, effective_date=today,
            **{**{field: "－" for field in (
                "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
                "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun", "bathing_mon",
                "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri", "bathing_sat",
            )}, f"attendance_{day}": "○", f"bathing_{day}": "○"},
        )
        change = VisitPlanChange.objects.create(
            facility_user=user, target_date=today,
            change_category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            bathing_preference=VisitPlanChange.BathingPreference.YES,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="並行再判定",
        )
        barrier = threading.Barrier(2)
        outcomes = []
        outcome_lock = threading.Lock()

        def run():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                from core.services.visit_schedule import recheck_target_day
                result = recheck_target_day()
                item = ("ok", result)
            except Exception as exc:
                item = ("error", type(exc).__name__)
            finally:
                close_old_connections()
            with outcome_lock:
                outcomes.append(item)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(outcomes.count(("ok", 1)) + outcomes.count(("ok", 0)), 2)
        change.refresh_from_db()
        self.assertFalse(change.is_active)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(change.pk),
        ).count(), 1)

    def test_concurrent_no9_cancel_and_daily_recheck_commit_one_transition_and_history(self):
        from core.services.visit_schedule import (
            VisitScheduleOperationError, cancel_visit_change, recheck_target_day,
        )

        today = django_timezone.localdate()
        yesterday = today - timedelta(days=1)
        day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[today.weekday()]
        role = PermissionRole.objects.create(
            role_name="取消再判定競合テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        staff = SystemUser.objects.create_user(
            login_identifier="PA-VSTCONC00001", permission_role=role, full_name="競合職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=role, business_function="VISIT_CHANGE",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="ALLOW",
        )
        user = FacilityUser.objects.create(
            full_name="取消競合対象", name_kana="トリケシキョウゴウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=today - timedelta(days=30),
        )
        yes_values = {field: WeeklyPlanVersion.DayValue.YES for field in (
            "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
            "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun",
            "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri",
            "bathing_sat",
        )}
        no_values = {field: WeeklyPlanVersion.DayValue.NO for field in yes_values}
        WeeklyPlanVersion.objects.create(facility_user=user, effective_date=yesterday, **yes_values)
        WeeklyPlanVersion.objects.create(facility_user=user, effective_date=today, **no_values)
        change = VisitPlanChange.objects.create(
            facility_user=user, target_date=today,
            change_category=VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="取消と当日再判定の競合",
        )
        barrier = threading.Barrier(2)
        outcomes = []
        outcomes_lock = threading.Lock()

        def cancel():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=staff.pk))
                barrier.wait(timeout=10)
                cancel_visit_change(request, change_id=change.pk, reason="職員取消")
                outcome = "cancelled"
            except VisitScheduleOperationError:
                outcome = "cancel_rejected_after_recheck"
            except Exception as exc:
                outcome = f"unexpected_cancel:{type(exc).__name__}"
            finally:
                close_old_connections()
            with outcomes_lock:
                outcomes.append(outcome)

        def recheck():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                outcome = f"rechecked:{recheck_target_day()}"
            except Exception as exc:
                outcome = f"unexpected_recheck:{type(exc).__name__}"
            finally:
                close_old_connections()
            with outcomes_lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=cancel), threading.Thread(target=recheck)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(len(outcomes), 2)
        self.assertFalse(any(value.startswith("unexpected_") for value in outcomes), outcomes)
        self.assertEqual(outcomes.count("cancelled") + outcomes.count("rechecked:1"), 1)
        change.refresh_from_db()
        self.assertFalse(change.is_active)
        histories = OperationHistory.objects.filter(
            target_entity="No.9", target_record_id=str(change.pk),
        )
        self.assertEqual(histories.count(), 1)


def _calendar_closure_expected(target_date):
    from core.services.facility_calendar import bath_plan_closure_impact
    row = FacilityCalendar.objects.filter(target_date=target_date).first()
    return {
        "target_date": row.target_date.isoformat() if row else None,
        "day_type": row.day_type if row else None,
        "name_reason": row.name_reason if row else None,
        "remarks": row.remarks if row else None,
        "bath_plans": bath_plan_closure_impact(target_date)["plans"],
    }


class FacilityCalendarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = django_timezone.localdate()
        cls.role = PermissionRole.objects.create(
            role_name="施設カレンダーテスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-CALENDAR0001", password="Facility-Calendar-Test-Password-1",
            permission_role=cls.role, full_name="カレンダー職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for code in ("CALENDAR_EXCEPTION", "VISIT_CHANGE"):
            FunctionPermission.objects.create(
                permission_role=cls.role, business_function=code,
                view_permission=FunctionPermission.PermissionValue.ALLOW,
                create_permission=FunctionPermission.PermissionValue.ALLOW,
                edit_permission=FunctionPermission.PermissionValue.ALLOW,
                delete_permission=FunctionPermission.PermissionValue.ALLOW,
                confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                manage_permission=FunctionPermission.PermissionValue.ALLOW,
            )
        FacilityOperationVersion.objects.create(
            effective_date=cls.today - timedelta(days=40),
            sunday="営業", monday="営業", tuesday="営業", wednesday="営業",
            thursday="営業", friday="営業", saturday="営業", holiday_policy="原則営業",
        )

    def setUp(self):
        from types import SimpleNamespace
        self.request = SimpleNamespace(user=self.staff)
        self.client.force_login(self.staff)

    def _change(self, *, action="create", target=None, source=None, day_type="休業日", nonce=None,
                expected=None, confirm=True, before_open=False, **kwargs):
        from core.services.facility_calendar import change_calendar_exception
        actual_target = target or self.today + timedelta(days=5)
        if action in {"emergency_close", "emergency_remove"} and expected is None:
            expected = _calendar_closure_expected(source or actual_target)
        return change_calendar_exception(
            self.request, action=action, target_date=actual_target,
            source_date=source, day_type=day_type, name_reason="臨時設定", remarks="備考",
            nonce=nonce or uuid4().hex, expected=expected, confirm_change=confirm,
            before_open=before_open, reason=kwargs.pop("reason", "当日開始前の確認"), **kwargs,
        )

    def test_t01_future_exception_create_edit_delete_list_and_audit(self):
        target = self.today + timedelta(days=5)
        row = self._change(target=target)
        self.assertEqual(row.day_type, "休業日")
        original = {"target_date": target.isoformat(), "day_type": row.day_type,
                    "name_reason": row.name_reason, "remarks": row.remarks}
        new_date = target + timedelta(days=1)
        row = self._change(action="edit", target=new_date, source=target,
                           day_type="休業日", expected=original)
        self.assertEqual(row.target_date, new_date)
        self.assertContains(self.client.get("/staff/calendar-exceptions/"), "臨時設定")
        self._change(action="delete", target=new_date, source=new_date,
                     expected={"target_date": new_date.isoformat(), "day_type": row.day_type,
                               "name_reason": row.name_reason, "remarks": row.remarks})
        self.assertFalse(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.31").count(), 3)
        post_date = self.today + timedelta(days=12)
        response = self.client.post("/staff/calendar-exceptions/", {
            "action": "create", "target_date": post_date.isoformat(), "day_type": "休業日",
            "name_reason": "画面経由", "remarks": "確認", "nonce": uuid4().hex,
            "confirm_change": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(FacilityCalendar.objects.filter(target_date=post_date, name_reason="画面経由").exists())

    def test_t02_reject_duplicate_past_invalid_day_type_and_same_day_extra_open(self):
        from core.services.facility_calendar import FacilityCalendarError
        target = self.today + timedelta(days=2)
        self._change(target=target)
        with self.assertRaises(FacilityCalendarError):
            self._change(target=target)
        with self.assertRaises(FacilityCalendarError):
            self._change(target=self.today - timedelta(days=1))
        with self.assertRaises(FacilityCalendarError):
            self._change(target=self.today, day_type="臨時営業日", action="create")
        with self.assertRaises(FacilityCalendarError):
            self._change(target=self.today + timedelta(days=3), day_type="unknown")
        self.assertEqual(FacilityCalendar.objects.count(), 1)

    def test_t03_calendar_exception_has_priority_and_visit_screen_shows_state(self):
        from core.services.visit_schedule import derive_daily_visit
        from core.services.facility_operations import WEEKLY_FIELDS
        user = FacilityUser.objects.create(
            full_name="例外確認利用者", name_kana="レイガイカクニン", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=30),
        )
        WeeklyPlanVersion.objects.create(facility_user=user, effective_date=self.today - timedelta(days=30),
                                         **{field: "○" for field in WEEKLY_FIELDS})
        target = self.today + timedelta(days=5)
        FacilityCalendar.objects.create(target_date=target, day_type="休業日")
        result = derive_daily_visit(user, target)
        self.assertEqual(result.status, "休業")
        self.assertTrue(result.holiday_unconfirmed)
        regular_open = target + timedelta(days=1)
        self.assertTrue(derive_daily_visit(user, regular_open).operating)
        closed_baseline = target + timedelta(days=3)
        FacilityOperationVersion.objects.create(
            effective_date=closed_baseline,
            sunday="休業", monday="休業", tuesday="休業", wednesday="休業",
            thursday="休業", friday="休業", saturday="休業", holiday_policy="原則休業",
        )
        self.assertFalse(derive_daily_visit(user, closed_baseline).operating)
        extra_open = closed_baseline + timedelta(days=1)
        FacilityCalendar.objects.create(target_date=extra_open, day_type="臨時営業日")
        self.assertTrue(derive_daily_visit(user, extra_open).operating)
        response = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})
        self.assertContains(response, "施設営業状態：休業")
        self.assertContains(response, "祝日情報未確認")

    def test_t04_calendar_updates_rederive_without_changing_no9_history(self):
        from core.services.visit_schedule import derive_daily_visit
        from core.services.facility_operations import WEEKLY_FIELDS
        user = FacilityUser.objects.create(
            full_name="履歴保持利用者", name_kana="リレキホジ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=30),
        )
        WeeklyPlanVersion.objects.create(facility_user=user, effective_date=self.today - timedelta(days=30),
                                         **{field: "○" for field in WEEKLY_FIELDS})
        target = self.today + timedelta(days=4)
        change = VisitPlanChange.objects.create(
            facility_user=user, target_date=target, change_category="予定欠席", bathing_preference=None,
            applicant_type="本人", applicant_name="本人", reason="予定", is_active=True,
        )
        self._change(target=target)
        self.assertEqual(derive_daily_visit(user, target).status, "休業")
        closed_view = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})
        self.assertEqual(closed_view.context["basic_count"], 0)
        self.assertEqual(closed_view.context["scheduled_absence_count"], 0)
        self.assertTrue(VisitPlanChange.objects.get(pk=change.pk).is_active)
        FacilityCalendar.objects.filter(target_date=target).delete()
        self.assertEqual(derive_daily_visit(user, target).status, "予定欠席")
        reopened_view = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})
        self.assertEqual(reopened_view.context["scheduled_absence_count"], 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.9").count(), 0)

    def test_t05_permissions_are_checked_on_direct_screen_and_post(self):
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        from types import SimpleNamespace
        FunctionPermission.objects.filter(permission_role=self.role, business_function="CALENDAR_EXCEPTION").update(
            create_permission=FunctionPermission.PermissionValue.DENY,
        )
        response = self.client.post("/staff/calendar-exceptions/", {
            "action": "create", "target_date": (self.today + timedelta(days=4)).isoformat(),
            "day_type": "休業日", "nonce": uuid4().hex, "confirm_change": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(FacilityCalendar.objects.exists())
        self.assertEqual(self.client.get("/staff/calendar-exceptions/").status_code, 200)
        target = self.today + timedelta(days=7)
        row = FacilityCalendar.objects.create(target_date=target, day_type="休業日", name_reason="保護")
        expected = {"target_date": target.isoformat(), "day_type": row.day_type,
                    "name_reason": row.name_reason, "remarks": row.remarks}
        for operation, action in (("edit", "edit"), ("delete", "delete")):
            FunctionPermission.objects.filter(permission_role=self.role, business_function="CALENDAR_EXCEPTION").update(
                **{f"{operation}_permission": FunctionPermission.PermissionValue.DENY})
            with self.assertRaises(FacilityCalendarError):
                change_calendar_exception(
                    SimpleNamespace(user=self.staff), action=action, target_date=target, source_date=target,
                    day_type="休業日", name_reason="改変", remarks="", nonce=uuid4().hex,
                    expected=expected, confirm_change=True,
                )
            row.refresh_from_db()
            self.assertEqual(row.name_reason, "保護")
        FunctionPermission.objects.filter(permission_role=self.role, business_function="CALENDAR_EXCEPTION").update(
            manage_permission=FunctionPermission.PermissionValue.DENY)
        with self.assertRaises(FacilityCalendarError):
            change_calendar_exception(
                SimpleNamespace(user=self.staff), action="emergency_close", target_date=self.today,
                day_type="休業日", name_reason="緊急", nonce=uuid4().hex, reason="確認",
                confirm_change=True, before_open=True,
            )
        self.assertFalse(FacilityCalendar.objects.filter(target_date=self.today).exists())

    def test_t06_records_16_17_19_to_23_block_but_no25_alone_does_not(self):
        from django.utils import timezone as djtz
        from core.services.facility_calendar import FacilityCalendarError
        today = self.today
        user = FacilityUser.objects.create(
            full_name="記録保護利用者", name_kana="キロクホゴ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=today - timedelta(days=30),
        )
        # Each record family is tested against the same fail-closed guard.
        cases = [
            ("No.16", lambda: HealthRecord.objects.create(facility_user=user, target_date=today)),
            ("No.17", lambda: HealthMeasurementRecord.objects.create(
                health_record=HealthRecord.objects.create(facility_user=user, target_date=today - timedelta(days=1)),
                measured_at=djtz.now(), measured_by=self.staff, temperature=Decimal("36.5"))),
            ("No.19", lambda: MealRecord.objects.create(
                facility_user=user, meal_menu=MealMenu.objects.create(target_date=today, meal_type="昼食", menu_content="献立"),
                recorder=self.staff, main_portion="完食", side_portion="完食", note_publish_status="非公開")),
            ("No.20", lambda: WaterRecord.objects.create(
                facility_user=user, recorded_by=self.staff, cup_count=1, cup_ml=200)),
            ("No.21", lambda: ActivityRecord.objects.create(
                facility_user=user, activity_master=ActivityMaster.objects.create(activity_name="確認活動", activity_category="体操"),
                recorder=self.staff, attendance="参加")),
            ("No.22", lambda: self._make_observation_for_today(user)),
            ("No.23", lambda: OtherRecord.objects.create(
                record_category="その他", facility_user=user, recorder=self.staff, content="確認", publish_status="非公開")),
        ]
        for index, (label, create_record) in enumerate(cases):
            with self.subTest(label=label):
                obj = create_record()
                with self.assertRaises(FacilityCalendarError):
                    self._change(action="emergency_close", target=today, day_type="休業日",
                                 nonce=f"block-{index}-{uuid4().hex}", before_open=True)
                if obj is not None:
                    obj.delete()
                # Remove helper records created for No.17 / No.19 / No.21.
                HealthMeasurementRecord.objects.all().delete()
                HealthRecord.objects.all().delete()
                MealRecord.objects.all().delete()
                MealMenu.objects.all().delete()
                ActivityObservationRecord.objects.all().delete()
                ActivityRecord.objects.all().delete()
                ActivityMaster.objects.all().delete()
                OtherRecord.objects.all().delete()
                WaterRecord.objects.all().delete()
        Photo.objects.create(recorder=self.staff, photo_category="一般写真", file_reference="photos/test.jpg")
        photo = Photo.objects.get()
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=user)
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_close", target=today, day_type="休業日", nonce=uuid4().hex, before_open=True)
        PhotoFacilityUserRelation.objects.all().delete()
        row = self._change(action="emergency_close", target=today, day_type="休業日", nonce=uuid4().hex, before_open=True)
        self.assertEqual(row.day_type, "休業日")

    def _make_observation_for_today(self, user):
        activity = ActivityRecord.objects.create(
            facility_user=user,
            activity_master=ActivityMaster.objects.create(activity_name="観察活動", activity_category="体操"),
            recorder=self.staff, attendance="参加",
        )
        return ActivityObservationRecord.objects.create(
            activity_record=activity, recorder=self.staff, record_category="様子・反応",
            content="観察", publish_status="非公開",
        )

    def test_t07_photo_capture_date_and_tag_removal_guard(self):
        from django.utils import timezone as djtz
        from core.services.facility_calendar import FacilityCalendarError
        user = FacilityUser.objects.create(
            full_name="写真利用者", name_kana="シャシン", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=2),
        )
        photo = Photo.objects.create(recorder=self.staff, photo_category="一般写真", file_reference="photos/test.jpg",
                                     captured_at=djtz.make_aware(datetime.combine(self.today, datetime.min.time())))
        Photo.objects.filter(pk=photo.pk).update(created_at=djtz.now() - timedelta(days=1))
        tag = PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=user)
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_close", target=self.today, day_type="休業日", nonce=uuid4().hex, before_open=True)
        tag.delete()
        row = self._change(action="emergency_close", target=self.today, day_type="休業日", nonce=uuid4().hex, before_open=True)
        self.assertIsNotNone(row)

    def test_t07_photo_created_date_is_used_when_capture_time_is_missing(self):
        from core.services.facility_calendar import FacilityCalendarError
        user = FacilityUser.objects.create(
            full_name="撮影日時なし利用者", name_kana="サツエイジナシ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=2),
        )
        photo = Photo.objects.create(recorder=self.staff, photo_category="一般写真", file_reference="photos/fallback.jpg")
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=user)
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_close", target=self.today, day_type="休業日", nonce=uuid4().hex, before_open=True)

    def test_t08_audit_failure_rolls_back_and_nonce_prevents_replay(self):
        from core.services.facility_calendar import FacilityCalendarError
        target = self.today + timedelta(days=6)
        nonce = uuid4().hex
        with patch("core.services.facility_calendar.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(FacilityCalendarError):
                self._change(target=target, nonce=nonce)
        self.assertFalse(FacilityCalendar.objects.filter(target_date=target).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.31").exists())
        row = self._change(target=target, nonce=nonce)
        with self.assertRaises(FacilityCalendarError):
            self._change(target=target, nonce=nonce)
        self.assertEqual(FacilityCalendar.objects.filter(target_date=target).count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.31", target_record_id=str(row.pk)).count(), 1)

    def test_t08_emergency_remove_restores_regular_closed_day(self):
        weekday_field = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[self.today.weekday()]
        operation = FacilityOperationVersion.objects.get()
        setattr(operation, weekday_field, "休業")
        operation.save(update_fields=(weekday_field,))
        row = FacilityCalendar.objects.create(target_date=self.today, day_type="臨時営業日")
        self._change(action="emergency_remove", target=self.today, source=self.today,
                     nonce=uuid4().hex, before_open=True, reason="営業開始前に取消")
        self.assertFalse(FacilityCalendar.objects.filter(pk=row.pk).exists())
        history = OperationHistory.objects.get(target_entity="No.31", target_record_id=str(row.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.DELETE)
        self.assertIsNone(history.change_details["after"])

    def test_a35_r11_t01_emergency_remove_deletes_no10_and_records_both_audits(self):
        from core.models import BathPlan, BathSlot

        weekday_field = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[self.today.weekday()]
        operation = FacilityOperationVersion.objects.get()
        setattr(operation, weekday_field, "休業")
        operation.save(update_fields=(weekday_field,))
        slot = BathSlot.objects.create(
            setting_version_id=uuid4(), slot_number=1,
            start_time=datetime.strptime("09:00", "%H:%M").time(),
            end_time=datetime.strptime("09:30", "%H:%M").time(),
            slot_type="区分なし", is_active=True,
        )
        user = FacilityUser.objects.create(
            full_name="臨時営業取消対象者", name_kana="トリケシタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=10),
        )
        plan = BathPlan.objects.create(
            target_date=self.today, bath_slot=slot, facility_user=user, assigned_staff=self.staff,
        )
        row = FacilityCalendar.objects.create(target_date=self.today, day_type="臨時営業日")

        self._change(
            action="emergency_remove", target=self.today, source=self.today,
            day_type="臨時営業日", nonce=uuid4().hex, before_open=True,
            reason="営業開始前に臨時営業を取り消す",
        )

        self.assertFalse(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertFalse(BathPlan.objects.filter(pk=plan.pk).exists())
        plan_history = OperationHistory.objects.get(target_entity="No.10", target_record_id=str(plan.pk))
        self.assertEqual(plan_history.operation_type, OperationHistory.OperationType.DELETE)
        self.assertEqual(plan_history.change_details["before"]["facility_user_id"], user.pk)
        self.assertIn("臨時営業取消", plan_history.change_details["reason"])
        calendar_history = OperationHistory.objects.get(target_entity="No.31", target_record_id=str(row.pk))
        self.assertEqual(calendar_history.operation_type, OperationHistory.OperationType.DELETE)

    def _a35_make_plan(self, target, *, user=True, staff=True, number=1):
        from core.models import BathPlan, BathSlot
        versions = getattr(self, "_a35_slot_versions", {})
        setting_version_id = versions.setdefault(target, uuid4())
        self._a35_slot_versions = versions
        start_time = (datetime.combine(target, datetime.strptime("09:00", "%H:%M").time())
                      + timedelta(minutes=30 * (number - 1))).time()
        end_time = (datetime.combine(target, datetime.strptime("09:00", "%H:%M").time())
                    + timedelta(minutes=30 * number)).time()
        slot = BathSlot.objects.create(
            setting_version_id=setting_version_id, slot_number=number,
            start_time=start_time, end_time=end_time, slot_type="区分なし", is_active=True,
        )
        facility_user = None
        if user:
            facility_user = FacilityUser.objects.create(
                full_name=f"取消対象{number}", name_kana=f"トリケシ{number}",
                care_level=FacilityUser.CareLevel.CARE_1, start_date=target - timedelta(days=10),
            )
        return BathPlan.objects.create(
            target_date=target, bath_slot=slot, facility_user=facility_user,
            assigned_staff=self.staff if staff else None,
        )

    def _a35_make_extra_open(self, target):
        weekday_field = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[target.weekday()]
        operation = FacilityOperationVersion.objects.get()
        setattr(operation, weekday_field, "休業")
        operation.save(update_fields=(weekday_field,))
        return FacilityCalendar.objects.create(target_date=target, day_type="臨時営業日")

    def test_a35_r11_t04_staff_only_plan_is_deleted_with_record(self):
        plan = self._a35_make_plan(self.today, user=False, staff=True)
        row = self._a35_make_extra_open(self.today)
        self._change(action="emergency_remove", target=self.today, source=self.today,
                     before_open=True, reason="担当のみ予定の影響確認")
        self.assertFalse(BathPlan.objects.filter(pk=plan.pk).exists())
        audit = OperationHistory.objects.get(target_entity="No.10", target_record_id=str(plan.pk))
        self.assertIsNone(audit.change_details["before"]["facility_user_id"])
        self.assertEqual(audit.change_details["before"]["assigned_staff_id"], self.staff.pk)
        self.assertTrue(audit.change_details["reason"])
        self.assertFalse(FacilityCalendar.objects.filter(pk=row.pk).exists())

    def test_a35_r11_user_only_plan_is_deleted_and_audited(self):
        from core.models import BathPlan
        plan = self._a35_make_plan(self.today, user=True, staff=False)
        row = self._a35_make_extra_open(self.today)
        self._change(action="emergency_remove", target=self.today, source=self.today,
                     before_open=True, reason="利用者のみ予定の影響確認")
        self.assertFalse(BathPlan.objects.filter(pk=plan.pk).exists())
        audit = OperationHistory.objects.get(target_entity="No.10", target_record_id=str(plan.pk))
        self.assertEqual(audit.change_details["before"]["facility_user_id"], plan.facility_user_id)
        self.assertIsNone(audit.change_details["before"]["assigned_staff_id"])
        self.assertTrue(audit.change_details["reason"])
        self.assertFalse(FacilityCalendar.objects.filter(pk=row.pk).exists())

    def test_a35_r11_t05_missing_acknowledgment_changes_nothing(self):
        from core.services.facility_calendar import FacilityCalendarError
        plan = self._a35_make_plan(self.today)
        row = self._a35_make_extra_open(self.today)
        before = _calendar_closure_expected(self.today)
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_remove", target=self.today, source=self.today,
                         before_open=True, confirm=False, expected=before, reason="未了承")
        self.assertTrue(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertTrue(BathPlan.objects.filter(pk=plan.pk).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.31", "No.10")).exists())

    def test_a35_r11_t06_no18_blocks_cancellation_without_partial_change(self):
        from core.models import BathRecord
        from core.services.facility_calendar import FacilityCalendarError
        plan = self._a35_make_plan(self.today)
        row = self._a35_make_extra_open(self.today)
        BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人希望", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_remove", target=self.today, source=self.today,
                         before_open=True, reason="No.18保護")
        self.assertTrue(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertTrue(BathPlan.objects.filter(pk=plan.pk).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.31", "No.10")).exists())

    def test_a35_r11_t07_other_day_record_blocks_cancellation(self):
        from core.services.facility_calendar import FacilityCalendarError
        user = FacilityUser.objects.create(
            full_name="休業保護対象", name_kana="キュウギョウホゴ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=5),
        )
        plan = self._a35_make_plan(self.today, user=True)
        row = self._a35_make_extra_open(self.today)
        OtherRecord.objects.create(
            record_category="その他", facility_user=user, recorder=self.staff,
            content="休業化禁止対象", publish_status="非公開",
        )
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_remove", target=self.today, source=self.today,
                         before_open=True, reason="業務記録保護")
        self.assertTrue(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertTrue(BathPlan.objects.filter(pk=plan.pk).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.31", "No.10")).exists())

    def test_a35_r11_t08_stale_impact_snapshot_rejects_all_changes(self):
        from core.services.facility_calendar import FacilityCalendarError
        first = self._a35_make_plan(self.today, number=1)
        row = self._a35_make_extra_open(self.today)
        expected = _calendar_closure_expected(self.today)
        second = self._a35_make_plan(self.today, user=False, number=2)
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_remove", target=self.today, source=self.today,
                         before_open=True, expected=expected, reason="確認後に予定追加")
        self.assertTrue(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertEqual(set(BathPlan.objects.filter(target_date=self.today).values_list("pk", flat=True)),
                         {first.pk, second.pk})
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.31", "No.10")).exists())

    def test_a35_r11_t09_no10_audit_failure_rolls_back_no31_and_no10(self):
        from core.services.facility_calendar import FacilityCalendarError
        plan = self._a35_make_plan(self.today)
        row = self._a35_make_extra_open(self.today)
        with patch("core.services.bath_plans.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(FacilityCalendarError):
                self._change(action="emergency_remove", target=self.today, source=self.today,
                             before_open=True, reason="監査失敗")
        self.assertTrue(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertTrue(BathPlan.objects.filter(pk=plan.pk).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.31", "No.10")).exists())

    def test_a35_r11_t10_no9_and_no35_survive_and_no10_is_not_restored(self):
        from core.models import BathPlan, BathSlot, VisitPlanChange
        plan = self._a35_make_plan(self.today)
        slot_id = plan.bath_slot_id
        user = plan.facility_user
        no9 = VisitPlanChange.objects.create(
            facility_user=user, target_date=self.today,
            change_category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
            bathing_preference=VisitPlanChange.BathingPreference.YES,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="確認者", reason="入浴希望",
        )
        self._a35_make_extra_open(self.today)
        self._change(action="emergency_remove", target=self.today, source=self.today,
                     before_open=True, reason="No.9・35保護")
        self.assertTrue(VisitPlanChange.objects.filter(pk=no9.pk).exists())
        self.assertTrue(BathSlot.objects.filter(pk=slot_id).exists())
        self.assertFalse(BathPlan.objects.filter(pk=plan.pk).exists())

    def test_a35_r11_t13_future_extra_open_cancellation_deletes_plans_and_audits(self):
        from core.models import BathPlan
        target = self.today + timedelta(days=6)
        plan = self._a35_make_plan(target)
        row = self._a35_make_extra_open(target)
        expected = _calendar_closure_expected(target)
        preview = self.client.get("/staff/calendar-exceptions/", {"from": target.isoformat(), "to": target.isoformat()})
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "削除対象入浴予定：1件")
        self.assertContains(preview, "削除件数・影響を確認し、休業化を了承します")
        self._change(action="delete", target=target, source=target, day_type="臨時営業日",
                     expected=expected, confirm=True)
        self.assertFalse(FacilityCalendar.objects.filter(pk=row.pk).exists())
        self.assertFalse(BathPlan.objects.filter(pk=plan.pk).exists())
        history = OperationHistory.objects.get(target_entity="No.10", target_record_id=str(plan.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.DELETE)
        self.assertIn("臨時営業例外の取消", history.change_details["reason"])

    def test_a35_r11_t14_reopening_does_not_restore_deleted_plans(self):
        from core.models import BathPlan
        target = self.today + timedelta(days=6)
        plan = self._a35_make_plan(target)
        row = self._a35_make_extra_open(target)
        self._change(action="delete", target=target, source=target, day_type="臨時営業日",
                     expected=_calendar_closure_expected(target), confirm=True)
        self.assertFalse(BathPlan.objects.filter(pk=plan.pk).exists())
        reopened = self._change(action="create", target=target, day_type="臨時営業日", confirm=True)
        self.assertTrue(FacilityCalendar.objects.filter(pk=reopened.pk).exists())
        self.assertFalse(BathPlan.objects.filter(target_date=target).exists())

    def test_t09_screen_exposes_filters_permissions_and_calendar_summary(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/calendar-exceptions/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "登録済み例外")
        self.assertContains(response, "祝日情報が未確認")
        self.assertContains(response, "weekday-cards")
        self.assertContains(response, "facility-calendar-experience.css?v=a35-3")
        self.assertContains(response, "facility-calendar-experience.js?v=a35-2")
        self.assertContains(response, "本日の営業状態")
        self.assertContains(response, "休業化の手続きへ")
        self.assertContains(response, "新規登録")
        self.assertContains(response, "削除対象入浴予定：")
        self.assertNotContains(response, "入浴予定入浴予定")
        self.assertContains(response, "calendar-layout")
        self.assertContains(response, "id=\"create-dialog\"")
        self.assertNotContains(response, "No.38")
        self.assertNotContains(response, "No.31")
        self.assertNotContains(response, "No.10")
        self.assertNotContains(response, "No.18")
        self.assertNotContains(response, "第19作業単位へ引き継いでいます")
        self.assertContains(self.client.get("/staff/"), "臨時営業・休業日設定")

    def test_facility_operation_settings_link_requires_existing_view_permission_only(self):
        response = self.client.get("/staff/calendar-exceptions/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "基本営業曜日の設定へ")

        setting_permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        response = self.client.get("/staff/calendar-exceptions/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "基本営業曜日は施設運営設定で変更できます。")
        self.assertContains(response, 'href="/staff/settings/facility-operation/"')

        settings_response = self.client.get("/staff/settings/facility-operation/")
        self.assertEqual(settings_response.status_code, 200)
        self.assertFalse(settings_response.context["can_manage_operation_settings"])
        self.assertEqual(setting_permission.manage_permission, FunctionPermission.PermissionValue.DENY)

    def test_v18_2_01_emergency_close_rejects_unchecked_before_open_confirmation(self):
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception

        for index, before_open in enumerate((False, None)):
            with self.subTest(before_open=before_open):
                kwargs = {}
                if before_open is not None:
                    kwargs["before_open"] = before_open
                with self.assertRaises(FacilityCalendarError):
                    change_calendar_exception(
                        self.request, action="emergency_close", target_date=self.today,
                        nonce=f"v18-2-01-{index}-{uuid4().hex}", reason="確認済み",
                        confirm_change=True, **kwargs,
                    )
                self.assertFalse(FacilityCalendar.objects.filter(target_date=self.today).exists())
                self.assertFalse(OperationHistory.objects.filter(target_entity="No.31").exists())


    def test_t19_3_15_emergency_close_is_blocked_by_existing_bath_record(self):
        from core.models import BathRecord, BathPlan, BathSlot
        from core.services.facility_calendar import FacilityCalendarError
        slot = BathSlot.objects.create(
            setting_version_id=uuid4(), slot_number=1, start_time=datetime.strptime("09:00", "%H:%M").time(),
            end_time=datetime.strptime("09:30", "%H:%M").time(), slot_type="区分なし", is_active=True,
        )
        user = FacilityUser.objects.create(
            full_name="入浴記録利用者", name_kana="ニュウヨク", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=10),
        )
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=slot,
                                       facility_user=user, assigned_staff=self.staff)
        BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人希望", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        with self.assertRaises(FacilityCalendarError):
            self._change(action="emergency_close", target=self.today, confirm=True, before_open=True)
        self.assertFalse(FacilityCalendar.objects.filter(target_date=self.today).exists())
        self.assertTrue(BathRecord.objects.filter(bath_plan=plan).exists())


class FacilityCalendarConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.today = django_timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="施設カレンダー競合", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-CALCONCUR001", password="Facility-Calendar-Concurrency-Password-1",
            permission_role=self.role, full_name="競合職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED, credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="CALENDAR_EXCEPTION",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW", delete_permission="ALLOW",
            confirm_permission="NOT_APPLICABLE", publish_permission="NOT_APPLICABLE", manage_permission="ALLOW",
        )
        FacilityOperationVersion.objects.create(
            effective_date=self.today - timedelta(days=30), sunday="営業", monday="営業", tuesday="営業",
            wednesday="営業", thursday="営業", friday="営業", saturday="営業", holiday_policy="原則営業",
        )
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="WATER_RECORD",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="DENY",
            delete_permission="DENY", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        self.facility_user = FacilityUser.objects.create(
            full_name="休業競合対象者", name_kana="キュウギョウキョウゴウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today,
        )
        SystemSetting.objects.create(
            setting_code="WATER_CUP_STANDARD_ML", setting_name="水分1杯の標準換算量",
            setting_category="水分", setting_value="200", value_type="整数", unit="mL", is_active=True,
        )

    def test_t08_concurrent_same_nonce_calendar_posts_commit_once(self):
        from types import SimpleNamespace
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        target = self.today + timedelta(days=3)
        nonce = uuid4().hex
        barrier = threading.Barrier(2)
        outcomes = []
        outcome_lock = threading.Lock()

        def submit():
            close_old_connections()
            try:
                worker = SystemUser.objects.get(pk=self.staff.pk)
                barrier.wait(timeout=10)
                change_calendar_exception(
                    SimpleNamespace(user=worker), action="create", target_date=target,
                    day_type="休業日", name_reason="競合", remarks="", nonce=nonce, confirm_change=True,
                )
                result = "saved"
            except FacilityCalendarError:
                result = "rejected"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with outcome_lock:
                outcomes.append(result)

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(outcomes.count("saved"), 1, outcomes)
        self.assertEqual(outcomes.count("rejected"), 1, outcomes)
        self.assertEqual(FacilityCalendar.objects.filter(target_date=target).count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.31").count(), 1)

    def test_v18_2_02_committed_record_is_detected_by_later_emergency_close(self):
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        from core.services.water_records import issue_water_cup_token, register_water_cup

        target = self.today
        register_water_cup(
            SimpleNamespace(user=self.staff), self.facility_user.pk,
            issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk),
        )
        self.assertEqual(WaterRecord.objects.filter(created_at__date=target).count(), 1)
        with self.assertRaises(FacilityCalendarError):
            change_calendar_exception(
                SimpleNamespace(user=self.staff), action="emergency_close", target_date=target,
                nonce=uuid4().hex, reason="記録登録後の確認", confirm_change=True, before_open=True,
                expected=_calendar_closure_expected(target),
            )
        self.assertFalse(FacilityCalendar.objects.filter(target_date=target).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.31").count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 1)

    def test_v18_2_03_record_registration_after_committed_emergency_close_does_not_conflict(self):
        from threading import Event, Thread
        from core.services.facility_calendar import change_calendar_exception
        from core.services.water_records import issue_water_cup_token, register_water_cup

        target = self.today
        close_has_parent_locks = Event()
        allow_close_check = Event()
        record_attempts_publication_lock = Event()
        close_outcomes = []
        record_outcomes = []
        worker_errors = []
        request_token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)

        def close_execute_wrapper(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "select" in sql.lower() and "for update" in sql.lower() and "core_facilityuser" in sql.lower():
                close_has_parent_locks.set()
                if not allow_close_check.wait(10):
                    raise AssertionError("close test gate timed out")
            return result

        def record_execute_wrapper(execute, sql, params, many, context):
            if "pg_advisory_xact_lock" in sql.lower():
                record_attempts_publication_lock.set()
            return execute(sql, params, many, context)

        def close_worker():
            close_old_connections()
            try:
                user = SystemUser.objects.get(pk=self.staff.pk)
                with connection.execute_wrapper(close_execute_wrapper):
                    change_calendar_exception(
                        SimpleNamespace(user=user), action="emergency_close", target_date=target,
                        nonce=uuid4().hex, reason="開始前の確認", confirm_change=True, before_open=True,
                        expected=_calendar_closure_expected(target),
                    )
                close_outcomes.append("saved")
            except Exception as exc:
                worker_errors.append(("close", exc))
            finally:
                close_old_connections()

        def record_worker():
            close_old_connections()
            try:
                user = SystemUser.objects.get(pk=self.staff.pk)
                with connection.execute_wrapper(record_execute_wrapper):
                    register_water_cup(SimpleNamespace(user=user), self.facility_user.pk, request_token)
                record_outcomes.append("saved")
            except Exception as exc:
                record_outcomes.append(f"rejected:{type(exc).__name__}")
            finally:
                close_old_connections()

        close_thread = Thread(target=close_worker)
        record_thread = Thread(target=record_worker)
        close_thread.start()
        self.assertTrue(close_has_parent_locks.wait(10), "emergency-close did not reach the No.4 lock boundary")
        record_thread.start()
        self.assertTrue(
            record_attempts_publication_lock.wait(10),
            "record registration did not attempt the shared publication-day lock",
        )
        allow_close_check.set()
        close_thread.join(timeout=15)
        record_thread.join(timeout=15)

        self.assertFalse(close_thread.is_alive(), "emergency-close worker did not finish")
        self.assertFalse(record_thread.is_alive(), "record-registration worker did not finish")
        self.assertEqual(worker_errors, [])
        closed = FacilityCalendar.objects.filter(target_date=target, day_type=FacilityCalendar.DayType.CLOSED).exists()
        water_record_exists = WaterRecord.objects.filter(created_at__date=target).exists()
        no31_histories = OperationHistory.objects.filter(target_entity="No.31").count()
        no20_histories = OperationHistory.objects.filter(target_entity="No.20").count()
        self.assertFalse(
            closed and water_record_exists,
            "No.4ロック解放後に水分記録が登録され、当日休業状態と禁止対象記録が併存しました。"
            f" close={close_outcomes}, record={record_outcomes}, No.31履歴={no31_histories},"
            f" No.20履歴={no20_histories}",
        )
        self.assertEqual(close_outcomes, ["saved"])
        self.assertEqual(record_outcomes, ["rejected:WaterRecordOperationError"])
        self.assertEqual(no31_histories, 1)
        self.assertEqual(no20_histories, 0)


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
            FacilityCalendar.objects.count(),
            SystemSetting.objects.count(),
            FacilityOperationVersion.objects.count(),
            WeeklyPlanVersion.objects.count(),
            WaterRecord.objects.count(),
            HealthRecord.objects.count(),
            HealthMeasurementRecord.objects.count(),
            MealMenuSource.objects.count(),
            MealMenu.objects.count(),
            MealRecord.objects.count(),
            OtherRecord.objects.count(),
            ActivityMaster.objects.count(),
            ActivityPlan.objects.count(),
            ActivityRecord.objects.count(),
            ActivityObservationRecord.objects.count(),
            Photo.objects.count(),
            PhotoFacilityUserRelation.objects.count(),
            VisitPlanChange.objects.count(),
            BathSlot.objects.count(),
            BathPlan.objects.count(),
            BathRecord.objects.count(),
            Notebook.objects.count(),
            NotebookPhotoRelation.objects.count(),
            ContactMessage.objects.count(),
            ContactMessageDraft.objects.count(),
            ContactMessageDraftRecipient.objects.count(),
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

    def test_migrations_create_approved_business_tables_and_no_seed_rows(self):
        tables = set(connection.introspection.table_names())
        expected = {
            "core_systemuser",
            "core_permissionrole",
            "core_facilityuser",
            "core_functionpermission",
            "core_operationhistory",
            "core_systemlog",
            "core_loginattemptstate",
            "core_facilitycalendar",
            "core_systemsetting",
            "core_facilityoperationversion",
            "core_weeklyplanversion",
            "core_healthrecord",
            "core_healthmeasurementrecord",
            "core_mealmenusource",
            "core_mealmenu",
            "core_mealrecord",
            "core_otherrecord",
            "core_activitymaster",
            "core_activityplan",
            "core_activityrecord",
            "core_activityobservationrecord",
            "core_photo",
            "core_photofacilityuserrelation",
            "core_visitplanchange",
            "core_bathslot",
            "core_bathplan",
            "core_bathrecord",
            "core_holidayyear",
            "core_holidaydetail",
            "core_notebook",
            "core_notebookphotorelation",
            "core_contactmessage",
            "core_contactmessagedraft",
            "core_contactmessagedraftrecipient",
            "django_migrations",
        }
        self.assertTrue(expected.issubset(tables))
        self.assertEqual(
            {name for name in tables if name.startswith("core_")},
            expected - {"django_migrations"} | {"core_waterrecord"},
        )
        self.assertIn("django_session", tables)
        self.assertNotIn("auth_user", tables)
        self.assertNotIn("auth_group", tables)
        self.assertNotIn("auth_permission", tables)
        self.assertEqual(self.initial_model_row_counts, (0,) * 32)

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
        self.assertEqual(PermissionRole.objects.count(), 4)
        self.assertEqual(FunctionPermission.objects.count(), 124)
        self.assertEqual(FacilityUser.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 129)
        self.assertEqual(SystemLog.objects.count(), 1)

        roles = {role.role_name: role for role in PermissionRole.objects.all()}
        self.assertEqual(set(roles), {"一般職員", "記録確認担当", "施設管理者", "家族・本人"})
        self.assertTrue(all(roles[name].target_account_group == "職員系" for name in ("一般職員", "記録確認担当", "施設管理者")))
        self.assertEqual(roles["家族・本人"].target_account_group, PermissionRole.AccountGroup.FAMILY_AND_PERSON)
        self.assertEqual(roles["家族・本人"].status, PermissionRole.Status.ENABLED)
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
        family_setup_history = OperationHistory.objects.filter(
            change_details__family_fixed_role_setup_id=success_log.related_info["family_fixed_role_setup_id"]
        )
        self.assertEqual(family_setup_history.count(), 32)
        self.assertEqual(Counter(family_setup_history.values_list("target_entity", flat=True)), Counter({"No.2": 1, "No.3": 31}))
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
        rows = list(FunctionPermission.objects.filter(
            permission_role__target_account_group=PermissionRole.AccountGroup.STAFF,
        ).select_related("permission_role"))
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
        self.assertEqual(PermissionRole.objects.count(), 4)
        self.assertEqual(FunctionPermission.objects.count(), 124)
        self.assertEqual(SystemUser.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.count(), 129)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 1)

class StaffPermissionTests(TestCase):
    def setUp(self):
        from django.test import RequestFactory

        self.role = PermissionRole.objects.create(
            role_name="権限判定テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.user = SystemUser.objects.create_user(
            login_identifier="PA-STAFFTEST123",
            full_name="架空の権限判定職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        self.request = RequestFactory().get("/")
        self.request.user = self.user
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="HEALTH_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.ALLOW,
            publish_permission=FunctionPermission.PermissionValue.ALLOW,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )

    def check(self, business_function="HEALTH_RECORD", operation="view"):
        from .services.staff_permissions import has_staff_permission

        return has_staff_permission(self.request, business_function, operation)

    def test_enabled_authenticated_staff_with_allow_is_permitted(self):
        self.assertTrue(self.check())

    def test_deny_and_not_applicable_are_refused_independently(self):
        self.assertFalse(self.check(operation="create"))
        self.assertFalse(self.check(operation="edit"))

    def test_missing_function_permission_is_refused(self):
        self.permission.delete()
        self.assertFalse(self.check())

    def test_unknown_function_and_operation_are_refused(self):
        self.assertFalse(self.check(business_function="UNKNOWN_FUNCTION"))
        self.assertFalse(self.check(operation="unknown"))

    def test_non_applicable_operation_is_refused(self):
        self.assertFalse(self.check("PHOTO_PUBLISH", "view"))

    def test_operation_applicability_matches_the_approved_setup_matrix(self):
        from core.management.commands.initialize_facility import (
            APPLICABLE_OPERATIONS as setup_applicable_operations,
        )
        from .services.staff_permissions import APPLICABLE_OPERATIONS

        setup_matrix = {
            business_function: frozenset(field.removesuffix("_permission") for field in fields)
            for business_function, fields in setup_applicable_operations.items()
        }
        self.assertEqual(APPLICABLE_OPERATIONS, setup_matrix)

    def test_unauthenticated_request_is_refused(self):
        self.request.user = SimpleNamespace(is_authenticated=False, pk=self.user.pk)
        self.assertFalse(self.check())

    def test_user_type_account_status_and_all_non_regular_credentials_are_refused(self):
        self.request.user = SimpleNamespace(is_authenticated=False, pk=self.user.pk)
        self.assertFalse(self.check())
        self.request.user = self.user

        for account_type, account_status, credential_status in (
            (SystemUser.AccountType.FAMILY, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.REGULAR),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.DISABLED, SystemUser.CredentialStatus.REGULAR),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.NOT_ISSUED),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.PREPARING),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.TEMPORARY),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.REVOKED),
        ):
            with self.subTest(account_type=account_type, account_status=account_status, credential_status=credential_status):
                SystemUser.objects.filter(pk=self.user.pk).update(
                    account_type=account_type,
                    account_status=account_status,
                    credential_status=credential_status,
                )
                self.assertFalse(self.check())

    def test_disabled_or_non_staff_role_is_refused(self):
        for group, status in (
            (PermissionRole.AccountGroup.STAFF, PermissionRole.Status.DISABLED),
            (PermissionRole.AccountGroup.FAMILY_AND_PERSON, PermissionRole.Status.ENABLED),
        ):
            with self.subTest(group=group, status=status):
                if group == PermissionRole.AccountGroup.FAMILY_AND_PERSON:
                    family_role = PermissionRole.objects.create(
                        role_name="家族・本人", target_account_group=group, status=status,
                    )
                    SystemUser.objects.filter(pk=self.user.pk).update(permission_role=family_role)
                else:
                    PermissionRole.objects.filter(pk=self.role.pk).update(status=status)
                self.assertFalse(self.check())
                SystemUser.objects.filter(pk=self.user.pk).update(permission_role=self.role)
                PermissionRole.objects.filter(pk=self.role.pk).update(status=PermissionRole.Status.ENABLED)

    def test_database_state_changes_are_seen_on_the_next_check(self):
        self.assertTrue(self.check())
        SystemUser.objects.filter(pk=self.user.pk).update(
            credential_status=SystemUser.CredentialStatus.REVOKED
        )
        self.assertFalse(self.check())
        SystemUser.objects.filter(pk=self.user.pk).update(
            credential_status=SystemUser.CredentialStatus.REGULAR
        )
        self.assertTrue(self.check())

        FunctionPermission.objects.filter(pk=self.permission.pk).update(
            view_permission=FunctionPermission.PermissionValue.DENY
        )
        self.assertFalse(self.check())

    def test_permission_database_failure_fails_closed(self):
        from types import SimpleNamespace

        with patch.object(
            FunctionPermission.objects,
            "filter",
            return_value=SimpleNamespace(
                values_list=lambda *args, **kwargs: SimpleNamespace(
                    get=lambda: (_ for _ in ()).throw(RuntimeError("simulated database error"))
                )
            ),
        ):
            self.assertFalse(self.check())

    def test_user_database_failure_fails_closed(self):
        with patch.object(SystemUser.objects, "only", side_effect=RuntimeError("simulated database error")):
            self.assertFalse(self.check())

    def test_service_does_not_change_permission_data(self):
        before = list(
            FunctionPermission.objects.filter(pk=self.permission.pk).values_list(
                "view_permission", "create_permission", "edit_permission", "delete_permission",
                "confirm_permission", "publish_permission", "manage_permission",
            )
        )
        self.assertTrue(self.check())
        after = list(
            FunctionPermission.objects.filter(pk=self.permission.pk).values_list(
                "view_permission", "create_permission", "edit_permission", "delete_permission",
                "confirm_permission", "publish_permission", "manage_permission",
            )
        )
        self.assertEqual(after, before)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class StaffAuthenticationTests(TestCase):
    login_identifier = "PA-LOGINTEST001"
    password = "Correct-Project-A-Password-5"
    source_address = "192.0.2.45"

    def setUp(self):
        from django.test import RequestFactory
        from django.contrib.sessions.backends.db import SessionStore

        self.request_factory = RequestFactory()
        self.session_store = SessionStore
        self.role = PermissionRole.objects.create(
            role_name="ログインテスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.user = SystemUser.objects.create_user(
            login_identifier=self.login_identifier,
            password=self.password,
            full_name="架空のログインテスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )

    def make_request(self, source_address=None, session_key=None):
        request = self.request_factory.post(
            "/login/",
            REMOTE_ADDR=source_address or self.source_address,
        )
        request.session = self.session_store(session_key=session_key)
        from .services.session_authentication import AnonymousStaffUser

        request.user = AnonymousStaffUser()
        return request

    def attempt(self, login_identifier=None, password=None, source_address=None):
        from .services.login_attempts import login_staff

        request = self.make_request(source_address=source_address)
        result = login_staff(
            request,
            self.login_identifier if login_identifier is None else login_identifier,
            self.password if password is None else password,
        )
        return result, request

    def test_valid_staff_login_uses_django_auth_session_and_logs_no_success_event(self):
        from .services.login_attempts import LoginResult

        result, request = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        self.assertTrue(request.user.is_authenticated)
        self.assertEqual(request.session["_auth_user_id"], str(self.user.pk))
        self.assertEqual(request.session["_auth_user_backend"], "core.services.staff_authentication.StaffAuthenticationBackend")
        self.assertEqual(request.session.get_expiry_age(), 1800)
        self.assertEqual(SystemLog.objects.count(), 0)

    def test_logout_uses_django_logout_and_clears_the_database_session(self):
        from .services.login_attempts import LoginResult
        from .services.session_authentication import logout_staff

        result, request = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        session_key = request.session.session_key
        logout_staff(request)
        self.assertFalse(request.user.is_authenticated)
        self.assertFalse(request.session.session_key)
        self.assertFalse(self.session_store(session_key=session_key).exists(session_key))

    def test_temporary_credential_is_distinguished_without_issuing_a_session(self):
        from .services.login_attempts import LoginResult

        self.user.credential_status = SystemUser.CredentialStatus.TEMPORARY
        self.user.temporary_expires_at = django_timezone.now() + timedelta(days=1)
        self.user.save(update_fields=("credential_status", "temporary_expires_at"))
        result, request = self.attempt()
        self.assertEqual(result, LoginResult.TEMPORARY_PASSWORD_CHANGE_REQUIRED)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)
        self.assertEqual(SystemLog.objects.count(), 0)

    def test_expired_temporary_credential_is_rejected(self):
        from .services.login_attempts import LoginResult

        self.user.credential_status = SystemUser.CredentialStatus.TEMPORARY
        self.user.temporary_expires_at = django_timezone.now() - timedelta(seconds=1)
        self.user.save(update_fields=("credential_status", "temporary_expires_at"))
        result, request = self.attempt()
        self.assertEqual(result, LoginResult.INVALID_CREDENTIALS)
        self.assertFalse(request.user.is_authenticated)

    def test_disabled_family_and_non_regular_credentials_are_rejected(self):
        from .services.login_attempts import LoginResult

        rejected_states = (
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.DISABLED, SystemUser.CredentialStatus.REGULAR),
            (SystemUser.AccountType.FAMILY, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.REGULAR),
            (SystemUser.AccountType.PERSON, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.REGULAR),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.NOT_ISSUED),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.PREPARING),
            (SystemUser.AccountType.STAFF, SystemUser.AccountStatus.ENABLED, SystemUser.CredentialStatus.REVOKED),
        )
        for account_type, account_status, credential_status in rejected_states:
            with self.subTest(account_type=account_type, account_status=account_status, credential_status=credential_status):
                LoginAttemptState.objects.all().delete()
                SystemUser.objects.filter(pk=self.user.pk).update(
                    account_type=account_type,
                    account_status=account_status,
                    credential_status=credential_status,
                    temporary_expires_at=None,
                )
                result, request = self.attempt()
                self.assertEqual(result, LoginResult.INVALID_CREDENTIALS)
                self.assertFalse(request.user.is_authenticated)
                SystemUser.objects.filter(pk=self.user.pk).update(
                    account_type=SystemUser.AccountType.STAFF,
                    account_status=SystemUser.AccountStatus.ENABLED,
                    credential_status=SystemUser.CredentialStatus.REGULAR,
                )

    def test_disabled_or_non_staff_role_is_rejected(self):
        from .services.login_attempts import LoginResult

        for group, status in (
            (PermissionRole.AccountGroup.STAFF, PermissionRole.Status.DISABLED),
            (PermissionRole.AccountGroup.FAMILY_AND_PERSON, PermissionRole.Status.ENABLED),
        ):
            with self.subTest(group=group, status=status):
                if group == PermissionRole.AccountGroup.FAMILY_AND_PERSON:
                    family_role = PermissionRole.objects.create(
                        role_name="家族・本人", target_account_group=group, status=status,
                    )
                    SystemUser.objects.filter(pk=self.user.pk).update(permission_role=family_role)
                else:
                    PermissionRole.objects.filter(pk=self.role.pk).update(status=status)
                result, request = self.attempt()
                self.assertEqual(result, LoginResult.INVALID_CREDENTIALS)
                self.assertFalse(request.user.is_authenticated)
                SystemUser.objects.filter(pk=self.user.pk).update(permission_role=self.role)
                PermissionRole.objects.filter(pk=self.role.pk).update(status=PermissionRole.Status.ENABLED)

    def test_wrong_password_and_unknown_identifier_have_the_same_result(self):
        from .services.login_attempts import LoginResult

        wrong_password_result, _ = self.attempt(password="incorrect")
        unknown_id_result, _ = self.attempt(
            login_identifier="PA-UNKNOWN0001",
            password="incorrect",
        )
        self.assertEqual(wrong_password_result, LoginResult.INVALID_CREDENTIALS)
        self.assertEqual(unknown_id_result, LoginResult.INVALID_CREDENTIALS)

    def test_remote_address_is_used_and_forwarded_headers_are_ignored(self):
        from .services.login_attempts import _target_digests

        direct = self.request_factory.post("/login/", REMOTE_ADDR=self.source_address)
        forwarded = self.request_factory.post(
            "/login/",
            REMOTE_ADDR=self.source_address,
            HTTP_X_FORWARDED_FOR="203.0.113.99",
        )
        self.assertEqual(
            _target_digests(direct, self.login_identifier),
            _target_digests(forwarded, self.login_identifier),
        )

    def test_successful_login_resets_consecutive_identifier_failures(self):
        from .services.login_attempts import LoginResult, _target_digests

        self.attempt(password="wrong")
        self.attempt(password="wrong")
        id_type, id_digest = _target_digests(self.make_request(), self.login_identifier)[0]
        state = LoginAttemptState.objects.get(target_type=id_type, target_digest=id_digest)
        self.assertEqual(state.failure_count, 2)
        self.assertEqual(self.attempt()[0], LoginResult.AUTHENTICATED)
        state.refresh_from_db()
        self.assertEqual(state.failure_count, 0)
        self.assertIsNone(state.window_started_at)

    def test_password_change_between_verification_and_session_creation_is_rejected(self):
        from .services.login_attempts import LoginResult, _current_staff_user_locked, login_staff

        original_loader = _current_staff_user_locked

        def change_password_after_initial_verification(user_id, now):
            current = original_loader(user_id, now)
            current.set_password("Changed-During-Login-9")
            current.save(update_fields=("password",))
            return current

        request = self.make_request()
        with patch(
            "core.services.login_attempts._current_staff_user_locked",
            side_effect=change_password_after_initial_verification,
        ):
            result = login_staff(request, self.login_identifier, self.password)
        self.assertEqual(result, LoginResult.INVALID_CREDENTIALS)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)

    def test_identifier_failure_limit_blocks_at_fifth_attempt_without_extension(self):
        from .services.login_attempts import BLOCK_DURATION, LoginResult, _target_digests, login_staff

        fixed_now = datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc)
        with patch("django.utils.timezone.now", return_value=fixed_now):
            results = [self.attempt(password="wrong")[0] for _ in range(4)]
            self.assertEqual(results, [LoginResult.INVALID_CREDENTIALS] * 4)
            self.assertEqual(self.attempt(password="wrong")[0], LoginResult.RATE_LIMITED)

            id_type, id_digest = _target_digests(self.make_request(), self.login_identifier)[0]
            state = LoginAttemptState.objects.get(target_type=id_type, target_digest=id_digest)
            original_block = state.blocked_until
            original_log_count = SystemLog.objects.count()
            self.assertEqual(original_block, fixed_now + BLOCK_DURATION)
            self.assertEqual(login_staff(self.make_request(), self.login_identifier, "wrong"), LoginResult.RATE_LIMITED)
            state.refresh_from_db()
            self.assertEqual(state.blocked_until, original_block)
            self.assertEqual(SystemLog.objects.count(), original_log_count)

        with patch("django.utils.timezone.now", return_value=fixed_now + BLOCK_DURATION + timedelta(seconds=1)):
            self.assertEqual(self.attempt(password="wrong")[0], LoginResult.INVALID_CREDENTIALS)
            state.refresh_from_db()
            self.assertEqual(state.failure_count, 1)
            self.assertIsNone(state.blocked_until)

    def test_source_limit_uses_rolling_five_minutes_and_releases(self):
        from .services.login_attempts import BLOCK_DURATION, LoginResult, SOURCE_WINDOW, _target_digests

        fixed_now = django_timezone.now()
        targets = _target_digests(self.make_request(), self.login_identifier)
        source_type, source_digest = targets[1]
        timestamps = [
            (fixed_now - timedelta(seconds=140 + i * 5)).isoformat()
            for i in range(29)
        ]
        LoginAttemptState.objects.create(
            target_type=source_type,
            target_digest=source_digest,
            failure_timestamps=timestamps,
        )
        with patch("django.utils.timezone.now", return_value=fixed_now):
            self.assertEqual(self.attempt(login_identifier="PA-UNKNOWN0001", password="wrong")[0], LoginResult.RATE_LIMITED)
        state = LoginAttemptState.objects.get(target_type=source_type, target_digest=source_digest)
        self.assertEqual(len(state.failure_timestamps), 30)
        self.assertEqual(state.blocked_until, fixed_now + BLOCK_DURATION)

        with patch("django.utils.timezone.now", return_value=fixed_now + BLOCK_DURATION + timedelta(seconds=1)):
            self.assertEqual(self.attempt(login_identifier="PA-UNKNOWN0002", password="wrong")[0], LoginResult.INVALID_CREDENTIALS)
        state.refresh_from_db()
        self.assertIsNone(state.blocked_until)
        self.assertEqual(len(state.failure_timestamps), 1)

    def test_different_identifiers_share_the_source_limit(self):
        from .services.login_attempts import LoginResult

        for index in range(29):
            result, _ = self.attempt(
                login_identifier=f"PA-UNKNOWN{index:04d}",
                password="wrong",
            )
            self.assertEqual(result, LoginResult.INVALID_CREDENTIALS)
        result, _ = self.attempt(login_identifier="PA-UNKNOWN0029", password="wrong")
        self.assertEqual(result, LoginResult.RATE_LIMITED)

    def test_rate_limit_state_and_logs_do_not_store_raw_identifiers_passwords_or_ip(self):
        import json
        from .services.login_attempts import _target_digests

        self.attempt(password="Never-Store-This-Password")
        state_values = list(LoginAttemptState.objects.values_list("target_digest", "failure_timestamps"))
        self.assertTrue(all(len(digest) == 64 and digest not in {self.login_identifier, self.source_address} for digest, _ in state_values))
        serialized = json.dumps(
            list(SystemLog.objects.values_list("event_details", "related_info", "error_info")),
            ensure_ascii=False,
        )
        for secret in (self.login_identifier, "Never-Store-This-Password", self.source_address):
            self.assertNotIn(secret, serialized)

    def test_system_log_failure_rolls_back_attempt_state_and_denies_authentication(self):
        from .services.login_attempts import LoginResult

        with patch.object(SystemLog.objects, "create", side_effect=RuntimeError("log unavailable")):
            result, request = self.attempt(password="wrong")
        self.assertEqual(result, LoginResult.TECHNICAL_FAILURE)
        self.assertFalse(request.user.is_authenticated)
        self.assertEqual(LoginAttemptState.objects.count(), 0)

    def test_session_storage_failure_cannot_leave_an_authenticated_request(self):
        from django.db import DatabaseError
        from .services.login_attempts import LoginResult, login_staff

        request = self.make_request()
        with patch.object(request.session, "save", side_effect=DatabaseError("session storage unavailable")):
            result = login_staff(request, self.login_identifier, self.password)
        self.assertEqual(result, LoginResult.TECHNICAL_FAILURE)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)

    def test_database_failure_before_authentication_fails_closed(self):
        from django.db import DatabaseError
        from .services.login_attempts import LoginResult

        with patch.object(LoginAttemptState.objects, "filter", side_effect=DatabaseError("database unavailable")):
            result, request = self.attempt()
        self.assertEqual(result, LoginResult.TECHNICAL_FAILURE)
        self.assertFalse(request.user.is_authenticated)

    def test_session_store_database_failure_is_anonymous(self):
        from django.db import DatabaseError
        from .services.session_authentication import StaffSessionMiddleware

        request = self.make_request()
        with patch.object(request.session, "load", side_effect=DatabaseError("session database unavailable")):
            StaffSessionMiddleware(lambda req: HttpResponse())(request)
        self.assertFalse(request.user.is_authenticated)

    def test_session_rechecks_current_account_and_role_on_each_request(self):
        from .services.login_attempts import LoginResult
        from .services.session_authentication import StaffSessionMiddleware

        result, login_request = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        session_key = login_request.session.session_key

        def load_request():
            request = self.make_request(session_key=session_key)
            StaffSessionMiddleware(lambda req: HttpResponse())(request)
            return request

        self.assertTrue(load_request().user.is_authenticated)
        SystemUser.objects.filter(pk=self.user.pk).update(account_status=SystemUser.AccountStatus.DISABLED)
        disabled_request = load_request()
        self.assertFalse(disabled_request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", disabled_request.session)

        SystemUser.objects.filter(pk=self.user.pk).update(account_status=SystemUser.AccountStatus.ENABLED)
        result, second_login = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        second_key = second_login.session.session_key
        PermissionRole.objects.filter(pk=self.role.pk).update(status=PermissionRole.Status.DISABLED)
        role_request = self.make_request(session_key=second_key)
        StaffSessionMiddleware(lambda req: HttpResponse())(role_request)
        self.assertFalse(role_request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", role_request.session)

    def test_session_hash_change_invalidates_next_request(self):
        from .services.login_attempts import LoginResult
        from .services.session_authentication import StaffSessionMiddleware

        result, login_request = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        session_key = login_request.session.session_key
        self.user.set_password("Changed-Password-7")
        self.user.save(update_fields=("password",))
        request = self.make_request(session_key=session_key)
        StaffSessionMiddleware(lambda req: HttpResponse())(request)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)

    def test_idle_session_is_not_extended_unless_valid_operation_refreshes_it(self):
        from django.contrib.sessions.models import Session
        from .services.login_attempts import LoginResult
        from .services.session_authentication import StaffSessionMiddleware, refresh_staff_session

        result, login_request = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        session_key = login_request.session.session_key
        stored_expiry = Session.objects.get(session_key=session_key).expire_date
        request = self.make_request(session_key=session_key)
        StaffSessionMiddleware(lambda req: HttpResponse())(request)
        self.assertTrue(request.user.is_authenticated)
        self.assertFalse(request.session.modified)
        self.assertEqual(Session.objects.get(session_key=session_key).expire_date, stored_expiry)

        self.assertFalse(
            refresh_staff_session(
                request,
                "HEALTH_RECORD",
                "view",
                business_operation_allowed=False,
            )
        )
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="HEALTH_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.DENY,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        self.assertTrue(
            refresh_staff_session(
                request,
                "HEALTH_RECORD",
                "view",
                business_operation_allowed=True,
            )
        )
        self.assertTrue(request.session.modified)
        self.assertEqual(request.session.get_expiry_age(), 1800)

    def test_database_session_expired_after_thirty_minutes_is_anonymous(self):
        from django.contrib.sessions.models import Session
        from .services.login_attempts import LoginResult
        from .services.session_authentication import StaffSessionMiddleware

        result, login_request = self.attempt()
        self.assertEqual(result, LoginResult.AUTHENTICATED)
        session_key = login_request.session.session_key
        Session.objects.filter(session_key=session_key).update(
            expire_date=django_timezone.now() - timedelta(seconds=1)
        )
        request = self.make_request(session_key=session_key)
        StaffSessionMiddleware(lambda req: HttpResponse())(request)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)

    def test_staff_valid_screen_activity_renews_idle_expiry_and_permission_denial_does_not(self):
        from django.contrib.sessions.models import Session
        from django.test import Client

        now = django_timezone.now()
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="NOTEBOOK_MANAGE",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.DENY,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        client = Client()
        with patch("django.utils.timezone.now", return_value=now):
            self.assertEqual(client.post("/staff/login/", {
                "login_identifier": self.login_identifier,
                "password": self.password,
            }).status_code, 302)
        session_key = client.session.session_key

        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=20)):
            response = client.get("/staff/notebooks/")
        self.assertEqual(response.status_code, 200)
        expected_expiry = now + timedelta(minutes=50)
        self.assertEqual(Session.objects.get(session_key=session_key).expire_date, expected_expiry)

        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=31)):
            response = client.get("/staff/notebooks/")
        self.assertEqual(response.status_code, 200)
        expected_expiry = now + timedelta(minutes=61)
        self.assertEqual(Session.objects.get(session_key=session_key).expire_date, expected_expiry)

        with patch("django.utils.timezone.now", return_value=expected_expiry):
            expired = client.get("/staff/")
        self.assertEqual(expired.status_code, 302)
        self.assertNotIn("_auth_user_id", client.session)

        denied_client = Client()
        FunctionPermission.objects.filter(
            permission_role=self.role,
            business_function="NOTEBOOK_MANAGE",
        ).update(view_permission=FunctionPermission.PermissionValue.DENY)
        with patch("django.utils.timezone.now", return_value=now + timedelta(hours=1)):
            self.assertEqual(denied_client.post("/staff/login/", {
                "login_identifier": self.login_identifier,
                "password": self.password,
            }).status_code, 302)
        denied_key = denied_client.session.session_key
        before = Session.objects.get(session_key=denied_key).expire_date
        with patch("django.utils.timezone.now", return_value=now + timedelta(hours=1, minutes=10)):
            denied = denied_client.get("/staff/notebooks/")
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(Session.objects.get(session_key=denied_key).expire_date, before)

        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="STAFF_ACCOUNT",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.DENY,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        invalid_client = Client()
        with patch("django.utils.timezone.now", return_value=now + timedelta(hours=2)):
            self.assertEqual(invalid_client.post("/staff/login/", {
                "login_identifier": self.login_identifier,
                "password": self.password,
            }).status_code, 302)
        invalid_key = invalid_client.session.session_key
        before_invalid_post = Session.objects.get(session_key=invalid_key).expire_date
        with patch("django.utils.timezone.now", return_value=now + timedelta(hours=2, minutes=10)):
            invalid_post = invalid_client.post(f"/staff/accounts/{self.user.pk}/", {"action": "save_basic"})
        self.assertEqual(invalid_post.status_code, 200)
        self.assertEqual(Session.objects.get(session_key=invalid_key).expire_date, before_invalid_post)

    def test_t6_01_locked_attempt_state_read_failure_denies_login(self):
        from django.db import DatabaseError
        from django.db.models.query import QuerySet
        from .services.login_attempts import LoginResult, login_staff

        original_get = QuerySet.get
        locked_reads = []

        def fail_locked_attempt_state_read(queryset, *args, **kwargs):
            if queryset.model is LoginAttemptState and queryset.query.select_for_update:
                locked_reads.append(queryset.model)
                raise DatabaseError("locked attempt-state read failed")
            return original_get(queryset, *args, **kwargs)

        request = self.make_request()
        with patch.object(QuerySet, "get", new=fail_locked_attempt_state_read):
            result = login_staff(request, self.login_identifier, self.password)

        self.assertEqual(locked_reads, [LoginAttemptState])
        self.assertEqual(result, LoginResult.TECHNICAL_FAILURE)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)
        self.assertEqual(LoginAttemptState.objects.count(), 0)

    def test_t6_02_attempt_state_update_failure_denies_login_and_rolls_back(self):
        from django.db import DatabaseError
        from .services.login_attempts import LoginResult, _target_digests, login_staff

        id_type, id_digest = _target_digests(
            self.make_request(),
            self.login_identifier,
        )[0]
        original_window_start = django_timezone.now() - timedelta(minutes=1)
        state = LoginAttemptState.objects.create(
            target_type=id_type,
            target_digest=id_digest,
            failure_count=2,
            window_started_at=original_window_start,
        )
        original_save = LoginAttemptState.save
        failed_updates = []

        def fail_attempt_state_update(instance, *args, **kwargs):
            if kwargs.get("update_fields"):
                failed_updates.append(instance.pk)
                raise DatabaseError("attempt-state update failed")
            return original_save(instance, *args, **kwargs)

        request = self.make_request()
        with patch.object(LoginAttemptState, "save", new=fail_attempt_state_update):
            result = login_staff(request, self.login_identifier, self.password)

        self.assertEqual(failed_updates, [state.pk])
        self.assertEqual(result, LoginResult.TECHNICAL_FAILURE)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)
        self.assertEqual(LoginAttemptState.objects.count(), 1)
        state.refresh_from_db()
        self.assertEqual(state.failure_count, 2)
        self.assertEqual(state.window_started_at, original_window_start)

    def test_t6_03_source_window_excludes_exact_and_older_five_minute_boundary(self):
        from .services.login_attempts import SOURCE_WINDOW, _source_timestamps

        fixed_now = django_timezone.make_aware(datetime(2026, 11, 5, 12, 0, 0))
        cutoff = fixed_now - SOURCE_WINDOW
        cases = (
            ("just before five minutes", cutoff + timedelta(microseconds=1), True),
            ("exactly five minutes", cutoff, False),
            ("just after five minutes", cutoff - timedelta(microseconds=1), False),
        )

        for label, failure_time, expected_in_window in cases:
            with self.subTest(boundary=label):
                state = LoginAttemptState(
                    failure_timestamps=[failure_time.isoformat()],
                )
                retained = _source_timestamps(state, fixed_now)
                self.assertEqual(retained, [failure_time] if expected_in_window else [])

    def test_t6_04_source_timestamps_trim_oldest_entries_to_thirty(self):
        from .services.login_attempts import MAX_SOURCE_FAILURE_TIMESTAMPS, SOURCE_WINDOW, _source_timestamps

        fixed_now = django_timezone.make_aware(datetime(2026, 11, 5, 12, 0, 0))
        recent_times = [fixed_now - timedelta(seconds=age) for age in range(35)]
        expired_times = [
            fixed_now - SOURCE_WINDOW - timedelta(seconds=1),
            fixed_now - SOURCE_WINDOW - timedelta(seconds=30),
        ]
        state = LoginAttemptState(
            failure_timestamps=[
                timestamp.isoformat()
                for timestamp in (*recent_times, *expired_times)
            ],
        )

        retained = _source_timestamps(state, fixed_now)

        expected = sorted(recent_times)[-MAX_SOURCE_FAILURE_TIMESTAMPS:]
        self.assertEqual(len(retained), 30)
        self.assertEqual(retained, expected)
        self.assertEqual(retained[0], fixed_now - timedelta(seconds=29))
        self.assertEqual(retained[-1], fixed_now)

    def test_login_attempt_state_schema_and_unique_target_constraint(self):
        from django.db import IntegrityError
        from django.db.models import BigAutoField

        self.assertIsInstance(LoginAttemptState._meta.pk, BigAutoField)
        self.assertEqual(
            {field.name for field in LoginAttemptState._meta.fields},
            {
                "id", "target_type", "target_digest", "failure_count",
                "window_started_at", "blocked_until", "updated_at", "failure_timestamps",
            },
        )
        digest = "a" * 64
        LoginAttemptState.objects.create(
            target_type=LoginAttemptState.TargetType.LOGIN_ID,
            target_digest=digest,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            LoginAttemptState.objects.create(
                target_type=LoginAttemptState.TargetType.LOGIN_ID,
                target_digest=digest,
            )


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL row locks are required")
class LoginAttemptConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        from django.test import RequestFactory
        from django.contrib.sessions.backends.db import SessionStore

        self.factory = RequestFactory()
        self.session_store = SessionStore
        self.role = PermissionRole.objects.create(
            role_name="並列ログイン試験ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.user = SystemUser.objects.create_user(
            login_identifier="PA-CONCURTEST01",
            password="Concurrent-Valid-Password-8",
            full_name="架空の並列試験職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )

    def _run_threads(self, count, login_identifiers, source_address):
        from .services.login_attempts import login_staff

        barrier = threading.Barrier(count)
        outcomes = []
        result_lock = threading.Lock()

        def run(index):
            close_old_connections()
            request = self.factory.post("/login/", REMOTE_ADDR=source_address)
            request.session = self.session_store()
            from .services.session_authentication import AnonymousStaffUser

            request.user = AnonymousStaffUser()
            try:
                barrier.wait(timeout=10)
                outcome = login_staff(request, login_identifiers[index], "wrong-password")
                with result_lock:
                    outcomes.append(outcome)
            finally:
                close_old_connections()

        threads = [
            threading.Thread(target=run, args=(index,), name=f"login-attempt-{index}")
            for index in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(len(outcomes), count)
        return outcomes

    def test_concurrent_failures_on_one_identifier_stop_at_five(self):
        from .services.login_attempts import LoginResult, _target_digests

        outcomes = self._run_threads(
            5,
            [self.user.login_identifier] * 5,
            "192.0.2.60",
        )
        id_type, id_digest = _target_digests(
            self.factory.post("/login/", REMOTE_ADDR="192.0.2.60"),
            self.user.login_identifier,
        )[0]
        state = LoginAttemptState.objects.get(target_type=id_type, target_digest=id_digest)
        self.assertEqual(state.failure_count, 5)
        self.assertIsNotNone(state.blocked_until)
        self.assertEqual(outcomes.count(LoginResult.INVALID_CREDENTIALS), 4)
        self.assertEqual(outcomes.count(LoginResult.RATE_LIMITED), 1)

    def test_concurrent_distinct_identifiers_share_one_source_limit(self):
        from .services.login_attempts import LoginResult, SOURCE_WINDOW, _target_digests

        source_address = "192.0.2.61"
        request = self.factory.post("/login/", REMOTE_ADDR=source_address)
        source_type, source_digest = _target_digests(request, "seed-id")[1]
        now = django_timezone.now()
        LoginAttemptState.objects.create(
            target_type=source_type,
            target_digest=source_digest,
            failure_timestamps=[
                (now - timedelta(seconds=index + 1)).isoformat()
                for index in range(25)
            ],
        )
        identifiers = [f"PA-UNKNOWN{index:04d}" for index in range(8)]
        outcomes = self._run_threads(8, identifiers, source_address)
        state = LoginAttemptState.objects.get(target_type=source_type, target_digest=source_digest)
        self.assertEqual(len(state.failure_timestamps), 30)
        self.assertIsNotNone(state.blocked_until)
        self.assertEqual(outcomes.count(LoginResult.INVALID_CREDENTIALS), 4)
        self.assertEqual(outcomes.count(LoginResult.RATE_LIMITED), 4)


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_HOST="smtp.test.invalid",
    EMAIL_PORT=587,
    EMAIL_USE_TLS=True,
    DEFAULT_FROM_EMAIL="no-reply@example.test",
    PROJECT_A_LOGIN_URL="https://example.test/login",
    PROJECT_A_SUPPORT_CONTACT="support@example.test",
)
class CredentialIssuanceTests(TestCase):
    def setUp(self):
        from django.core import mail

        self.mail = mail
        self.manager_role = PermissionRole.objects.create(
            role_name="認証テスト管理者ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.manager = SystemUser.objects.create_user(
            login_identifier="PA-CREDMGR00001",
            password="Manager-Password-For-Test",
            permission_role=self.manager_role,
            full_name="架空の管理担当",
            email="manager@example.test",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=self.manager_role,
            business_function="STAFF_ACCOUNT",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )
        self.target_role = PermissionRole.objects.create(
            role_name="認証対象職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.target = SystemUser.objects.create_user(
            login_identifier="PA-CREDTARG0001",
            permission_role=self.target_role,
            full_name="架空の対象職員",
            email="staff@example.test",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
        )
        self.request = SimpleNamespace(user=self.manager)
        from .services.credential_issuance import VerificationEvidence

        self.evidence = VerificationEvidence(
            verification_method="施設職員情報との照合",
            verification_result="一致",
            recipient_category="本人",
            recipient_authority_result="確認済み",
            identity_confirmation_reference="ID-CHECK-001",
            maintenance_record_reference="MAINT-001",
            facility_approval_reference="APPROVAL-001",
            operator_reference="TEST-OPERATOR",
            reason="隔離テスト用",
        )

    def test_password_generator_uses_sixteen_cryptographically_selected_safe_characters(self):
        from .services.credential_issuance import PASSWORD_ALPHABET, _new_temporary_password

        value = _new_temporary_password()
        self.assertEqual(len(value), 16)
        self.assertTrue(set(value) <= set(PASSWORD_ALPHABET))
        self.assertFalse(set(value) & set("0O1Il"))

    def test_staff_initial_issue_sends_once_then_activates_and_correlates_audit(self):
        from .services.credential_issuance import issue_staff_credentials

        result = issue_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(result["credential_status"], SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertAlmostEqual(
            (self.target.temporary_expires_at - self.target.updated_at).total_seconds(),
            timedelta(hours=168).total_seconds(),
            delta=5,
        )
        self.assertEqual(len(self.mail.outbox), 1)
        message = self.mail.outbox[0].body
        self.assertIn("https://example.test/login", message)
        self.assertIn(self.target.login_identifier, message)
        password = re.search(r"一時パスワード: ([A-Za-z0-9]+)", message).group(1)
        self.assertEqual(len(password), 16)
        self.assertTrue(self.target.check_password(password))
        histories = OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(self.target.pk)).order_by("id")
        self.assertEqual(histories.count(), 2)
        self.assertEqual(histories[0].actor_type, OperationHistory.ActorType.SYSTEM_USER)
        self.assertEqual(histories[0].actor_id, self.manager.pk)
        self.assertEqual(histories[1].actor_type, OperationHistory.ActorType.SYSTEM)
        self.assertIsNone(histories[1].actor_id)
        for row in histories:
            self.assertEqual(row.change_details["issuance_id"], str(result["issuance_id"]))
        logs = list(SystemLog.objects.all())
        self.assertEqual(len(logs), 2)
        self.assertTrue(all(log.related_info["issuance_id"] == str(result["issuance_id"]) for log in logs))
        serialized = json.dumps([row.change_details for row in histories] + [log.related_info for log in logs], ensure_ascii=False)
        self.assertNotIn(password, serialized)
        self.assertNotIn("example.test/login", serialized)

    def test_smtp_timeout_revokes_prepared_password_and_does_not_resend(self):
        from .services.credential_issuance import CredentialOperationError, issue_staff_credentials

        with patch("core.services.credential_issuance.send_mail", side_effect=TimeoutError):
            with self.assertRaises(CredentialOperationError):
                issue_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.REVOKED)
        self.assertFalse(self.target.has_usable_password())
        self.assertIsNone(self.target.temporary_expires_at)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).count(), 1)
        self.assertEqual(self.mail.outbox, [])

    def test_prepare_log_failure_rolls_back_before_any_smtp_send(self):
        from .services.credential_issuance import CredentialOperationError, issue_staff_credentials

        with patch("core.services.credential_issuance._write_log", side_effect=RuntimeError("log failure")):
            with self.assertRaises(CredentialOperationError):
                issue_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertFalse(self.target.has_usable_password())
        self.assertIsNone(self.target.issuance_id)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(self.mail.outbox, [])

    def test_reissue_replaces_password_and_existing_session_hash(self):
        from .services.credential_issuance import issue_staff_credentials

        self.target.set_password("Old-Temporary-Password")
        self.target.credential_status = SystemUser.CredentialStatus.REGULAR
        self.target.save(update_fields=("password", "credential_status"))
        result = issue_staff_credentials(self.request, self.target.pk, self.evidence, reissue=True)
        self.target.refresh_from_db()
        self.assertFalse(self.target.check_password("Old-Temporary-Password"))
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(result["issuance_id"], self.target.issuance_id)
        self.assertEqual(len(self.mail.outbox), 1)

    def test_emergency_revoke_is_atomic_and_does_not_disable_business_account(self):
        from .services.credential_issuance import revoke_staff_credentials

        self.target.set_password("Existing-Password")
        self.target.credential_status = SystemUser.CredentialStatus.REGULAR
        self.target.save(update_fields=("password", "credential_status"))
        result = revoke_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(result["credential_status"], SystemUser.CredentialStatus.REVOKED)
        self.assertEqual(self.target.account_status, SystemUser.AccountStatus.ENABLED)
        self.assertFalse(self.target.has_usable_password())
        history = OperationHistory.objects.get()
        self.assertEqual(history.actor_id, self.manager.pk)
        self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM_USER)

    def _create_initial_setup(self):
        # Initial setup requires a genuinely pristine isolated database.
        SystemUser.objects.all().delete()
        FunctionPermission.objects.all().delete()
        PermissionRole.objects.all().delete()
        call_command(
            "initialize_facility",
            admin_name="架空の初回管理者",
            admin_name_kana="",
            admin_email="initial@example.test",
            stdout=StringIO(),
            stderr=StringIO(),
        )

    def test_initial_admin_issue_uses_system_audit_exception_and_tracks_operator_refs(self):
        from .services.credential_issuance import issue_initial_admin_credentials

        self._create_initial_setup()
        result = issue_initial_admin_credentials(self.evidence)
        admin = SystemUser.objects.get(full_name="架空の初回管理者")
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        histories = OperationHistory.objects.filter(
            target_entity="No.1",
            target_record_id=str(admin.pk),
            change_details__action__startswith="initial_admin_issue",
        ).order_by("id")
        self.assertGreaterEqual(histories.count(), 2)
        for row in histories:
            self.assertEqual(row.actor_type, OperationHistory.ActorType.SYSTEM)
            self.assertIsNone(row.actor_id)
            self.assertEqual(row.change_details["issuance_id"], str(result["issuance_id"]))
            self.assertEqual(row.change_details["operator_reference"], "TEST-OPERATOR")
            self.assertEqual(row.change_details["facility_approval_reference"], "APPROVAL-001")
            self.assertEqual(row.change_details["identity_confirmation_reference"], "ID-CHECK-001")

    def test_initial_admin_management_command_uses_os_identity_and_requires_confirmations(self):
        self._create_initial_setup()
        with patch(
            "core.management.commands.issue_initial_admin_credentials._windows_process_identity",
            return_value="PROJECT-A\\maintenance-test",
        ):
            call_command(
                "issue_initial_admin_credentials",
                verification_method="施設の職員情報との照合",
                verification_result="一致",
                recipient_authority_result="確認済み",
                maintenance_record_reference="MAINT-CMD-001",
                facility_approval_reference="APPROVAL-CMD-001",
                identity_confirmation_reference="ID-CHECK-CMD-001",
                reason="管理コマンド隔離テスト",
                stdout=StringIO(),
                stderr=StringIO(),
            )
        admin = SystemUser.objects.get(full_name="架空の初回管理者")
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        rows = OperationHistory.objects.filter(
            target_entity="No.1",
            target_record_id=str(admin.pk),
            change_details__action__startswith="initial_admin_issue",
        )
        self.assertEqual(rows.count(), 2)
        self.assertTrue(all(row.change_details["operator_reference"] == "PROJECT-A\\maintenance-test" for row in rows))
        self.assertTrue(all(row.change_details["identity_confirmation_reference"] == "ID-CHECK-CMD-001" for row in rows))

    def test_initial_recovery_requires_confirmed_references_and_revoke_then_reissue(self):
        from .services.credential_issuance import (
            CredentialOperationError,
            VerificationEvidence,
            issue_initial_admin_credentials,
            revoke_initial_admin_credentials,
        )

        self._create_initial_setup()
        issue_initial_admin_credentials(self.evidence)
        with self.assertRaises(CredentialOperationError):
            revoke_initial_admin_credentials(VerificationEvidence("", "一致", "本人", "確認済み", "", "", "", "", ""))
        revoke_initial_admin_credentials(self.evidence)
        admin = SystemUser.objects.get(full_name="架空の初回管理者")
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.REVOKED)
        self.assertFalse(admin.has_usable_password())
        result = issue_initial_admin_credentials(self.evidence, reissue=True)
        admin.refresh_from_db()
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertNotEqual(admin.issuance_id, None)
        self.assertEqual(result["issuance_id"], admin.issuance_id)
        initial_recovery_rows = OperationHistory.objects.filter(
            target_entity="No.1",
            target_record_id=str(admin.pk),
            change_details__action__in=("initial_admin_manual_revoke", "initial_admin_reissue_prepare", "initial_admin_reissue_smtp_accepted"),
        )
        self.assertTrue(all(row.actor_type == OperationHistory.ActorType.SYSTEM and row.actor_id is None for row in initial_recovery_rows))

    def test_initial_recovery_is_rejected_after_regular_credential_history_even_if_now_revoked(self):
        from .services.credential_issuance import CredentialOperationError, initial_admin_status

        self._create_initial_setup()
        admin = SystemUser.objects.get(full_name="架空の初回管理者")
        admin.credential_status = SystemUser.CredentialStatus.REVOKED
        admin.save(update_fields=("credential_status",))
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id=str(admin.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM,
            actor=None,
            operated_at=django_timezone.now(),
            change_details={"action": "password_changed", "before": {"credential_status": "一時認証可能"}, "after": {"credential_status": "通常認証可能"}},
        )
        with self.assertRaises(CredentialOperationError):
            initial_admin_status()

    def test_initial_recovery_is_rejected_when_credential_history_is_incomplete(self):
        from .services.credential_issuance import CredentialOperationError, initial_admin_status

        self._create_initial_setup()
        admin = SystemUser.objects.get(full_name="架空の初回管理者")
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id=str(admin.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM,
            actor=None,
            operated_at=django_timezone.now(),
            change_details={"action": "unknown_credential_change"},
        )
        with self.assertRaises(CredentialOperationError):
            initial_admin_status()

    def test_initial_recovery_is_not_available_when_other_staff_accounts_exist(self):
        from .services.credential_issuance import CredentialOperationError, initial_admin_status

        self._create_initial_setup()
        extra_role = PermissionRole.objects.create(
            role_name="追加された架空ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        SystemUser.objects.create_user(
            login_identifier="PA-CREDTARG0001",
            permission_role=extra_role,
            full_name="架空の追加職員",
            email="extra@example.test",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
        )
        with self.assertRaises(CredentialOperationError):
            initial_admin_status()

    def test_history_failure_prevents_credential_state_change(self):
        from .services.credential_issuance import CredentialOperationError, revoke_staff_credentials

        self.target.set_password("Existing-Password")
        self.target.credential_status = SystemUser.CredentialStatus.REGULAR
        self.target.save(update_fields=("password", "credential_status"))
        with patch("core.services.credential_issuance._write_history", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                revoke_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertTrue(self.target.check_password("Existing-Password"))

    def test_missing_management_permission_fails_closed_without_sending(self):
        from .services.credential_issuance import CredentialOperationError, issue_staff_credentials

        FunctionPermission.objects.all().delete()
        with self.assertRaises(CredentialOperationError):
            issue_staff_credentials(self.request, self.target.pk, self.evidence)
        self.assertEqual(self.mail.outbox, [])
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)

    def test_unconfirmed_identity_or_recipient_authority_is_rejected(self):
        from .services.credential_issuance import CredentialOperationError, VerificationEvidence, issue_staff_credentials

        rejected = VerificationEvidence(
            verification_method="施設職員情報との照合",
            verification_result="未確認",
            recipient_category="本人",
            recipient_authority_result="未確認",
            identity_confirmation_reference="ID-CHECK-UNCONFIRMED",
            maintenance_record_reference="MAINT-UNCONFIRMED",
            facility_approval_reference="APPROVAL-UNCONFIRMED",
            operator_reference="TEST-OPERATOR",
            reason="未確認状態の拒否テスト",
        )
        with self.assertRaises(CredentialOperationError):
            issue_staff_credentials(self.request, self.target.pk, rejected)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertEqual(self.mail.outbox, [])

    def test_missing_recipient_email_is_rejected_before_database_or_smtp_changes(self):
        from .services.credential_issuance import CredentialOperationError, issue_staff_credentials

        SystemUser.objects.filter(pk=self.target.pk).update(email="")
        with self.assertRaises(CredentialOperationError):
            issue_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(self.mail.outbox, [])

    def test_db_second_phase_audit_failure_never_leaves_temporary_authentication_active(self):
        from .services import credential_issuance
        from .services.credential_issuance import CredentialOperationError, issue_staff_credentials

        original = credential_issuance._write_history

        def fail_activation(*args, **kwargs):
            if kwargs.get("action", "").endswith("_smtp_accepted"):
                raise RuntimeError("audit failure")
            return original(*args, **kwargs)

        with patch("core.services.credential_issuance._write_history", side_effect=fail_activation):
            with self.assertRaises(CredentialOperationError):
                issue_staff_credentials(self.request, self.target.pk, self.evidence)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.REVOKED)
        self.assertFalse(self.target.has_usable_password())
        self.assertEqual(len(self.mail.outbox), 1)

    def test_temporary_authentication_expires_at_exact_168_hour_boundary(self):
        from .services.staff_authentication import StaffAuthenticationBackend

        now = django_timezone.now()
        self.target.credential_status = SystemUser.CredentialStatus.TEMPORARY
        self.target.temporary_expires_at = now + timedelta(hours=168)
        self.target.set_password("Temporary-Password")
        self.target.save(update_fields=("credential_status", "temporary_expires_at", "password"))
        self.assertTrue(StaffAuthenticationBackend._eligible_user(self.target, allow_temporary=True, now=now))
        self.assertFalse(
            StaffAuthenticationBackend._eligible_user(
                self.target,
                allow_temporary=True,
                now=self.target.temporary_expires_at,
            )
        )


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_HOST="smtp.test.invalid",
    EMAIL_USE_TLS=True,
    DEFAULT_FROM_EMAIL="no-reply@example.test",
    PROJECT_A_LOGIN_URL="https://example.test/login",
    PROJECT_A_SUPPORT_CONTACT="support@example.test",
)
class CredentialIssuanceConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="並行発行テスト管理者ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.actor = SystemUser.objects.create_user(
            login_identifier="PA-CREDMGR00001",
            password="Manager-Password-For-Test",
            permission_role=self.role,
            full_name="架空の並行テスト管理担当",
            email="manager@example.test",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="STAFF_ACCOUNT",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )
        target_role = PermissionRole.objects.create(
            role_name="並行発行テスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.target = SystemUser.objects.create_user(
            login_identifier="PA-CREDTARG0001",
            permission_role=target_role,
            full_name="架空の並行対象職員",
            email="staff@example.test",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
        )
        from .services.credential_issuance import VerificationEvidence

        self.evidence = VerificationEvidence(
            verification_method="職員情報との照合",
            verification_result="一致",
            recipient_category="本人",
            recipient_authority_result="確認済み",
            identity_confirmation_reference="ID-CHECK-CONCURRENT",
            maintenance_record_reference="MAINT-CONCURRENT",
            facility_approval_reference="APPROVAL-CONCURRENT",
            operator_reference="TEST-OPERATOR",
            reason="並行隔離テスト",
        )

    def test_two_simultaneous_first_issues_send_exactly_once(self):
        from .services.credential_issuance import CredentialOperationError, issue_staff_credentials

        entered_smtp = threading.Event()
        release_smtp = threading.Event()
        send_count = []
        outcomes = []

        def held_smtp(*args, **kwargs):
            send_count.append(1)
            entered_smtp.set()
            if not release_smtp.wait(timeout=15):
                raise TimeoutError("test synchronization timeout")
            return 1

        def issue_one():
            from django.db import close_old_connections

            close_old_connections()
            try:
                actor = SystemUser.objects.get(pk=self.actor.pk)
                request = SimpleNamespace(user=actor)
                outcomes.append(issue_staff_credentials(request, self.target.pk, self.evidence))
            except Exception as exc:
                outcomes.append(exc)
            finally:
                close_old_connections()

        with patch("core.services.credential_issuance.send_mail", side_effect=held_smtp):
            first = threading.Thread(target=issue_one)
            first.start()
            self.assertTrue(entered_smtp.wait(timeout=10))
            second = threading.Thread(target=issue_one)
            second.start()
            second.join(timeout=15)
            release_smtp.set()
            first.join(timeout=15)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(len(send_count), 1)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(sum(not isinstance(value, Exception) for value in outcomes), 1)
        self.assertEqual(sum(isinstance(value, CredentialOperationError) for value in outcomes), 1)
        self.target.refresh_from_db()
        self.assertEqual(self.target.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(self.target.pk)).count(), 2)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporaryPasswordChangeTests(TestCase):
    login_identifier = "PA-TMPCHANGE001"
    temporary_password = "Temporary-Password-For-Unit-8"
    new_password = "New-Regular-Password-For-Unit-8"

    def setUp(self):
        from django.test import Client

        self.client = Client()
        self.role = PermissionRole.objects.create(
            role_name="一時パスワード変更テストロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.user = SystemUser.objects.create_user(
            login_identifier=self.login_identifier,
            password=self.temporary_password,
            permission_role=self.role,
            full_name="架空の一時パスワード変更テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.TEMPORARY,
            temporary_expires_at=django_timezone.now() + timedelta(hours=168),
            issuance_id=uuid4(),
        )

    def payload(self, **overrides):
        values = {
            "login_identifier": self.login_identifier,
            "temporary_password": self.temporary_password,
            "new_password": self.new_password,
            "confirm_password": self.new_password,
        }
        values.update(overrides)
        return values

    def test_get_renders_four_inputs_with_csrf_and_no_login_form(self):
        response = self.client.get("/staff/change-temporary-password/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ログインID")
        self.assertContains(response, "一時パスワード")
        self.assertContains(response, "新しいパスワード（確認）")
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertEqual(response.content.count(b'type="password"'), 3)

    def test_correct_temporary_password_changes_state_and_writes_user_history_without_session(self):
        response = self.client.post(
            "/staff/change-temporary-password/",
            self.payload(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "パスワードの変更が完了しました")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertIsNone(self.user.temporary_expires_at)
        self.assertNotEqual(self.user.password, self.temporary_password)
        self.assertTrue(self.user.check_password(self.new_password))
        history = OperationHistory.objects.get(
            target_entity="No.1",
            target_record_id=str(self.user.pk),
        )
        self.assertEqual(history.operation_type, OperationHistory.OperationType.STATUS_CHANGE)
        self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM_USER)
        self.assertEqual(history.actor_id, self.user.pk)
        self.assertEqual(
            history.change_details["before"]["credential_status"],
            SystemUser.CredentialStatus.TEMPORARY,
        )
        self.assertEqual(
            history.change_details["after"]["credential_status"],
            SystemUser.CredentialStatus.REGULAR,
        )
        self.assertIsNone(history.change_details["after"]["temporary_expires_at"])
        self.assertEqual(history.change_details["action"], "temporary_password_changed")
        persisted_details = json.dumps(
            {
                "history": list(OperationHistory.objects.values_list("change_details", flat=True)),
                "logs": list(SystemLog.objects.values_list("event_details", "related_info", "error_info")),
            },
            ensure_ascii=False,
        )
        rendered = response.content.decode("utf-8")
        for secret in (self.temporary_password, self.new_password):
            self.assertNotIn(secret, persisted_details)
            self.assertNotIn(secret, rendered)

    def test_old_temporary_password_cannot_repeat_change_after_success(self):
        first = self.client.post("/staff/change-temporary-password/", self.payload())
        self.assertContains(first, "パスワードの変更が完了しました")
        second = self.client.post("/staff/change-temporary-password/", self.payload())
        self.assertContains(second, "ログインIDまたは一時パスワードを確認")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertTrue(self.user.check_password(self.new_password))
        self.assertEqual(
            OperationHistory.objects.filter(
                target_entity="No.1",
                target_record_id=str(self.user.pk),
            ).count(),
            1,
        )

    def test_confirmation_mismatch_is_rejected_before_authentication(self):
        response = self.client.post(
            "/staff/change-temporary-password/",
            self.payload(confirm_password="Different-Confirmation-Password"),
        )
        self.assertContains(response, "新しいパスワードと確認入力が一致しません")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(LoginAttemptState.objects.count(), 0)

    def test_unknown_identifier_and_wrong_password_have_the_same_generic_response(self):
        wrong = self.client.post(
            "/staff/change-temporary-password/",
            self.payload(temporary_password="Incorrect-Temporary-Password"),
        )
        self.assertContains(wrong, "ログインIDまたは一時パスワードを確認")
        LoginAttemptState.objects.all().delete()
        SystemLog.objects.all().delete()
        unknown = self.client.post(
            "/staff/change-temporary-password/",
            self.payload(login_identifier="PA-UNKNOWN0001"),
        )
        self.assertContains(unknown, "ログインIDまたは一時パスワードを確認")
        self.assertEqual(
            list(wrong.context["form"].non_field_errors()),
            list(unknown.context["form"].non_field_errors()),
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_non_staff_disabled_staff_and_invalid_role_are_rejected(self):
        cases = (
            ("family", {"account_type": SystemUser.AccountType.FAMILY}),
            ("disabled_staff", {"account_status": SystemUser.AccountStatus.DISABLED}),
        )
        for label, updates in cases:
            with self.subTest(label=label):
                SystemUser.objects.filter(pk=self.user.pk).update(**updates)
                response = self.client.post("/staff/change-temporary-password/", self.payload())
                self.assertContains(response, "ログインIDまたは一時パスワードを確認")
                self.assertEqual(OperationHistory.objects.count(), 0)
                LoginAttemptState.objects.all().delete()
                SystemLog.objects.all().delete()
                SystemUser.objects.filter(pk=self.user.pk).update(
                    account_type=SystemUser.AccountType.STAFF,
                    account_status=SystemUser.AccountStatus.ENABLED,
                )

        PermissionRole.objects.filter(pk=self.role.pk).update(status=PermissionRole.Status.DISABLED)
        response = self.client.post("/staff/change-temporary-password/", self.payload())
        self.assertContains(response, "ログインIDまたは一時パスワードを確認")
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_non_temporary_credential_states_are_rejected(self):
        for state in (
            SystemUser.CredentialStatus.NOT_ISSUED,
            SystemUser.CredentialStatus.PREPARING,
            SystemUser.CredentialStatus.REGULAR,
            SystemUser.CredentialStatus.REVOKED,
        ):
            with self.subTest(state=state):
                SystemUser.objects.filter(pk=self.user.pk).update(credential_status=state)
                response = self.client.post("/staff/change-temporary-password/", self.payload())
                self.assertContains(response, "ログインIDまたは一時パスワードを確認")
                self.assertEqual(OperationHistory.objects.count(), 0)
                LoginAttemptState.objects.all().delete()
                SystemLog.objects.all().delete()
                SystemUser.objects.filter(pk=self.user.pk).update(
                    credential_status=SystemUser.CredentialStatus.TEMPORARY,
                )

    def test_temporary_credential_expiring_at_the_current_time_is_rejected(self):
        fixed_now = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
        SystemUser.objects.filter(pk=self.user.pk).update(temporary_expires_at=fixed_now)
        with patch("django.utils.timezone.now", return_value=fixed_now):
            response = self.client.post("/staff/change-temporary-password/", self.payload())
        self.assertContains(response, "ログインIDまたは一時パスワードを確認")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(self.user.temporary_expires_at, fixed_now)
        self.assertEqual(OperationHistory.objects.count(), 0)

    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[
            {
                "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
                "OPTIONS": {"min_length": 30},
            }
        ]
    )
    def test_configured_django_password_validation_is_applied(self):
        response = self.client.post(
            "/staff/change-temporary-password/",
            self.payload(new_password="too-short", confirm_password="too-short"),
        )
        self.assertTrue(response.context["form"].errors["new_password"])
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertTrue(self.user.check_password(self.temporary_password))
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_history_failure_rolls_back_user_change_and_logs_no_secret(self):
        with patch.object(OperationHistory.objects, "create", side_effect=RuntimeError("history unavailable")):
            response = self.client.post("/staff/change-temporary-password/", self.payload())
        self.assertContains(response, "ログインIDまたは一時パスワードを確認")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertIsNotNone(self.user.temporary_expires_at)
        self.assertTrue(self.user.check_password(self.temporary_password))
        self.assertFalse(self.user.check_password(self.new_password))
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(SystemLog.objects.filter(source="core.temporary_password_change").count(), 1)
        serialized = json.dumps(
            {
                "history": list(OperationHistory.objects.values_list("change_details", flat=True)),
                "logs": list(SystemLog.objects.values_list("event_details", "related_info", "error_info")),
            },
            ensure_ascii=False,
        )
        self.assertNotIn(self.temporary_password, serialized)
        self.assertNotIn(self.new_password, serialized)

    def test_login_attempt_log_failure_denies_password_change(self):
        with patch.object(SystemLog.objects, "create", side_effect=RuntimeError("log unavailable")):
            response = self.client.post(
                "/staff/change-temporary-password/",
                self.payload(temporary_password="Incorrect-Temporary-Password"),
            )
        self.assertContains(response, "ログインIDまたは一時パスワードを確認")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(LoginAttemptState.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_csrf_is_required(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        response = client.post("/staff/change-temporary-password/", self.payload())
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(OperationHistory.objects.count(), 0)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporaryPasswordChangeConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="並行パスワード変更テストロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.user = SystemUser.objects.create_user(
            login_identifier="PA-TMPCONCUR001",
            password="Temporary-Concurrent-Password",
            permission_role=self.role,
            full_name="架空の並行変更テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.TEMPORARY,
            temporary_expires_at=django_timezone.now() + timedelta(hours=168),
            issuance_id=uuid4(),
        )

    def test_simultaneous_submissions_create_at_most_one_change_and_history(self):
        from concurrent.futures import ThreadPoolExecutor
        from django.test import Client

        barrier = threading.Barrier(2)
        payload = {
            "login_identifier": self.user.login_identifier,
            "temporary_password": "Temporary-Concurrent-Password",
            "new_password": "New-Concurrent-Password-For-Unit-8",
            "confirm_password": "New-Concurrent-Password-For-Unit-8",
        }

        def submit():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return Client().post("/staff/change-temporary-password/", payload).content
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _index: submit(), range(2)))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertTrue(self.user.check_password(payload["new_password"]))
        self.assertEqual(
            OperationHistory.objects.filter(
                target_entity="No.1",
                target_record_id=str(self.user.pk),
                operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            ).count(),
            1,
        )
        self.assertEqual(sum("パスワードの変更が完了しました" in response.decode("utf-8") for response in responses), 1)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class StaffLoginViewTests(TestCase):
    regular_login_identifier = "PA-LOGINWEB0001"
    regular_password = "Correct-Regular-Password-For-Web-9"
    temporary_login_identifier = "PA-TEMPWEBX0001"
    temporary_password = "Correct-Temporary-Password-For-Web-9"

    def setUp(self):
        from django.test import Client

        self.client = Client()
        self.role = PermissionRole.objects.create(
            role_name="ログイン画面テスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.regular_user = SystemUser.objects.create_user(
            login_identifier=self.regular_login_identifier,
            password=self.regular_password,
            permission_role=self.role,
            full_name="架空のログイン画面テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.temporary_user = SystemUser.objects.create_user(
            login_identifier=self.temporary_login_identifier,
            password=self.temporary_password,
            permission_role=self.role,
            full_name="架空の一時認証テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.TEMPORARY,
            temporary_expires_at=django_timezone.now() + timedelta(hours=168),
            issuance_id=uuid4(),
        )

    @staticmethod
    def _csrf_token(response):
        match = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', response.content)
        if match is None:
            raise AssertionError("CSRF form token was not rendered")
        return match.group(1).decode("ascii")

    def _login_payload(self, *, identifier=None, password=None):
        return {
            "login_identifier": identifier or self.regular_login_identifier,
            "password": password or self.regular_password,
        }

    def test_login_page_is_public_has_two_fields_and_links_to_password_change(self):
        response = self.client.get("/staff/login/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ログインID")
        self.assertContains(response, "パスワード")
        self.assertContains(response, "ログイン")
        self.assertContains(response, "/staff/change-temporary-password/")
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertEqual(response.content.count(b"<input"), 3)
        self.assertEqual(set(response.context["form"].fields), {"login_identifier", "password"})

    def test_regular_login_issues_existing_session_and_shows_only_minimal_staff_page(self):
        response = self.client.post("/staff/login/", self._login_payload())
        self.assertRedirects(response, "/staff/", fetch_redirect_response=False)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.regular_user.pk))
        home = self.client.get("/staff/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "職員としてログイン中です")
        self.assertContains(home, "ログアウト")
        self.assertNotContains(home, self.regular_user.full_name)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(SystemLog.objects.count(), 0)
        self.assertNotIn(self.regular_password, home.content.decode("utf-8"))

    def test_temporary_login_links_to_password_change_without_issuing_a_session(self):
        response = self.client.post(
            "/staff/login/",
            self._login_payload(
                identifier=self.temporary_login_identifier,
                password=self.temporary_password,
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "一時パスワードで認証しました")
        self.assertContains(response, "/staff/change-temporary-password/")
        self.assertNotIn("_auth_user_id", self.client.session)
        change_response = self.client.post(
            "/staff/change-temporary-password/",
            {
                "login_identifier": self.temporary_login_identifier,
                "temporary_password": self.temporary_password,
                "new_password": "New-Regular-Password-From-Web-9",
                "confirm_password": "New-Regular-Password-From-Web-9",
            },
        )
        self.assertContains(change_response, "パスワードの変更が完了しました")
        self.assertContains(change_response, "/staff/login/")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.temporary_user.refresh_from_db()
        self.assertEqual(self.temporary_user.credential_status, SystemUser.CredentialStatus.REGULAR)

        regular_login = self.client.post(
            "/staff/login/",
            self._login_payload(
                identifier=self.temporary_login_identifier,
                password="New-Regular-Password-From-Web-9",
            ),
        )
        self.assertRedirects(regular_login, "/staff/", fetch_redirect_response=False)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.temporary_user.pk))


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class StaffAccountManagementTests(TestCase):
    def setUp(self):
        from django.test import Client, RequestFactory

        from core.services.staff_account_management import FUNCTION_CODES, OPERATION_FIELDS

        self.client = Client()
        self.request = RequestFactory().post("/")
        self.manager_role = PermissionRole.objects.create(
            role_name="架空のA4管理者ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self._populate_role(self.manager_role, allow_management=True)
        self.manager = SystemUser.objects.create_user(
            login_identifier="PA-A4MANAGER001",
            password="A4-Manager-Password-For-Tests",
            permission_role=self.manager_role,
            full_name="架空のA4管理担当",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.client.force_login(self.manager)
        self.request.user = self.manager
        self.target_role = PermissionRole.objects.create(
            role_name="架空のA4対象ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self._populate_role(self.target_role)
        self.FUNCTION_CODES = FUNCTION_CODES
        self.OPERATION_FIELDS = OPERATION_FIELDS

    def _populate_role(self, role, *, allow_management=False):
        from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS

        for code in FunctionPermission.BusinessFunction.values:
            applicable = APPLICABLE_OPERATIONS[code]
            values = {
                field: (
                    FunctionPermission.PermissionValue.ALLOW
                    if allow_management and code in {"STAFF_ACCOUNT", "ROLE_MANAGE"} and field == "manage_permission"
                    else FunctionPermission.PermissionValue.ALLOW
                    if allow_management and code in {"STAFF_ACCOUNT", "ROLE_MANAGE"} and field in {"view_permission", "create_permission", "edit_permission"}
                    else FunctionPermission.PermissionValue.DENY
                    if field in applicable
                    else FunctionPermission.PermissionValue.NOT_APPLICABLE
                )
                for field in (
                    "view_permission", "create_permission", "edit_permission", "delete_permission",
                    "confirm_permission", "publish_permission", "manage_permission",
                )
            }
            FunctionPermission.objects.create(
                permission_role=role, business_function=code, **values
            )

    def _make_staff(self, *, name="架空の対象職員", identifier="PA-A4TARGET0001", role=None, status="無効"):
        role = role or self.target_role
        user = SystemUser.objects.create_user(
            login_identifier=identifier,
            password="A4-Target-Password-For-Tests" if status == "有効" else None,
            permission_role=role,
            full_name=name,
            name_kana="カクウノタイショウシャ",
            position="介護職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=status,
            credential_status=(SystemUser.CredentialStatus.REGULAR if status == "有効" else SystemUser.CredentialStatus.NOT_ISSUED),
        )
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id=str(user.pk),
            operation_type=OperationHistory.OperationType.CREATE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=self.manager,
            operated_at=django_timezone.now(),
            change_details={"before": None, "after": {"account_status": status, "permission_role_id": role.pk}},
        )
        return user

    def _make_unissued_no_email_staff(self, *, identifier="PA-A4NOMAIL0001"):
        user = SystemUser.objects.create_user(
            login_identifier=identifier,
            permission_role=self.target_role,
            full_name="架空のメール未登録職員",
            email="",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
        )
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id=str(user.pk),
            operation_type=OperationHistory.OperationType.CREATE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=self.manager,
            operated_at=django_timezone.now(),
            change_details={"before": None, "after": {"account_status": user.account_status}},
        )
        return user

    def test_account_and_role_lists_default_to_enabled_staff_scope(self):
        from django.test import Client

        active = self._make_staff(status="有効")
        disabled = self._make_staff(identifier="PA-A4DISABLED01", name="架空の停止職員")
        response = self.client.get("/staff/accounts/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, active.full_name)
        self.assertNotContains(response, disabled.full_name)

        family_role = PermissionRole.objects.create(
            role_name="家族・本人",
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        response = self.client.get("/staff/roles/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.manager_role.role_name)
        self.assertNotContains(response, f"/staff/roles/{family_role.pk}/")

    def test_direct_account_management_url_without_view_permission_is_denied(self):
        from django.test import Client

        viewer_role = PermissionRole.objects.create(
            role_name="架空の作成専用ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self._populate_role(viewer_role)
        FunctionPermission.objects.filter(
            permission_role=viewer_role, business_function="STAFF_ACCOUNT"
        ).update(create_permission=FunctionPermission.PermissionValue.ALLOW)
        user = SystemUser.objects.create_user(
            login_identifier="PA-A4CREATEONLY", password="A4-Create-Only-Password",
            permission_role=viewer_role, full_name="架空の作成専用担当",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        client = Client()
        client.force_login(user)
        self.assertEqual(client.get("/staff/accounts/").status_code, 403)
        self.assertEqual(client.post("/staff/accounts/new/", {"full_name": "無権限登録"}).status_code, 200)
        self.assertFalse(SystemUser.objects.filter(full_name="無権限登録").exists())

        hidden_candidate = self._make_staff(
            name="閲覧権限なしには見せない候補",
            identifier="PA-A4HIDDEN0001",
        )
        hidden_candidate.email = "candidate@example.test"
        hidden_candidate.save(update_fields=("email",))
        response = client.post("/staff/accounts/new/", {
            "full_name": "新規入力の架空職員", "name_kana": "シンキニュウリョク",
            "permission_role": str(self.target_role.pk), "email": "candidate@example.test",
            "phone": "", "confirm_registration": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "重複候補")
        self.assertNotContains(response, hidden_candidate.full_name)

    def test_staff_registration_generates_unique_identifier_disabled_unusable_user_and_audit(self):
        from core.services.staff_account_management import create_staff_account

        user = create_staff_account(self.request, {
            "full_name": "新規の架空職員", "name_kana": "シンキノカクウショクイン",
            "position": "介護職員", "email": "new-staff@example.test", "phone": "03-1234-5678",
            "permission_role": self.target_role.pk,
        })
        self.assertRegex(user.login_identifier, r"^PA-[A-HJ-KM-NP-Z2-9]{12}$")
        self.assertEqual(user.account_type, SystemUser.AccountType.STAFF)
        self.assertEqual(user.account_status, SystemUser.AccountStatus.DISABLED)
        self.assertEqual(user.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertFalse(user.has_usable_password())
        history = OperationHistory.objects.get(target_entity="No.1", target_record_id=str(user.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.CREATE)
        self.assertEqual(history.actor_id, self.manager.pk)
        self.assertNotIn("password", history.change_details["after"])

    def test_duplicate_staff_registration_requires_explicit_separate_person_decision(self):
        existing = self._make_staff(name="佐藤 架空", identifier="PA-A4DUPLICATE1")
        payload = {
            "full_name": "佐藤 架空", "name_kana": "サトウカクウ", "position": "介護職員",
            "email": "", "phone": "", "permission_role": str(self.target_role.pk), "confirm_registration": "on",
        }
        response = self.client.post("/staff/accounts/new/", payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "重複候補")
        self.assertEqual(SystemUser.objects.filter(account_type=SystemUser.AccountType.STAFF).count(), 2)

        response = self.client.post("/staff/accounts/new/", {**payload, "duplicate_resolution": "same_person"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(SystemUser.objects.filter(account_type=SystemUser.AccountType.STAFF).count(), 2)

        response = self.client.post("/staff/accounts/new/", {**payload, "duplicate_resolution": "different_person"})
        self.assertEqual(response.status_code, 302)
        created_id = int(response["Location"].rstrip("/").split("/")[-1])
        created = SystemUser.objects.get(pk=created_id)
        histories = OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(created.pk))
        self.assertTrue(histories.filter(operation_type=OperationHistory.OperationType.CONFIRM).exists())
        self.assertTrue(existing.pk)

    def test_staff_basic_edit_does_not_change_identity_role_or_status(self):
        from core.services.staff_account_management import update_staff_basic

        target = self._make_staff()
        update_staff_basic(self.request, target.pk, {
            "full_name": "更新後の架空職員", "name_kana": "コウシンゴ", "position": "看護職員",
            "email": "updated@example.test", "phone": "080-1111-2222",
        })
        target.refresh_from_db()
        self.assertEqual(target.full_name, "更新後の架空職員")
        self.assertEqual(target.permission_role_id, self.target_role.pk)
        self.assertEqual(target.account_status, SystemUser.AccountStatus.DISABLED)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(target.pk)).count(), 2)

    def test_staff_role_assignment_rejects_self_and_preserves_admin_counts(self):
        from core.services.staff_account_management import ManagementOperationError, change_staff_role

        with self.assertRaises(ManagementOperationError):
            change_staff_role(self.request, self.manager.pk, self.target_role.pk)
        target = self._make_staff()
        changed = change_staff_role(self.request, target.pk, self.manager_role.pk)
        self.assertEqual(changed.permission_role_id, self.manager_role.pk)
        self.assertGreaterEqual(
            OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(target.pk)).count(), 2
        )

    def test_staff_status_transitions_use_history_and_required_reason(self):
        from core.services.staff_account_management import ManagementOperationError, set_staff_status

        target = self._make_staff()
        enabled = set_staff_status(self.request, target.pk, enabled=True)
        self.assertEqual(enabled.account_status, SystemUser.AccountStatus.ENABLED)
        first = OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(target.pk)).latest("pk")
        self.assertEqual(first.change_details["reason"], "初回有効化")
        set_staff_status(self.request, target.pk, enabled=False, reason="停止理由")
        with self.assertRaises(ManagementOperationError):
            set_staff_status(self.request, target.pk, enabled=True)
        resumed = set_staff_status(self.request, target.pk, enabled=True, reason="再開理由")
        self.assertEqual(resumed.account_status, SystemUser.AccountStatus.ENABLED)
        self.assertEqual(
            OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(target.pk)).count(), 4
        )

    def test_staff_status_cannot_suspend_self_or_leave_no_management_right_holder(self):
        from core.services.staff_account_management import ManagementOperationError, set_staff_status

        with self.assertRaises(ManagementOperationError):
            set_staff_status(self.request, self.manager.pk, enabled=False, reason="test")
        target = self._make_staff(status="有効")
        with patch("core.services.staff_account_management._manager_count", return_value=0):
            with self.assertRaises(ManagementOperationError):
                set_staff_status(self.request, target.pk, enabled=False, reason="test")
        target.refresh_from_db()
        self.assertEqual(target.account_status, SystemUser.AccountStatus.ENABLED)

    def test_new_staff_role_is_disabled_with_31_complete_safe_default_rows_and_audit(self):
        from core.services.staff_account_management import create_staff_role

        role = create_staff_role(self.request, {
            "role_name": "新規の架空ロール", "description": "テスト用",
        })
        self.assertEqual(role.target_account_group, PermissionRole.AccountGroup.STAFF)
        self.assertEqual(role.status, PermissionRole.Status.DISABLED)
        rows = list(FunctionPermission.objects.filter(permission_role=role))
        self.assertEqual(len(rows), 31)
        for row in rows:
            for field in self.OPERATION_FIELDS:
                value = getattr(row, field)
                if field in __import__("core.management.commands.initialize_facility", fromlist=["APPLICABLE_OPERATIONS"]).APPLICABLE_OPERATIONS[row.business_function]:
                    self.assertEqual(value, FunctionPermission.PermissionValue.DENY)
                else:
                    self.assertEqual(value, FunctionPermission.PermissionValue.NOT_APPLICABLE)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.3", target_record_id__isnull=False).count(), 31)

    def test_role_creation_rejects_reserved_and_duplicate_names(self):
        from core.services.staff_account_management import ManagementOperationError, create_staff_role

        for value in ("家族・本人", "   ", "架空のA4管理者ロール"):
            with self.subTest(value=value), self.assertRaises(ManagementOperationError):
                create_staff_role(self.request, {"role_name": value, "description": ""})

    def test_role_management_views_require_confirmation_and_use_current_permission_version(self):
        create_url = "/staff/roles/new/"
        base_payload = {"role_name": "架空の画面登録ロール", "description": "画面経由テスト"}
        response = self.client.post(create_url, base_payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PermissionRole.objects.filter(role_name=base_payload["role_name"]).exists())

        response = self.client.post(create_url, {**base_payload, "confirm_change": "on"})
        self.assertEqual(response.status_code, 302)
        role = PermissionRole.objects.get(role_name=base_payload["role_name"])
        detail_url = f"/staff/roles/{role.pk}/"
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "機能別権限設定")
        self.assertContains(response, "permission_version")

        response = self.client.post(detail_url, {
            "action": "role_enable", "expected_updated_at": role.updated_at.isoformat(), "confirm_change": "on",
        })
        self.assertEqual(response.status_code, 200)
        role.refresh_from_db()
        self.assertEqual(role.status, PermissionRole.Status.ENABLED)

        from core.services.staff_account_management import role_permission_version

        payload = {
            "action": "save_permissions", "permission_version": role_permission_version(role),
            "reason": "画面経由の架空テスト", "confirm_change": "on",
        }
        rows = {row.business_function: row for row in FunctionPermission.objects.filter(permission_role=role)}
        for code, row in rows.items():
            for field in self.OPERATION_FIELDS:
                payload[f"{code}__{field}"] = getattr(row, field)
        payload["STAFF_ACCOUNT__view_permission"] = FunctionPermission.PermissionValue.ALLOW
        response = self.client.post(detail_url, payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "機能別権限定義を保存しました")
        self.assertEqual(
            FunctionPermission.objects.get(permission_role=role, business_function="STAFF_ACCOUNT").view_permission,
            FunctionPermission.PermissionValue.ALLOW,
        )

    def test_role_status_initial_enable_and_disable_conditions_are_enforced(self):
        from core.services.staff_account_management import ManagementOperationError, create_staff_role, set_staff_role_status

        role = create_staff_role(self.request, {"role_name": "状態確認用ロール", "description": ""})
        set_staff_role_status(self.request, role.pk, enabled=True)
        role.refresh_from_db()
        self.assertEqual(role.status, PermissionRole.Status.ENABLED)
        with self.assertRaises(ManagementOperationError):
            set_staff_role_status(self.request, role.pk, enabled=False)
        set_staff_role_status(self.request, role.pk, enabled=False, reason="利用終了")
        with self.assertRaises(ManagementOperationError):
            set_staff_role_status(self.request, role.pk, enabled=True)
        set_staff_role_status(self.request, role.pk, enabled=True, reason="再利用")

    def test_role_permission_update_is_atomic_and_records_each_changed_no3_row(self):
        from core.services.staff_account_management import update_role_permissions

        values = {}
        for row in FunctionPermission.objects.filter(permission_role=self.target_role):
            values[row.business_function] = {field: getattr(row, field) for field in self.OPERATION_FIELDS}
        values["WATER_RECORD"]["view_permission"] = FunctionPermission.PermissionValue.ALLOW
        before_histories = OperationHistory.objects.filter(target_entity="No.3").count()
        changed_count = update_role_permissions(
            self.request, self.target_role.pk, values, reason="権限定義テスト",
        )
        self.assertEqual(changed_count, 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.3").count(), before_histories + 1)
        self.assertEqual(
            FunctionPermission.objects.get(permission_role=self.target_role, business_function="WATER_RECORD").view_permission,
            FunctionPermission.PermissionValue.ALLOW,
        )

    def test_role_permission_update_cannot_change_not_applicable_values(self):
        from core.services.staff_account_management import ManagementOperationError, update_role_permissions

        values = {}
        for row in FunctionPermission.objects.filter(permission_role=self.target_role):
            values[row.business_function] = {field: getattr(row, field) for field in self.OPERATION_FIELDS}
        values["STAFF_ACCOUNT"]["delete_permission"] = FunctionPermission.PermissionValue.DENY
        before = FunctionPermission.objects.get(permission_role=self.target_role, business_function="STAFF_ACCOUNT").delete_permission
        with self.assertRaises(ManagementOperationError):
            update_role_permissions(self.request, self.target_role.pk, values, reason="不正値")
        self.assertEqual(
            FunctionPermission.objects.get(permission_role=self.target_role, business_function="STAFF_ACCOUNT").delete_permission,
            before,
        )

    def test_fixed_family_role_is_read_only_and_post_is_denied(self):
        family = PermissionRole.objects.create(
            role_name="家族・本人", target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        self.assertEqual(self.client.get(f"/staff/roles/{family.pk}/").status_code, 200)
        response = self.client.post(f"/staff/roles/{family.pk}/", {"action": "role_disable", "reason": "変更"})
        self.assertEqual(response.status_code, 200)
        family.refresh_from_db()
        self.assertEqual(family.status, PermissionRole.Status.ENABLED)

    def test_credential_screen_delegates_to_existing_issue_revoke_services(self):
        target = self._make_staff(status="有効")
        payload = {
            "action": "credential", "credential_action": "revoke", "verification_method": "架空の本人確認",
            "verification_result": "一致", "recipient_category": "本人",
            "recipient_authority_result": "確認済み", "identity_confirmation_reference": "TEST-ID",
            "maintenance_record_reference": "TEST-MAINT", "facility_approval_reference": "TEST-APPROVAL",
            "operator_reference": "TEST-OPERATOR", "reason": "TEST-REASON", "confirm_change": "on",
        }
        with patch("core.views.revoke_credentials", return_value={"credential_status": "失効"}) as revoke:
            response = self.client.post(f"/staff/accounts/{target.pk}/", payload)
        self.assertEqual(response.status_code, 200)
        revoke.assert_called_once()

    def test_in_person_credential_is_displayed_once_and_activated_only_after_handoff_confirmation(self):
        from django.test import Client

        target = self._make_unissued_no_email_staff()
        detail_url = f"/staff/accounts/{target.pk}/"
        session_key = self.client.session.session_key
        evidence_payload = {
            "action": "credential", "credential_action": "issue", "verification_method": "対面で職員情報と照合",
            "verification_result": "一致", "recipient_category": "本人",
            "recipient_authority_result": "確認済み", "identity_confirmation_reference": "TEST-ID-PERSON",
            "maintenance_record_reference": "TEST-MAINT-PERSON", "facility_approval_reference": "TEST-APPROVAL-PERSON",
            "operator_reference": "TEST-OPERATOR-PERSON", "reason": "メール未登録職員の対面交付テスト",
            "confirm_change": "on",
        }
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            response = self.client.post(detail_url, evidence_payload)
        self.assertEqual(response.status_code, 200)
        credentials = response.context["one_time_credentials"]
        password = credentials["temporary_password"]
        issuance_id = str(credentials["issuance_id"])
        self.assertEqual(response.content.decode().count(password), 1)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.cookies["sessionid"].value, session_key)
        self.assertEqual(response.cookies["sessionid"]["max-age"], 1800)
        self.assertFalse(response.has_header("Location"))
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.PREPARING)
        self.assertTrue(target.check_password(password))

        serialized = json.dumps(
            list(OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(target.pk)).values_list("change_details", flat=True))
            + list(SystemLog.objects.values_list("related_info", flat=True)),
            ensure_ascii=False,
        )
        self.assertNotIn(password, serialized)
        self.assertNotIn(password, repr(dict(self.client.session.items())))

        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            repeated_prepare = self.client.post(detail_url, evidence_payload)
        self.assertEqual(repeated_prepare.status_code, 200)
        self.assertNotIn(password, repeated_prepare.content.decode())
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.PREPARING)
        self.assertEqual(str(target.issuance_id), issuance_id)

        anonymous_client = Client()
        login_response = anonymous_client.post("/staff/login/", {
            "login_identifier": target.login_identifier, "password": password,
        })
        self.assertEqual(login_response.status_code, 200)
        self.assertNotIn("_auth_user_id", anonymous_client.session)
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.PREPARING)

        confirmation = {
            "action": "confirm_in_person_delivery", "issuance_id": issuance_id, "confirm_delivery": "on",
        }
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            response = self.client.post(detail_url, confirmation)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(password, response.content.decode())
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertTrue(target.check_password(password))
        histories = list(OperationHistory.objects.filter(
            target_entity="No.1", target_record_id=str(target.pk), change_details__issuance_id=issuance_id,
        ).order_by("operated_at", "pk"))
        self.assertEqual(len(histories), 2)
        self.assertEqual(histories[-1].actor_id, self.manager.pk)
        self.assertEqual(histories[-1].change_details["action"], "staff_in_person_delivery_completed")
        logs = list(SystemLog.objects.filter(related_info__issuance_id=issuance_id))
        self.assertEqual(len(logs), 2)
        self.assertNotIn(password, json.dumps([row.change_details for row in histories] + [row.related_info for row in logs]))

        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            replay = self.client.post(detail_url, confirmation)
        self.assertEqual(replay.status_code, 200)
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertNotIn(password, replay.content.decode())
        get_response = self.client.get(detail_url)
        self.assertNotIn(password, get_response.content.decode())

    def test_in_person_prepare_failure_rolls_back_and_leaves_no_login_credential(self):
        from core.services.credential_issuance import CredentialOperationError, prepare_staff_credentials_for_in_person

        target = self._make_unissued_no_email_staff()
        from core.services.credential_issuance import VerificationEvidence

        evidence = VerificationEvidence(
            verification_method="対面照合", verification_result="一致", recipient_category="本人",
            recipient_authority_result="確認済み", identity_confirmation_reference="ID-REF",
            maintenance_record_reference="MAINT-REF", facility_approval_reference="APPROVAL-REF",
            operator_reference="OPERATOR-REF", reason="テスト",
        )
        history_count = OperationHistory.objects.count()
        with (
            patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager),
            patch("core.services.credential_issuance._write_log", side_effect=RuntimeError("No30 failure")),
            self.assertRaises(CredentialOperationError),
        ):
            prepare_staff_credentials_for_in_person(self.request, target.pk, evidence)
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertFalse(target.has_usable_password())
        self.assertIsNone(target.issuance_id)
        self.assertEqual(OperationHistory.objects.count(), history_count)

    def test_in_person_route_requires_face_to_face_evidence_and_an_unregistered_email(self):
        from core.services.credential_issuance import (
            CredentialOperationError, VerificationEvidence, prepare_staff_credentials_for_in_person,
        )

        target = self._make_unissued_no_email_staff()
        evidence = VerificationEvidence(
            verification_method="電話で確認", verification_result="一致", recipient_category="本人",
            recipient_authority_result="確認済み", identity_confirmation_reference="ID-REF-3",
            maintenance_record_reference="MAINT-REF-3", facility_approval_reference="APPROVAL-REF-3",
            operator_reference="OPERATOR-REF-3", reason="テスト",
        )
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            with self.assertRaises(CredentialOperationError):
                prepare_staff_credentials_for_in_person(self.request, target.pk, evidence)
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        evidence = VerificationEvidence(
            verification_method="対面で職員情報と照合", verification_result="一致", recipient_category="本人",
            recipient_authority_result="確認済み", identity_confirmation_reference="ID-REF-4",
            maintenance_record_reference="MAINT-REF-4", facility_approval_reference="APPROVAL-REF-4",
            operator_reference="OPERATOR-REF-4", reason="テスト",
        )
        with patch("core.services.credential_issuance.find_initial_admin", return_value=target):
            with self.assertRaises(CredentialOperationError):
                prepare_staff_credentials_for_in_person(self.request, target.pk, evidence)
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        target.email = "registered@example.test"
        target.save(update_fields=("email",))
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            with self.assertRaises(CredentialOperationError):
                prepare_staff_credentials_for_in_person(self.request, target.pk, evidence)
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)

    def test_in_person_confirmation_audit_failure_keeps_preparing_state_and_rejects_stale_id(self):
        from uuid import uuid4

        from core.services.credential_issuance import (
            CredentialOperationError, VerificationEvidence,
            confirm_staff_in_person_delivery, prepare_staff_credentials_for_in_person,
        )

        target = self._make_unissued_no_email_staff()
        evidence = VerificationEvidence(
            verification_method="対面照合", verification_result="一致", recipient_category="本人",
            recipient_authority_result="確認済み", identity_confirmation_reference="ID-REF-2",
            maintenance_record_reference="MAINT-REF-2", facility_approval_reference="APPROVAL-REF-2",
            operator_reference="OPERATOR-REF-2", reason="テスト",
        )
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            result = prepare_staff_credentials_for_in_person(self.request, target.pk, evidence)
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            with self.assertRaises(CredentialOperationError):
                confirm_staff_in_person_delivery(self.request, target.pk, uuid4())
        with (
            patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager),
            patch("core.services.credential_issuance._write_history", side_effect=RuntimeError("No29 failure")),
            self.assertRaises(CredentialOperationError),
        ):
            confirm_staff_in_person_delivery(self.request, target.pk, result["issuance_id"])
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.PREPARING)
        self.assertTrue(target.has_usable_password())
        self.assertTrue(SystemLog.objects.filter(
            related_info__issuance_id=str(result["issuance_id"]), log_level=SystemLog.LogLevel.ERROR,
        ).exists())
        target.refresh_from_db()
        target.temporary_expires_at = django_timezone.now() - timedelta(seconds=1)
        target.save(update_fields=("temporary_expires_at",))
        history_count = OperationHistory.objects.filter(
            target_entity="No.1", target_record_id=str(target.pk),
        ).count()
        with patch("core.services.credential_issuance.find_initial_admin", return_value=self.manager):
            with self.assertRaises(CredentialOperationError):
                confirm_staff_in_person_delivery(self.request, target.pk, result["issuance_id"])
        target.refresh_from_db()
        self.assertEqual(target.credential_status, SystemUser.CredentialStatus.PREPARING)
        self.assertEqual(
            OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(target.pk)).count(),
            history_count,
        )

@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class StaffLoginAdditionalTests(TestCase):
    regular_login_identifier = "PA-LOGINWEB0001"
    regular_password = "Correct-Regular-Password-For-Web-9"
    temporary_login_identifier = "PA-TEMPWEBX0001"
    temporary_password = "Correct-Temporary-Password-For-Web-9"

    def setUp(self):
        from django.test import Client

        self.client = Client()
        self.role = PermissionRole.objects.create(
            role_name="ログイン画面追加テスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.regular_user = SystemUser.objects.create_user(
            login_identifier=self.regular_login_identifier,
            password=self.regular_password,
            permission_role=self.role,
            full_name="架空のログイン画面追加テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.temporary_user = SystemUser.objects.create_user(
            login_identifier=self.temporary_login_identifier,
            password=self.temporary_password,
            permission_role=self.role,
            full_name="架空の一時認証追加テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.TEMPORARY,
            temporary_expires_at=django_timezone.now() + timedelta(hours=168),
            issuance_id=uuid4(),
        )

    @staticmethod
    def _csrf_token(response):
        match = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', response.content)
        if match is None:
            raise AssertionError("CSRF form token was not rendered")
        return match.group(1).decode("ascii")

    def _login_payload(self, *, identifier=None, password=None):
        return {
            "login_identifier": identifier or self.regular_login_identifier,
            "password": password or self.regular_password,
        }

    def test_temporary_password_change_and_regular_login_remain_connected(self):
        change_response = self.client.post(
            "/staff/change-temporary-password/",
            {
                "login_identifier": self.temporary_login_identifier,
                "temporary_password": self.temporary_password,
                "new_password": "New-Regular-Password-From-Web-9",
                "confirm_password": "New-Regular-Password-From-Web-9",
            },
        )
        self.assertContains(change_response, "パスワードの変更が完了しました")
        self.assertContains(change_response, "/staff/login/")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.temporary_user.refresh_from_db()
        self.assertEqual(self.temporary_user.credential_status, SystemUser.CredentialStatus.REGULAR)

        regular_login = self.client.post(
            "/staff/login/",
            self._login_payload(
                identifier=self.temporary_login_identifier,
                password="New-Regular-Password-From-Web-9",
            ),
        )
        self.assertRedirects(regular_login, "/staff/", fetch_redirect_response=False)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.temporary_user.pk))

    def test_unknown_identifier_and_wrong_password_use_the_same_generic_error(self):
        wrong = self.client.post(
            "/staff/login/",
            self._login_payload(password="Wrong-Regular-Password-For-Web-9"),
        )
        LoginAttemptState.objects.all().delete()
        SystemLog.objects.all().delete()
        unknown = self.client.post(
            "/staff/login/",
            self._login_payload(
                identifier="PA-UNKNOWN00001",
                password="Wrong-Regular-Password-For-Web-9",
            ),
        )
        self.assertEqual(wrong.status_code, 200)
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(
            list(wrong.context["form"].non_field_errors()),
            list(unknown.context["form"].non_field_errors()),
        )
        self.assertNotIn("Wrong-Regular-Password-For-Web-9", wrong.content.decode("utf-8"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_disabled_account_role_and_expired_temporary_credential_are_refused(self):
        rejected_updates = (
            (
                "disabled account",
                {"account_status": SystemUser.AccountStatus.DISABLED},
                self.regular_login_identifier,
                self.regular_password,
            ),
            (
                "disabled role",
                {},
                self.regular_login_identifier,
                self.regular_password,
            ),
        )
        for label, updates, identifier, password in rejected_updates:
            with self.subTest(label=label):
                if updates:
                    SystemUser.objects.filter(pk=self.regular_user.pk).update(**updates)
                else:
                    PermissionRole.objects.filter(pk=self.role.pk).update(
                        status=PermissionRole.Status.DISABLED
                    )
                response = self.client.post(
                    "/staff/login/",
                    self._login_payload(identifier=identifier, password=password),
                )
                self.assertContains(response, "ログインIDまたはパスワードを確認")
                self.assertNotIn("_auth_user_id", self.client.session)
                LoginAttemptState.objects.all().delete()
                SystemLog.objects.all().delete()
                SystemUser.objects.filter(pk=self.regular_user.pk).update(
                    account_status=SystemUser.AccountStatus.ENABLED
                )
                PermissionRole.objects.filter(pk=self.role.pk).update(
                    status=PermissionRole.Status.ENABLED
                )

        SystemUser.objects.filter(pk=self.temporary_user.pk).update(
            temporary_expires_at=django_timezone.now() - timedelta(seconds=1)
        )
        expired = self.client.post(
            "/staff/login/",
            self._login_payload(
                identifier=self.temporary_login_identifier,
                password=self.temporary_password,
            ),
        )
        self.assertContains(expired, "ログインIDまたはパスワードを確認")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_rate_limited_login_is_refused_with_the_generic_response(self):
        for _ in range(5):
            self.client.post(
                "/staff/login/",
                self._login_payload(password="Wrong-Regular-Password-For-Web-9"),
            )
        blocked = self.client.post("/staff/login/", self._login_payload())
        self.assertContains(blocked, "ログインIDまたはパスワードを確認")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.regular_user.refresh_from_db()
        self.assertEqual(self.regular_user.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_protected_page_redirects_anonymous_user_to_public_login(self):
        response = self.client.get("/staff/")
        self.assertRedirects(response, "/staff/login/", fetch_redirect_response=False)

    def test_post_logout_ends_session_and_protected_page_requires_reauthentication(self):
        self.client.post("/staff/login/", self._login_payload())
        session_key = self.client.session.session_key
        self.assertTrue(session_key)
        response = self.client.post("/staff/logout/")
        self.assertRedirects(response, "/staff/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        home = self.client.get("/staff/")
        self.assertRedirects(home, "/staff/login/", fetch_redirect_response=False)

    def test_logout_rejects_get_and_preserves_active_session(self):
        self.client.post("/staff/login/", self._login_payload())
        response = self.client.get("/staff/logout/")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.regular_user.pk))

    def test_login_and_logout_require_csrf_tokens(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        denied = client.post("/staff/login/", self._login_payload())
        self.assertEqual(denied.status_code, 403)

        login_page = client.get("/staff/login/")
        login_token = self._csrf_token(login_page)
        logged_in = client.post(
            "/staff/login/",
            self._login_payload(),
            HTTP_X_CSRFTOKEN=login_token,
        )
        self.assertRedirects(logged_in, "/staff/", fetch_redirect_response=False)

        home = client.get("/staff/")
        logout_token = self._csrf_token(home)
        denied_logout = client.post("/staff/logout/")
        self.assertEqual(denied_logout.status_code, 403)
        self.assertEqual(client.session.get("_auth_user_id"), str(self.regular_user.pk))

        logged_out = client.post(
            "/staff/logout/",
            HTTP_X_CSRFTOKEN=logout_token,
        )
        self.assertRedirects(logged_out, "/staff/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", client.session)

    def test_expired_database_session_cannot_access_staff_page(self):
        from django.contrib.sessions.models import Session

        self.client.post("/staff/login/", self._login_payload())
        session_key = self.client.session.session_key
        Session.objects.filter(session_key=session_key).update(
            expire_date=django_timezone.now() - timedelta(seconds=1)
        )
        response = self.client.get("/staff/")
        self.assertRedirects(response, "/staff/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WaterRecordViewTests(TestCase):
    password = "Water-Record-Staff-Password-2026!"

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="水分記録テスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-WATERTEST001",
            password=self.password,
            permission_role=self.role,
            full_name="架空の水分記録テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="WATER_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.facility_user = FacilityUser.objects.create(
            full_name="架空の水分記録対象者",
            name_kana="カクウノタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=django_timezone.localdate(),
        )
        self.setting = SystemSetting.objects.create(
            setting_code="WATER_CUP_STANDARD_ML",
            setting_name="水分1杯の標準換算量",
            setting_category="水分",
            setting_value="200",
            value_type="整数",
            unit="mL",
            is_active=True,
        )
        self.client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier,
            "password": self.password,
        })

    def _add(self, *, token=None):
        page = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")
        self.assertEqual(page.status_code, 200)
        match = re.search(rb'name="water_token" value="([^"]+)"', page.content)
        token = token or (match.group(1).decode("ascii") if match else None)
        return self.client.post(
            f"/staff/water-records/{self.facility_user.pk}/add/",
            {"water_token": token},
        )

    def test_water_page_uses_scoped_assets_and_dynamic_identity_and_totals(self):
        page = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "core/staff-water/staff-water-theme.css?v=1.0")
        self.assertContains(page, "core/staff-water/staff-water.js?v=1.0")
        self.assertContains(page, "core/staff-water/assets/icons/water.svg")
        self.assertContains(page, self.facility_user.full_name)
        self.assertContains(page, "本日の提供杯数")
        self.assertContains(page, "推定水分量")
        self.assertContains(page, "0")
        self.assertContains(page, "最終水分：記録なし")
        self.assertContains(page, "水分＋1杯（200mL）")
        self.assertNotContains(page, "西川 デモ子")
        self.assertNotContains(page, "13:30")

    def test_detail_entry_uses_existing_post_contract_and_preserves_form_values_on_error(self):
        page = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="record_action" value="create_entry"')
        self.assertContains(page, 'name="water_entry_token"')
        self.assertContains(page, 'name="entry_type" value="note_only"')
        self.assertContains(page, 'name="entry_type" value="cups_and_note"')
        self.assertContains(page, "data-water-estimate")

        response = self.client.post(f"/staff/water-records/{self.facility_user.pk}/add/", {
            "record_action": "create_entry",
            "water_entry_token": "",
            "entry_type": "cups_and_note",
            "cup_count": "0",
            "drink_type": "麦茶",
            "special_note": "ゆっくり飲まれました",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-open-on-load="true"')
        self.assertContains(response, "ゆっくり飲まれました")
        self.assertContains(response, "麦茶")
        self.assertContains(response, 'id="id_cup_count"')
        self.assertContains(response, 'value="0"')
        self.assertContains(response, 'class="water-field-error"')

    def test_water_history_shows_record_time_conversion_snapshot_and_note_states(self):
        record = WaterRecord.objects.create(
            facility_user=self.facility_user, recorded_by=self.staff, cup_count=2, cup_ml=250,
            drink_type="麦茶", special_note="声かけで少しずつ飲まれました。",
            note_publish_status=WaterRecord.NotePublishStatus.PRIVATE,
            note_confirmation_status=WaterRecord.NoteConfirmationStatus.UNCONFIRMED,
        )
        note_only = WaterRecord.objects.create(
            facility_user=self.facility_user, recorded_by=self.staff, cup_count=None, cup_ml=None,
            drink_type="白湯", special_note="特記事項のみの記録です。",
            note_publish_status=WaterRecord.NotePublishStatus.PRIVATE,
            note_confirmation_status=WaterRecord.NoteConfirmationStatus.UNCONFIRMED,
        )

        page = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "500mL")
        self.assertContains(page, "1杯 250mL")
        self.assertContains(page, record.special_note)
        self.assertContains(page, note_only.special_note)
        self.assertContains(page, "特記事項のみ")
        self.assertContains(page, "—（集計対象外）")
        self.assertContains(page, "確認：未確認")
        self.assertContains(page, "公開：非公開")

    def test_inactive_conversion_setting_disables_cup_mode_but_keeps_note_entry(self):
        self.setting.is_active = False
        self.setting.save(update_fields=("is_active",))

        page = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "水分1杯の換算量が未設定または無効")
        html = page.content.decode("utf-8")
        self.assertRegex(html, r'name="entry_type" value="cups_and_note"[^>]*disabled')
        self.assertRegex(html, r'name="entry_type" value="note_only"[^>]*checked')
        self.assertContains(page, "特記事項のみ")
        self.assertNotContains(page, 'name="water_token"')

    def test_single_tap_creates_one_record_with_setting_snapshot_and_audit(self):
        response = self._add()
        self.assertEqual(response.status_code, 302)
        record = WaterRecord.objects.get()
        self.assertEqual((record.cup_count, record.cup_ml), (1, 200))
        history = OperationHistory.objects.get(target_entity="No.20")
        self.assertEqual(history.target_record_id, str(record.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.CREATE)
        self.assertEqual(history.actor_id, self.staff.pk)
        self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM_USER)
        self.setting.setting_value = "250"
        self.setting.save(update_fields=("setting_value",))
        record.refresh_from_db()
        self.assertEqual(record.cup_ml, 200)

    def test_no20_registration_is_rejected_on_same_day_closure_without_history(self):
        from core.services.water_records import WaterRecordOperationError, issue_water_cup_token, register_water_cup
        FacilityCalendar.objects.create(target_date=django_timezone.localdate(), day_type=FacilityCalendar.DayType.CLOSED)
        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        with self.assertRaises(WaterRecordOperationError):
            register_water_cup(SimpleNamespace(user=self.staff), self.facility_user.pk, token)
        self.assertFalse(WaterRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.20").exists())

        response = self._add()
        self.assertEqual(response.status_code, 302)
        self.assertIn("result=closed_day", response.url)
        page = self.client.get(response.url)
        self.assertContains(page, "施設休業日のため、記録できません。")
        self.assertFalse(WaterRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.20").exists())

    def test_no20_has_exactly_twelve_approved_attributes_and_fk_delete_protection(self):
        from django.db.models import BigAutoField

        self.assertEqual(len(WaterRecord._meta.fields), 12)
        self.assertIsInstance(WaterRecord._meta.pk, BigAutoField)
        self.assertEqual(WaterRecord._meta.get_field("facility_user").remote_field.on_delete.__name__, "PROTECT")
        self.assertEqual(WaterRecord._meta.get_field("recorded_by").remote_field.on_delete.__name__, "PROTECT")
        self.assertEqual(WaterRecord._meta.get_field("cup_ml").null, True)

    def test_conversion_setting_writer_and_water_writer_share_postgres_lock(self):
        from .services.facility_operations import WATER_SETTING_LOCK_ID
        from .services.water_records import WATER_SETTING_LOCK_ID as RECORD_SETTING_LOCK_ID

        self.assertEqual(RECORD_SETTING_LOCK_ID, WATER_SETTING_LOCK_ID)

    def test_same_single_tap_token_is_idempotent(self):
        from .services.water_records import issue_water_cup_token

        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        self._add(token=token)
        self._add(token=token)
        self.assertEqual(WaterRecord.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 1)

    def test_cancel_removes_only_one_record_and_writes_delete_history(self):
        self.permission.delete_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("delete_permission",))
        self._add()
        self._add()
        records = list(WaterRecord.objects.order_by("pk"))
        response = self.client.post(
            f"/staff/water-records/{self.facility_user.pk}/{records[0].pk}/cancel/"
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(WaterRecord.objects.filter(pk=records[0].pk).exists())
        self.assertTrue(WaterRecord.objects.filter(pk=records[1].pk).exists())
        history = OperationHistory.objects.get(target_entity="No.20", operation_type="削除")
        self.assertEqual(history.change_details["before"]["cup_ml"], 200)
        self.assertIsNone(history.change_details["after"])
        summary = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")
        self.assertContains(summary, "本日の提供杯数")
        self.assertContains(summary, "推定水分量")
        self.assertContains(summary, "200mL")

    def test_record_insert_failure_does_not_leave_history(self):
        from django.db import DatabaseError
        from .services.water_records import WaterRecordOperationError, issue_water_cup_token, register_water_cup

        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        with patch("core.services.water_records.WaterRecord.objects.create", side_effect=DatabaseError("insert failed")):
            with self.assertRaises(WaterRecordOperationError):
                register_water_cup(SimpleNamespace(user=self.staff), self.facility_user.pk, token)
        self.assertEqual(WaterRecord.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 0)

    def test_cancel_audit_failure_rolls_back_deletion(self):
        from django.db import DatabaseError
        from .services.water_records import WaterRecordOperationError, cancel_water_record

        record = WaterRecord.objects.create(
            facility_user=self.facility_user,
            recorded_by=self.staff,
            cup_count=1,
            cup_ml=200,
        )
        self.permission.delete_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("delete_permission",))
        with patch("core.services.water_records._history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(WaterRecordOperationError):
                cancel_water_record(SimpleNamespace(user=self.staff), self.facility_user.pk, record.pk)
        self.assertTrue(WaterRecord.objects.filter(pk=record.pk).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 0)

    def test_create_only_permission_allows_add_but_never_exposes_summary_or_history(self):
        from .services.water_records import issue_water_cup_token

        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        today = self.client.get("/staff/today/")
        self.assertEqual(today.status_code, 200)
        self.assertNotContains(today, "推定量")
        self.assertNotContains(today, "水分記録を見る")
        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        added = self.client.post(
            f"/staff/water-records/{self.facility_user.pk}/add/",
            {"water_token": token},
        )
        self.assertEqual(added.status_code, 302)
        self.assertEqual(WaterRecord.objects.count(), 1)
        page = self.client.get(f"/staff/water-records/{self.facility_user.pk}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "水分記録の詳細入力")
        self.assertNotContains(page, "合計")
        self.assertNotContains(page, "最終水分")
        self.assertNotContains(page, "1杯（200mL/杯）")

    def test_missing_or_invalid_setting_and_inactive_no4_period_refuse_creation(self):
        from .services.water_records import issue_water_cup_token

        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        self.setting.is_active = False
        self.setting.save(update_fields=("is_active",))
        self.assertEqual(self.client.get("/staff/today/").status_code, 200)
        self.assertEqual(
            self.client.post(
                f"/staff/water-records/{self.facility_user.pk}/add/",
                {"water_token": token},
            ).status_code,
            302,
        )
        self.assertEqual(WaterRecord.objects.count(), 0)
        self.setting.is_active = True
        self.setting.setting_value = "0"
        self.setting.save(update_fields=("is_active", "setting_value"))
        self.assertEqual(WaterRecord.objects.count(), 0)
        self.setting.setting_value = "200"
        self.setting.save(update_fields=("setting_value",))
        self.facility_user.start_date = django_timezone.localdate() + timedelta(days=1)
        self.facility_user.save(update_fields=("start_date",))
        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        request = SimpleNamespace(user=self.staff)
        from .services.water_records import register_water_cup
        from .services.water_records import WaterRecordOperationError
        with self.assertRaises(WaterRecordOperationError):
            register_water_cup(request, self.facility_user.pk, token)
        self.assertEqual(WaterRecord.objects.count(), 0)

    def test_no29_failure_rolls_back_record(self):
        from .services.water_records import issue_water_cup_token, register_water_cup

        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        request = SimpleNamespace(user=self.staff)
        from django.db import DatabaseError
        from .services.water_records import WaterRecordOperationError
        with patch("core.services.water_records._history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(WaterRecordOperationError):
                register_water_cup(request, self.facility_user.pk, token)
        self.assertEqual(WaterRecord.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.20").count(), 0)

    def test_csrf_protects_water_write_and_cancel_is_post_only(self):
        from django.test import Client
        from .services.water_records import issue_water_cup_token

        client = Client(enforce_csrf_checks=True)
        client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier,
            "password": self.password,
        })
        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        denied = client.post(
            f"/staff/water-records/{self.facility_user.pk}/add/", {"water_token": token}
        )
        self.assertEqual(denied.status_code, 403)
        cancel_get = self.client.get(
            f"/staff/water-records/{self.facility_user.pk}/1/cancel/"
        )
        self.assertEqual(cancel_get.status_code, 405)


class WaterSettingConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="水分設定競合テストロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-WATERCONCUR1",
            password="Concurrency-Test-Password-1!",
            permission_role=self.role,
            full_name="架空の競合テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for business_function, values in (
            ("WATER_RECORD", {
                "view_permission": FunctionPermission.PermissionValue.ALLOW,
                "create_permission": FunctionPermission.PermissionValue.ALLOW,
                "edit_permission": FunctionPermission.PermissionValue.DENY,
                "delete_permission": FunctionPermission.PermissionValue.DENY,
                "confirm_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "publish_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "manage_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
            }),
            ("BATH_RECORD_SETTING", {
                "view_permission": FunctionPermission.PermissionValue.ALLOW,
                "create_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "edit_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "delete_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "confirm_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "publish_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "manage_permission": FunctionPermission.PermissionValue.ALLOW,
            }),
        ):
            FunctionPermission.objects.create(permission_role=self.role, business_function=business_function, **values)
        self.facility_user = FacilityUser.objects.create(
            full_name="架空の競合対象者",
            name_kana="カクウノキョウゴウタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=django_timezone.localdate(),
        )
        SystemSetting.objects.create(
            setting_code="WATER_CUP_STANDARD_ML",
            setting_name="水分1杯の標準換算量",
            setting_category="水分",
            setting_value="200",
            value_type="整数",
            unit="mL",
            is_active=True,
        )

    def test_setting_change_waits_for_record_snapshot_transaction(self):
        from threading import Event, Thread
        from .services.facility_operations import WATER_SETTING_LOCK_ID, save_water_cup_ml
        from .services.water_records import issue_water_cup_token, register_water_cup

        request = SimpleNamespace(user=self.staff)
        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        waiting_for_setting_lock = Event()
        finished = Event()
        worker_errors = []

        def execute_wrapper(execute, sql, params, many, context):
            if "pg_advisory_xact_lock" in sql.lower() and params and params[0] == WATER_SETTING_LOCK_ID:
                waiting_for_setting_lock.set()
            return execute(sql, params, many, context)

        def add_record():
            close_old_connections()
            try:
                with connection.execute_wrapper(execute_wrapper):
                    register_water_cup(
                        SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk)),
                        self.facility_user.pk,
                        token,
                    )
            except Exception as exc:
                worker_errors.append(exc)
            finally:
                close_old_connections()
                finished.set()

        worker = Thread(target=add_record)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WATER_SETTING_LOCK_ID])
            worker.start()
            self.assertTrue(waiting_for_setting_lock.wait(5), "record writer never attempted the shared setting lock")
            self.assertFalse(finished.wait(0.25), "record writer bypassed the setting transaction lock")
            save_water_cup_ml(request, "250")
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive(), "record writer remained blocked after setting transaction committed")
        self.assertEqual(worker_errors, [])
        record = WaterRecord.objects.get(facility_user=self.facility_user)
        self.assertEqual(record.cup_ml, 250)


class HealthMeasurementTests(TestCase):
    password = "Health-Record-Test-Password-2026!"

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="健康測定テスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-HEALTHTEST01",
            password=self.password,
            permission_role=self.role,
            full_name="架空の健康測定職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="HEALTH_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.DENY,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.target_date = django_timezone.localdate()
        self.facility_user = FacilityUser.objects.create(
            full_name="架空の健康記録対象者",
            name_kana="カクウノケンコウキロクタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.target_date,
        )
        SystemSetting.objects.create(
            setting_code="HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
            setting_name="健康記録特記事項公開初期値", setting_category="公開初期値",
            setting_value="非公開", value_type="区分", is_active=True,
        )
        SystemSetting.objects.create(
            setting_code="HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_STATUS",
            setting_name="健康記録確認コメント公開初期値", setting_category="公開初期値",
            setting_value="非公開", value_type="区分", is_active=True,
        )
        self.client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier,
            "password": self.password,
        })

    @property
    def url(self):
        return f"/staff/facility-users/{self.facility_user.pk}/health/"

    def _page_token(self, target_date=None, item="temperature"):
        target_date = target_date or self.target_date
        response = self.client.get(self.url, {"date": target_date.isoformat()})
        self.assertEqual(response.status_code, 200)
        pattern = rf'id="measurement-{re.escape(item)}"[\s\S]*?name="health_token" value="([^"]+)"'.encode("ascii")
        match = re.search(pattern, response.content)
        self.assertIsNotNone(match)
        return match.group(1).decode("ascii")

    def _post(self, *, token=None, target_date=None, fields=None, item=None, measured_time=None, measured_at=None):
        target_date = target_date or self.target_date
        fields = dict(fields or {})
        item_by_field = {
            "temperature": "temperature",
            "systolic_blood_pressure": "blood_pressure",
            "diastolic_blood_pressure": "blood_pressure",
            "pulse": "pulse", "oxygen_saturation": "oxygen_saturation",
            "weight": "weight", "height": "height",
        }
        groups = {item_by_field[name] for name in fields if name in item_by_field}
        item = item or (next(iter(groups)) if len(groups) == 1 else "temperature")
        if not fields:
            fields = {"temperature": "36.5"}
        token = token or self._page_token(target_date, item=item)
        payload = {
            "target_date": target_date.isoformat(),
            "health_token": token,
            "health_action": "register_measurement",
            "measurement_item": item,
            "measured_time": (
                django_timezone.localtime().strftime("%H:%M")
                if measured_time is None else measured_time
            ),
            "selected_fields": [
                field for field, item_name in item_by_field.items() if item_name == item
            ],
        }
        if measured_at is not None:
            payload.pop("measured_time")
            payload["measured_at"] = measured_at
        payload.update(fields or {})
        return self.client.post(self.url, payload)

    def test_v11_renders_six_unique_cards_and_unselected_dial_initial_positions(self):
        from pathlib import Path

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        rendered = response.content.decode("utf-8")
        self.assertEqual(len(response.context["measurement_cards"]), 6)
        self.assertEqual(rendered.count('data-open-dialog="measurement-'), 6)
        self.assertEqual(rendered.count('<dialog class="hl-dialog"'), 6)
        self.assertNotIn("<sub>SpO₂</sub>", rendered)
        theme_css = Path(__file__).parent / "static" / "core" / "staff-health" / "staff-health-theme.css"
        self.assertIn(
            '../staff-health/decor/header-wave-health.svg',
            theme_css.read_text(encoding="utf-8"),
        )
        expected_icons = {
            "temperature": "temperature.svg", "blood_pressure": "blood-pressure.svg",
            "pulse": "pulse.svg", "oxygen_saturation": "spo2.svg",
            "weight": "weight.svg", "height": "height.svg",
        }
        for card in response.context["measurement_cards"]:
            self.assertTrue(card["icon"].endswith(expected_icons[card["key"]]))
            self.assertIn(card["icon"], rendered)
        self.assertEqual(rendered.count('data-dial-selected-marker disabled'), 7)
        self.assertEqual(rendered.count('data-save-measurement disabled'), 6)
        for initial in ('data-initial="36.5"', 'data-initial="120"', 'data-initial="80"',
                        'data-initial="70"', 'data-initial="95"', 'data-initial="65.0"',
                        'data-initial="155.0"'):
            self.assertIn(initial, rendered)

    def test_v13_person_toolbar_uses_unlabeled_responsive_rows_and_tenth_unit_dials(self):
        from pathlib import Path

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        rendered = response.content.decode("utf-8")
        self.assertIn('<div class="hl-person"><img', rendered)
        self.assertNotIn("<small>利用者</small>", rendered)
        self.assertNotIn("<small>対象日</small>", rendered)
        self.assertIn('data-initial="65.0" data-step="0.1" data-scale="10"', rendered)
        self.assertIn('data-initial="155.0" data-step="0.1" data-scale="10"', rendered)
        self.assertIn('step="0.1" data-dial-input', rendered)
        static_dir = Path(__file__).parent / "static" / "core" / "staff-health"
        css = (static_dir / "staff-health-theme.css").read_text(encoding="utf-8")
        self.assertIn("grid-template-rows:auto auto auto", css)
        self.assertIn("env(safe-area-inset-bottom)", css)
        self.assertIn(".hl-form-body{min-height:0;flex:1 1 auto;overflow-y:auto", css)
        self.assertIn(".hl-dialog-actions{position:sticky;bottom:0", css)
        self.assertIn("max-height:96dvh", css)

    def test_v14_closed_measurement_dialogs_are_hidden_and_only_failed_item_reopens(self):
        from pathlib import Path

        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        rendered = page.content.decode("utf-8")
        self.assertEqual(rendered.count('<dialog class="hl-dialog"'), 6)
        self.assertNotIn("data-open-on-load", rendered)
        self.assertEqual(rendered.count('class="hl-dialog-actions"'), 6)
        expected_dials = {
            "temperature": {"temperature"},
            "blood_pressure": {"systolic_blood_pressure", "diastolic_blood_pressure"},
            "pulse": {"pulse"},
            "oxygen_saturation": {"oxygen_saturation"},
            "weight": {"weight"},
            "height": {"height"},
        }
        for item, fields in expected_dials.items():
            with self.subTest(item=item):
                dialog = re.search(
                    rf'<dialog class="hl-dialog" id="measurement-{item}"[\s\S]*?</dialog>', rendered,
                )
                self.assertIsNotNone(dialog)
                self.assertEqual(
                    set(re.findall(r'data-field-name="([a-z_]+)"', dialog.group(0))), fields,
                )
                self.assertEqual(dialog.group(0).count('class="hl-dialog-actions"'), 1)

        response = self._post(fields={"height": "164.97"})
        self.assertEqual(response.status_code, 200)
        reopened = response.content.decode("utf-8")
        self.assertEqual(reopened.count('data-open-on-load="true"'), 1)
        height_dialog = re.search(r'<dialog class="hl-dialog" id="measurement-height"[\s\S]*?</dialog>', reopened)
        self.assertIsNotNone(height_dialog)
        self.assertIn('data-open-on-load="true"', height_dialog.group(0))
        self.assertContains(response, "身長は0.1cm単位で入力してください。")
        css = (Path(__file__).parent / "static" / "core" / "staff-health" / "staff-health-theme.css").read_text(encoding="utf-8")
        javascript = (Path(__file__).parent / "static" / "core" / "staff-health" / "staff-health.js").read_text(encoding="utf-8")
        self.assertIn(".hl-dialog:not([open]){display:none}", css)
        self.assertIn(".hl-dialog[open]{display:flex;flex-direction:column}", css)
        self.assertNotIn(".hl-dialog{display:flex", css)
        self.assertIn("dialog.showModal()", javascript)
        self.assertIn("resetDials.forEach((resetDial) => resetDial())", javascript)

    def test_v14_today_previous_and_existing_next_date_actions_keep_their_conditions(self):
        from pathlib import Path

        today_page = self.client.get(self.url)
        self.assertEqual(today_page.status_code, 200)
        today_html = today_page.content.decode("utf-8")
        self.assertIn('<span class="hl-date-current" aria-current="date">当日</span>', today_html)
        self.assertIn('>前日</a>', today_html)
        self.assertNotIn("hl-day-tag", today_html)

        yesterday = self.target_date - timedelta(days=1)
        self.facility_user.start_date = yesterday - timedelta(days=1)
        self.facility_user.save(update_fields=("start_date",))
        yesterday_page = self.client.get(self.url, {"date": yesterday.isoformat()})
        self.assertEqual(yesterday_page.status_code, 200)
        yesterday_html = yesterday_page.content.decode("utf-8")
        self.assertIn(f'href="?date={self.target_date.isoformat()}">当日</a>', yesterday_html)
        self.assertIn(f'href="?date={(yesterday - timedelta(days=1)).isoformat()}">前日</a>', yesterday_html)
        self.assertNotIn(f'href="?date={self.target_date.isoformat()}">翌日</a>', yesterday_html)

        two_days_ago = yesterday - timedelta(days=1)
        older_page = self.client.get(self.url, {"date": two_days_ago.isoformat()})
        self.assertEqual(older_page.status_code, 200)
        older_html = older_page.content.decode("utf-8")
        self.assertIn(f'href="?date={self.target_date.isoformat()}">当日</a>', older_html)
        self.assertIn(f'href="?date={yesterday.isoformat()}">翌日</a>', older_html)
        self.assertIn(".hl-date-nav a,.hl-date-nav .hl-date-current{box-sizing:border-box;width:100%;min-width:0;min-height:48px", (Path(__file__).parent / "static" / "core" / "staff-health" / "staff-health-theme.css").read_text(encoding="utf-8"))

    def test_v12_all_modals_use_time_only_and_default_current_time_for_today(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        rendered = response.content.decode("utf-8")
        self.assertEqual(rendered.count('type="time" name="measured_time" required'), 6)
        self.assertNotIn('name="measured_at"', rendered)
        self.assertNotIn('type="datetime-local"', rendered)
        self.assertIn(f'<time datetime="{self.target_date.isoformat()}">', rendered)
        times = re.findall(r'type="time" name="measured_time" required value="([^"]*)"', rendered)
        self.assertEqual(times, [response.context["now"].strftime("%H:%M")] * 6)

    def test_v12_past_day_does_not_default_current_time(self):
        past_date = self.target_date - timedelta(days=1)
        self.facility_user.start_date = past_date - timedelta(days=1)
        self.facility_user.save(update_fields=("start_date",))
        response = self.client.get(self.url, {"date": past_date.isoformat()})
        self.assertEqual(response.status_code, 200)
        rendered = response.content.decode("utf-8")
        times = re.findall(r'type="time" name="measured_time" required value="([^"]*)"', rendered)
        self.assertEqual(times, [""] * 6)

    def test_v12_target_date_and_time_are_combined_in_facility_timezone_at_day_boundary(self):
        response = self._post(fields={"temperature": "36.5"}, measured_time="00:10")
        self.assertEqual(response.status_code, 302)
        measurement = HealthMeasurementRecord.objects.get()
        local_measured_at = django_timezone.localtime(measurement.measured_at)
        self.assertEqual(local_measured_at.date(), self.target_date)
        self.assertEqual(local_measured_at.strftime("%H:%M"), "00:10")
        self.assertEqual(measurement.measured_at.astimezone(timezone.utc).date(), self.target_date - timedelta(days=1))

    def test_v12_invalid_time_is_rejected_without_partial_records_or_history(self):
        before_history_count = OperationHistory.objects.count()
        for value in ("25:90", ""):
            with self.subTest(measured_time=value):
                response = self._post(fields={"temperature": "36.5"}, measured_time=value)
                self.assertEqual(response.status_code, 200)
                if value:
                    self.assertTrue(response.context["form"].errors.get("measured_time"))
                else:
                    self.assertTrue(response.context["form"].non_field_errors())
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())
        self.assertEqual(OperationHistory.objects.count(), before_history_count)

    def test_v12_tampered_post_target_date_cannot_rebind_the_signed_item_token(self):
        token = self._page_token(target_date=self.target_date)
        before_history_count = OperationHistory.objects.count()
        for tampered_date in ((self.target_date + timedelta(days=1)).isoformat(), "not-a-date"):
            with self.subTest(target_date=tampered_date):
                response = self.client.post(self.url, {
                    "target_date": tampered_date,
                    "health_action": "register_measurement",
                    "measurement_item": "temperature",
                    "health_token": token,
                    "measured_time": "12:40",
                    "selected_fields": ["temperature"],
                    "temperature": "36.5",
                })
                self.assertEqual(response.status_code, 403)
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())
        self.assertEqual(OperationHistory.objects.count(), before_history_count)

    def test_item_registration_requires_explicit_dial_or_direct_selection_marker(self):
        token = self._page_token(item="temperature")
        response = self.client.post(self.url, {
            "target_date": self.target_date.isoformat(), "health_action": "register_measurement",
            "measurement_item": "temperature", "health_token": token,
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "temperature": "36.5",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "明示的に選択")
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())

    def test_v12_legacy_datetime_with_different_local_date_is_rejected_without_partial_records(self):
        measured_at = django_timezone.make_aware(
            datetime.combine(self.target_date - timedelta(days=1), datetime.min.time()).replace(hour=23, minute=50)
        ).strftime("%Y-%m-%dT%H:%M")
        before_history_count = OperationHistory.objects.count()
        response = self._post(fields={"temperature": "36.5"}, measured_at=measured_at)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "測定日と対象日が一致していません。対象日を確認してください。")
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())
        self.assertEqual(OperationHistory.objects.count(), before_history_count)

    def test_v12_matching_legacy_datetime_remains_supported(self):
        measured_at = django_timezone.make_aware(
            datetime.combine(self.target_date, datetime.min.time()).replace(hour=12, minute=40)
        ).strftime("%Y-%m-%dT%H:%M")
        response = self._post(fields={"temperature": "36.5"}, measured_at=measured_at)
        self.assertEqual(response.status_code, 302)
        measurement = HealthMeasurementRecord.objects.get()
        self.assertEqual(django_timezone.localtime(measurement.measured_at).date(), self.target_date)
        self.assertEqual(django_timezone.localtime(measurement.measured_at).strftime("%H:%M"), "12:40")

    def test_v12_service_rejects_mismatched_local_date_before_any_no16_no17_or_no29_write(self):
        from types import SimpleNamespace
        from core.services.health_records import (
            HealthRecordOperationError,
            issue_health_measurement_token,
            register_health_measurement,
        )

        wrong_date_time = django_timezone.make_aware(
            datetime.combine(self.target_date - timedelta(days=1), datetime.min.time()).replace(hour=23, minute=50)
        )
        token = issue_health_measurement_token(
            actor_id=self.staff.pk,
            facility_user_id=self.facility_user.pk,
            target_date=self.target_date,
        )
        before_history_count = OperationHistory.objects.count()
        with self.assertRaisesRegex(HealthRecordOperationError, "測定日と対象日が一致していません"):
            register_health_measurement(
                SimpleNamespace(user=self.staff), self.facility_user.pk, self.target_date,
                {"measured_at": wrong_date_time, "temperature": Decimal("36.5")}, token,
            )
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())
        self.assertEqual(OperationHistory.objects.count(), before_history_count)

    def test_v13_new_height_and_weight_registration_rejects_non_tenth_precision_without_partial_writes(self):
        before_history_count = OperationHistory.objects.count()
        for field_name, value, message in (
            ("height", "164.97", "身長は0.1cm単位で入力してください。"),
            ("weight", "65.23", "体重は0.1kg単位で入力してください。"),
        ):
            with self.subTest(field=field_name, value=value):
                response = self._post(fields={field_name: value})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
                self.assertFalse(HealthRecord.objects.exists())
                self.assertFalse(HealthMeasurementRecord.objects.exists())
                self.assertEqual(OperationHistory.objects.count(), before_history_count)

    def test_v13_health_measurement_service_rejects_non_tenth_precision_before_any_write(self):
        from types import SimpleNamespace
        from core.services.health_records import (
            HealthRecordOperationError,
            issue_health_measurement_token,
            register_health_measurement,
        )

        before_history_count = OperationHistory.objects.count()
        for field_name, value, message in (
            ("weight", Decimal("65.23"), "体重は0.1kg単位で入力してください。"),
            ("height", Decimal("164.97"), "身長は0.1cm単位で入力してください。"),
        ):
            token = issue_health_measurement_token(
                actor_id=self.staff.pk, facility_user_id=self.facility_user.pk, target_date=self.target_date,
            )
            with self.subTest(field=field_name, value=value):
                with self.assertRaisesRegex(HealthRecordOperationError, message):
                    register_health_measurement(
                        SimpleNamespace(user=self.staff), self.facility_user.pk, self.target_date,
                        {"measured_at": django_timezone.now(), field_name: value}, token,
                    )
                self.assertFalse(HealthRecord.objects.exists())
                self.assertFalse(HealthMeasurementRecord.objects.exists())
                self.assertEqual(OperationHistory.objects.count(), before_history_count)

    def test_v13_existing_two_decimal_measurement_remains_visible_without_mutation(self):
        record = HealthRecord.objects.create(facility_user=self.facility_user, target_date=self.target_date)
        measured = HealthMeasurementRecord.objects.create(
            health_record=record,
            measured_at=django_timezone.make_aware(datetime.combine(self.target_date, datetime.min.time())),
            measured_by=self.staff,
            height=Decimal("164.97"),
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "164.97")
        measured.refresh_from_db()
        self.assertEqual(measured.height, Decimal("164.97"))

    def test_no16_and_no17_have_approved_attribute_counts_and_constraints(self):
        from django.db.models import BigAutoField

        self.assertEqual(len(HealthRecord._meta.fields), 21)
        self.assertEqual(len(HealthMeasurementRecord._meta.fields), 14)
        self.assertIsInstance(HealthRecord._meta.pk, BigAutoField)
        self.assertIsInstance(HealthMeasurementRecord._meta.pk, BigAutoField)
        self.assertTrue(HealthRecord._meta.get_field("facility_user").remote_field.on_delete.__name__ == "PROTECT")
        self.assertTrue(HealthMeasurementRecord._meta.get_field("health_record").remote_field.on_delete.__name__ == "PROTECT")
        self.assertEqual(HealthMeasurementRecord._meta.get_field("adopted_history").default, False)

    def test_bulk_adoption_candidate_times_use_local_timezone_without_changing_ids_or_records(self):
        self.target_date = date(2026, 11, 12)
        self.facility_user.start_date = date(2026, 11, 1)
        self.facility_user.save(update_fields=("start_date", "updated_at"))
        self.permission.confirm_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("confirm_permission",))

        record = HealthRecord.objects.create(facility_user=self.facility_user, target_date=self.target_date)
        first = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=datetime(2026, 11, 12, 1, tzinfo=timezone.utc),
            measured_by=self.staff, temperature=Decimal("36.5"),
            systolic_blood_pressure=120, diastolic_blood_pressure=80, pulse=72, oxygen_saturation=98,
        )
        second = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=datetime(2026, 11, 12, 2, tzinfo=timezone.utc),
            measured_by=self.staff, pulse=71,
        )
        audit_count = OperationHistory.objects.count()

        response = self.client.get(self.url, {"date": self.target_date.isoformat()})

        self.assertEqual(response.status_code, 200)
        labels = [candidate["label"] for candidate in response.context["bulk_candidates"]]
        self.assertTrue(any(label.startswith("10:00 No.17 #") for label in labels), labels)
        self.assertTrue(any(label.startswith("11:00 No.17 #") for label in labels), labels)
        self.assertContains(response, "2026-11-12 10:00")
        candidate_ids = {candidate["value"].split("|", 3)[1] for candidate in response.context["bulk_candidates"]}
        self.assertEqual(candidate_ids, {str(first.pk), str(second.pk)})
        first.refresh_from_db()
        self.assertEqual(first.measured_at, datetime(2026, 11, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(OperationHistory.objects.count(), audit_count)

    def test_registration_creates_no16_no17_and_audits_atomically_without_adoption(self):
        response = self._post(fields={"temperature": "36.5"})
        self.assertEqual(response.status_code, 302)
        health_record = HealthRecord.objects.get(facility_user=self.facility_user, target_date=self.target_date)
        measurement = HealthMeasurementRecord.objects.get(health_record=health_record)
        self.assertEqual(health_record.confirmation_status, HealthRecord.ConfirmationStatus.UNCONFIRMED)
        self.assertEqual(health_record.special_note_publish_status, HealthRecord.PublishStatus.PRIVATE)
        self.assertEqual(health_record.confirmation_comment_publish_status, HealthRecord.PublishStatus.PRIVATE)
        self.assertIsNone(health_record.confirmed_temperature)
        self.assertIsNone(health_record.confirmed_blood_pressure_source_id)
        self.assertFalse(measurement.adopted_history)
        histories = OperationHistory.objects.filter(target_entity__in=("No.16", "No.17")).order_by("target_entity")
        self.assertEqual(histories.count(), 2)
        self.assertEqual(set(histories.values_list("target_entity", flat=True)), {"No.16", "No.17"})
        self.assertTrue(all(h.actor_id == self.staff.pk for h in histories))
        audit_rows = list(histories)
        self.assertEqual(len({row.change_details["request_nonce"] for row in audit_rows}), 1)
        measurement_audit = next(row for row in audit_rows if row.target_entity == "No.17")
        self.assertEqual(measurement_audit.change_details["after"]["temperature"], "36.5")
        self.assertIsNone(measurement.systolic_blood_pressure)

    def test_no16_no17_registration_is_rejected_on_same_day_closure_without_history(self):
        FacilityCalendar.objects.create(target_date=self.target_date, day_type=FacilityCalendar.DayType.CLOSED)
        response = self._post(fields={"systolic_blood_pressure": "120", "diastolic_blood_pressure": "80"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "施設休業日のため、記録できません。")
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.16", "No.17")).exists())

    def test_repeat_measurements_share_no16_and_keep_confirmed_values_unchanged(self):
        self._post()
        health_record = HealthRecord.objects.get()
        health_record.confirmed_temperature = "37.0"
        health_record.confirmation_status = HealthRecord.ConfirmationStatus.CONFIRMED
        health_record.save(update_fields=("confirmed_temperature", "confirmation_status", "updated_at"))
        self._post(fields={"temperature": "37.2"})
        self.assertEqual(HealthRecord.objects.count(), 1)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 2)
        health_record.refresh_from_db()
        self.assertEqual(health_record.confirmed_temperature, Decimal("37.0"))
        self.assertEqual(health_record.confirmation_status, HealthRecord.ConfirmationStatus.CONFIRMED)

    def test_each_modal_registers_only_its_selected_item_and_blood_pressure_as_a_pair(self):
        cases = (
            ("temperature", {"temperature": "36.4"}, {"temperature": Decimal("36.4")}),
            ("blood_pressure", {"systolic_blood_pressure": "124", "diastolic_blood_pressure": "76"},
             {"systolic_blood_pressure": 124, "diastolic_blood_pressure": 76}),
            ("pulse", {"pulse": "68"}, {"pulse": 68}),
            ("oxygen_saturation", {"oxygen_saturation": "97"}, {"oxygen_saturation": 97}),
            ("weight", {"weight": "48.20"}, {"weight": Decimal("48.20")}),
            ("height", {"height": "154.00"}, {"height": Decimal("154.00")}),
        )
        for item, fields, expected in cases:
            with self.subTest(item=item):
                response = self._post(item=item, fields=fields)
                self.assertEqual(response.status_code, 302)
                measurement = HealthMeasurementRecord.objects.order_by("-pk").first()
                self.assertIsNotNone(measurement)
                for field in ("temperature", "systolic_blood_pressure", "diastolic_blood_pressure",
                              "pulse", "oxygen_saturation", "weight", "height"):
                    actual = getattr(measurement, field)
                    if field in expected:
                        self.assertEqual(actual, expected[field])
                    else:
                        self.assertIsNone(actual)
        self.assertEqual(HealthRecord.objects.count(), 1)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 6)

    def test_item_registration_rejects_extra_measurement_fields_without_saving(self):
        response = self.client.post(self.url, {
            "target_date": self.target_date.isoformat(),
            "health_action": "register_measurement", "measurement_item": "temperature",
            "health_token": self._page_token(item="temperature"),
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "temperature": "36.5", "pulse": "72",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "選択した項目以外の測定値が含まれています")
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())

    def test_measurement_item_token_cannot_be_reused_for_another_item(self):
        temperature_token = self._page_token()
        response = self.client.post(self.url, {
            "target_date": self.target_date.isoformat(),
            "health_action": "register_measurement", "measurement_item": "pulse",
            "health_token": temperature_token,
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "pulse": "72",
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())

    def test_measurement_item_token_cannot_be_reused_for_another_facility_user(self):
        other_user = FacilityUser.objects.create(
            full_name="別の健康記録対象者", name_kana="ベツノケンコウキロクタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date,
        )
        response = self.client.post(f"/staff/facility-users/{other_user.pk}/health/", {
            "target_date": self.target_date.isoformat(),
            "health_action": "register_measurement", "measurement_item": "temperature",
            "health_token": self._page_token(),
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "temperature": "36.5",
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(HealthRecord.objects.exists())
        self.assertFalse(HealthMeasurementRecord.objects.exists())

    def test_latest_item_value_is_distinct_from_confirmed_value_and_zero_is_measured(self):
        record = HealthRecord.objects.create(facility_user=self.facility_user, target_date=self.target_date,
                                             confirmed_temperature=Decimal("36.9"))
        HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=django_timezone.now(), measured_by=self.staff,
            temperature=Decimal("0"),
        )
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "0")
        self.assertContains(page, "36.9")
        self.assertContains(page, "測定履歴")

    def test_create_only_return_does_not_disclose_new_measurement_state(self):
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        response = self._post(fields={"temperature": "37.2"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/staff/facility-users/{self.facility_user.pk}/health/", response.url)
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "未測定")
        self.assertNotContains(page, "37.2")
        self.assertNotContains(page, "測定履歴")

    def test_same_request_token_is_idempotent_but_new_measurement_is_allowed(self):
        token = self._page_token()
        self._post(token=token)
        self._post(token=token)
        self.assertEqual(HealthRecord.objects.count(), 1)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17").count(), 1)

    def test_empty_or_incomplete_blood_pressure_is_rejected(self):
        empty = self.client.post(self.url, {
            "target_date": self.target_date.isoformat(),
            "health_token": self._page_token(item="temperature"),
            "health_action": "register_measurement",
            "measurement_item": "temperature",
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        })
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 0)
        partial = self.client.post(self.url, {
            "target_date": self.target_date.isoformat(),
            "health_token": self._page_token(item="blood_pressure"),
            "health_action": "register_measurement",
            "measurement_item": "blood_pressure",
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "systolic_blood_pressure": "120",
        })
        self.assertEqual(partial.status_code, 200)
        self.assertContains(partial, "収縮期・拡張期の両方")
        self.assertEqual(HealthMeasurementRecord.objects.count(), 0)

    def test_no29_failure_rolls_back_new_health_record_and_measurement(self):
        from django.db import DatabaseError
        from .services.health_records import HealthRecordOperationError
        from .services import health_records
        from .services.health_records import issue_health_measurement_token

        token = issue_health_measurement_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk, target_date=self.target_date,
        )
        with patch.object(health_records, "_write_history", side_effect=[None, DatabaseError("audit unavailable")]):
            with self.assertRaises(HealthRecordOperationError):
                health_records.register_health_measurement(
                    SimpleNamespace(user=self.staff), self.facility_user.pk, self.target_date,
                    {"measured_at": django_timezone.now(), "temperature": Decimal("36.5")}, token,
                )
        self.assertEqual(HealthRecord.objects.count(), 0)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity__in=("No.16", "No.17")).count(), 0)

    def test_create_only_can_register_without_viewing_health_data(self):
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "測定履歴")
        response = self._post()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 1)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertNotContains(self.client.get(self.url), "この日の測定記録はありません")

    def test_view_only_sees_history_but_no_form_and_post_is_forbidden(self):
        self.permission.create_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("create_permission",))
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "測定履歴")
        self.assertNotContains(page, "記録する")
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)

    def test_user_without_health_permission_cannot_fetch_direct_url_or_existing_health_data(self):
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.create_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission", "create_permission"))
        health_record = HealthRecord.objects.create(
            facility_user=self.facility_user,
            target_date=self.target_date,
            special_note="HEALTH-PRIVATE-MARKER",
        )
        HealthMeasurementRecord.objects.create(
            health_record=health_record,
            measured_at=django_timezone.now(),
            measured_by=self.staff,
            temperature=Decimal("36.5"),
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "HEALTH-PRIVATE-MARKER", status_code=403)
        self.assertNotContains(response, "測定履歴", status_code=403)

    def test_unauthenticated_direct_url_does_not_show_health_data(self):
        from django.test import Client

        anonymous = Client()
        response = anonymous.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("測定履歴".encode("utf-8"), response.content)

    def test_no4_outside_period_is_denied_for_get_and_save(self):
        token = self._page_token()
        self.facility_user.start_date = self.target_date + timedelta(days=1)
        self.facility_user.save(update_fields=("start_date",))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self._post(token=token).status_code, 403)
        self.assertEqual(HealthRecord.objects.count(), 0)

    def test_csrf_protects_registration(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        login_page = client.get("/staff/login/")
        login_match = re.search(rb'name="csrfmiddlewaretoken" value="([^\"]+)"', login_page.content)
        self.assertIsNotNone(login_match)
        client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier,
            "password": self.password,
            "csrfmiddlewaretoken": login_match.group(1).decode("ascii"),
        })
        health_page = client.get(self.url)
        self.assertEqual(health_page.status_code, 200)
        token_match = re.search(rb'name="health_token" value="([^\"]+)"', health_page.content)
        self.assertIsNotNone(token_match)
        denied = client.post(self.url, {
            "target_date": self.target_date.isoformat(),
            "health_token": token_match.group(1).decode("ascii"),
            "health_action": "register_measurement",
            "measurement_item": "temperature",
            "measured_at": django_timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "temperature": "36.5",
        })
        self.assertEqual(denied.status_code, 403)

    def _adoption_setup(self):
        from .services.health_records import issue_health_measurement_token, register_health_measurement

        self.permission.confirm_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("confirm_permission",))
        token = issue_health_measurement_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk, target_date=self.target_date,
        )
        register_health_measurement(
            SimpleNamespace(user=self.staff), self.facility_user.pk, self.target_date,
            {"measured_at": django_timezone.now(), "temperature": Decimal("37.1"),
             "systolic_blood_pressure": 120, "diastolic_blood_pressure": 80,
             "pulse": 72, "oxygen_saturation": 97},
            token,
        )
        return HealthRecord.objects.get(facility_user=self.facility_user, target_date=self.target_date), HealthMeasurementRecord.objects.get()

    def _adopt(self, record, measurement, group):
        from .services.health_records import adopt_health_measurement, issue_health_adoption_token
        token = issue_health_adoption_token(actor_id=self.staff.pk, health_record=record, measurement=measurement, group=group)
        return adopt_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                                        measurement_id=measurement.pk, group=group, token=token)

    def test_four_groups_adopt_independently_then_derive_overall_confirmed(self):
        record, measurement = self._adoption_setup()
        self._adopt(record, measurement, "temperature")
        record.refresh_from_db()
        measurement.refresh_from_db()
        self.assertEqual(record.confirmation_status, HealthRecord.ConfirmationStatus.UNCONFIRMED)
        self.assertEqual(record.confirmed_temperature, Decimal("37.1"))
        self.assertIsNone(record.confirmed_pulse)
        record.refresh_from_db()
        measurement.refresh_from_db()
        self._adopt(record, measurement, "blood_pressure")
        record.refresh_from_db()
        self.assertEqual((record.confirmed_systolic_blood_pressure, record.confirmed_diastolic_blood_pressure), (120, 80))
        self.assertEqual(record.confirmed_blood_pressure_source_id, measurement.pk)
        record.refresh_from_db()
        measurement.refresh_from_db()
        self._adopt(record, measurement, "pulse")
        record.refresh_from_db()
        measurement.refresh_from_db()
        self._adopt(record, measurement, "oxygen_saturation")
        record.refresh_from_db()
        measurement.refresh_from_db()
        self.assertEqual(record.confirmation_status, HealthRecord.ConfirmationStatus.CONFIRMED)
        self.assertEqual(record.confirmed_by_id, self.staff.pk)
        self.assertIsNotNone(record.confirmed_at)
        self.assertTrue(measurement.adopted_history)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16", operation_type="確認").count(), 4)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17", operation_type="確認").count(), 1)
        self.assertEqual({h.change_details["after"]["group"] for h in OperationHistory.objects.filter(target_entity="No.16", operation_type="確認")},
                         {"temperature", "blood_pressure", "pulse", "oxygen_saturation"})

    def test_adoption_rejects_other_parent_and_stale_resubmission_without_partial_changes(self):
        from .services.health_records import HealthRecordOperationError, issue_health_adoption_token, adopt_health_measurement
        record, measurement = self._adoption_setup()
        other_user = FacilityUser.objects.create(full_name="別対象", name_kana="ベツタイショウ", care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date)
        other_record = HealthRecord.objects.create(facility_user=other_user, target_date=self.target_date)
        token = issue_health_adoption_token(actor_id=self.staff.pk, health_record=record, measurement=measurement, group="temperature")
        with self.assertRaises(HealthRecordOperationError):
            adopt_health_measurement(SimpleNamespace(user=self.staff), health_record_id=other_record.pk,
                                     measurement_id=measurement.pk, group="temperature", token=token)
        self.assertIsNone(record.confirmed_temperature)
        self._adopt(record, measurement, "temperature")
        with self.assertRaises(HealthRecordOperationError):
            adopt_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                                     measurement_id=measurement.pk, group="temperature", token=token)
        measurement.refresh_from_db()
        self.assertTrue(measurement.adopted_history)

    def test_no17_history_label_distinguishes_current_past_and_never_adopted(self):
        from .services.health_records import measurement_adoption_label
        record, original = self._adoption_setup()
        self.assertEqual(measurement_adoption_label(record, original), "未採用")
        self._adopt(record, original, "temperature")
        record.refresh_from_db()
        original.refresh_from_db()
        self.assertEqual(measurement_adoption_label(record, original), "現在採用中")
        replacement = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=django_timezone.now(), measured_by=self.staff,
            temperature=Decimal("37.2"),
        )
        self._adopt(record, replacement, "temperature")
        record.refresh_from_db()
        original.refresh_from_db()
        self.assertEqual(measurement_adoption_label(record, original), "過去に採用")
        self.assertEqual(measurement_adoption_label(record, replacement), "現在採用中")

    def test_no29_failure_rolls_back_no16_and_no17_adoption(self):
        from django.db import DatabaseError
        from .services import health_records
        from .services.health_records import HealthRecordOperationError
        record, measurement = self._adoption_setup()
        with patch.object(health_records, "_history", side_effect=[None, DatabaseError("audit unavailable")]):
            with self.assertRaises(HealthRecordOperationError):
                self._adopt(record, measurement, "temperature")
        record.refresh_from_db()
        measurement.refresh_from_db()
        self.assertIsNone(record.confirmed_temperature)
        self.assertFalse(measurement.adopted_history)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16", operation_type="確認").count(), 0)

    def test_bulk_adoption_uses_selected_groups_and_excludes_currently_flagged_values(self):
        from .services.health_records import (HealthRecordOperationError, bulk_adopt_health_measurements,
                                               issue_health_adoption_token)
        record, measurement = self._adoption_setup()
        SystemSetting.objects.create(setting_code="健康_体温_下限", setting_name="体温下限", setting_category="健康測定",
                                     setting_value="37.1", value_type="数値", unit="℃", is_active=True)
        pulse_token = issue_health_adoption_token(actor_id=self.staff.pk, health_record=record, measurement=measurement, group="pulse")
        with self.assertRaises(HealthRecordOperationError):
            bulk_adopt_health_measurements(SimpleNamespace(user=self.staff), [
                (record.pk, measurement.pk, "temperature", issue_health_adoption_token(
                    actor_id=self.staff.pk, health_record=record, measurement=measurement, group="temperature"))
            ])
        # A non-flagged group can still be explicitly selected in the same transaction.
        count = bulk_adopt_health_measurements(SimpleNamespace(user=self.staff), [
            (record.pk, measurement.pk, "pulse", pulse_token),
        ])
        self.assertEqual(count, 1)
        record.refresh_from_db()
        measurement.refresh_from_db()
        self.assertEqual(record.confirmed_pulse, 72)
        self.assertIsNone(record.confirmed_temperature)
        self.assertTrue(measurement.adopted_history)

    def test_bulk_adoption_creates_one_no16_history_per_record_with_all_group_changes(self):
        from .services.health_records import bulk_adopt_health_measurements, issue_health_adoption_token
        record, measurement = self._adoption_setup()
        selections = [
            (record.pk, measurement.pk, group, issue_health_adoption_token(
                actor_id=self.staff.pk, health_record=record, measurement=measurement, group=group))
            for group in ("temperature", "pulse")
        ]
        bulk_adopt_health_measurements(SimpleNamespace(user=self.staff), selections)
        histories = OperationHistory.objects.filter(target_entity="No.16", target_record_id=str(record.pk),
                                                     operation_type=OperationHistory.OperationType.CONFIRM)
        self.assertEqual(histories.count(), 1)
        audit = histories.get().change_details
        self.assertEqual(set(audit["before"]["groups"]), {"temperature", "pulse"})
        self.assertEqual(set(audit["after"]["groups"]), {"temperature", "pulse"})
        self.assertEqual(len(audit["request_nonces"]), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17", target_record_id=str(measurement.pk),
                                                          operation_type=OperationHistory.OperationType.CONFIRM).count(), 1)

    def test_bulk_adoption_rejects_replay_of_nonrepresentative_nonce_without_changes(self):
        from django.core import signing
        from .services.health_records import (HEALTH_ADOPTION_SALT, HealthRecordOperationError,
            bulk_adopt_health_measurements, issue_health_adoption_token)
        record, measurement = self._adoption_setup()
        temperature_token = issue_health_adoption_token(
            actor_id=self.staff.pk, health_record=record, measurement=measurement, group="temperature")
        pulse_token = issue_health_adoption_token(
            actor_id=self.staff.pk, health_record=record, measurement=measurement, group="pulse")
        selections = [
            (record.pk, measurement.pk, "temperature", temperature_token),
            (record.pk, measurement.pk, "pulse", pulse_token),
        ]
        bulk_adopt_health_measurements(SimpleNamespace(user=self.staff), selections)
        record.refresh_from_db(); measurement.refresh_from_db()
        no16_before = (
            record.confirmed_temperature, record.confirmed_systolic_blood_pressure,
            record.confirmed_diastolic_blood_pressure, record.confirmed_pulse,
            record.confirmed_oxygen_saturation, record.confirmed_temperature_source_id,
            record.confirmed_blood_pressure_source_id, record.confirmed_pulse_source_id,
            record.confirmed_oxygen_saturation_source_id, record.confirmation_status,
            record.confirmed_by_id, record.confirmed_at,
        )
        no17_before = (
            measurement.measured_at, measurement.measured_by_id, measurement.temperature,
            measurement.systolic_blood_pressure, measurement.diastolic_blood_pressure,
            measurement.pulse, measurement.oxygen_saturation, measurement.weight,
            measurement.height, measurement.adopted_history,
        )
        history_count_before = OperationHistory.objects.filter(target_entity__in=("No.16", "No.17")).count()
        aggregate = OperationHistory.objects.get(target_entity="No.16", target_record_id=str(record.pk),
                                                 operation_type=OperationHistory.OperationType.CONFIRM)
        self.assertEqual(aggregate.change_details["request_nonce"],
                         aggregate.change_details["request_nonces"][0])
        self.assertEqual(aggregate.change_details["request_nonces"][1],
                         signing.loads(pulse_token, salt=HEALTH_ADOPTION_SALT)["nonce"])

        with self.assertRaisesMessage(HealthRecordOperationError, "一括確認に含まれる操作がすでに処理されています"):
            bulk_adopt_health_measurements(SimpleNamespace(user=self.staff), [selections[1]])

        record.refresh_from_db(); measurement.refresh_from_db()
        no16_after = (
            record.confirmed_temperature, record.confirmed_systolic_blood_pressure,
            record.confirmed_diastolic_blood_pressure, record.confirmed_pulse,
            record.confirmed_oxygen_saturation, record.confirmed_temperature_source_id,
            record.confirmed_blood_pressure_source_id, record.confirmed_pulse_source_id,
            record.confirmed_oxygen_saturation_source_id, record.confirmation_status,
            record.confirmed_by_id, record.confirmed_at,
        )
        no17_after = (
            measurement.measured_at, measurement.measured_by_id, measurement.temperature,
            measurement.systolic_blood_pressure, measurement.diastolic_blood_pressure,
            measurement.pulse, measurement.oxygen_saturation, measurement.weight,
            measurement.height, measurement.adopted_history,
        )
        self.assertEqual(no16_after, no16_before)
        self.assertEqual(no17_after, no17_before)
        self.assertEqual(OperationHistory.objects.filter(target_entity__in=("No.16", "No.17")).count(),
                         history_count_before)

    def _operation_token(self, record, measurement, operation):
        from .services.health_records import issue_health_record_operation_token
        return issue_health_record_operation_token(actor_id=self.staff.pk, health_record=record,
                                                  measurement=measurement, operation=operation)

    def test_unadopted_measurement_correction_uses_edit_only_and_audits(self):
        from .services.health_records import correct_health_measurement
        self.permission.edit_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("edit_permission", "confirm_permission"))
        self._post(fields={"temperature": "36.5"})
        record, measurement = HealthRecord.objects.get(), HealthMeasurementRecord.objects.get()
        measured_at, record_value, record_updated_at = measurement.measured_at, record.confirmed_temperature, record.updated_at
        record_history_count = OperationHistory.objects.filter(target_entity="No.16").count()
        correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=measurement.pk, token=self._operation_token(record, measurement, "correct"),
            values={"temperature": Decimal("36.8")}, reason="")
        measurement.refresh_from_db(); record.refresh_from_db()
        self.assertEqual(measurement.temperature, Decimal("36.8"))
        self.assertEqual(measurement.measured_at, measured_at)
        self.assertEqual(record.confirmed_temperature, record_value)
        self.assertEqual(record.updated_at, record_updated_at)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16").count(), record_history_count)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17", operation_type="変更").count(), 1)

    def test_correction_rejects_stale_snapshot_and_unpaired_blood_pressure(self):
        from .services.health_records import HealthRecordOperationError, correct_health_measurement
        self.permission.edit_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("edit_permission",))
        self._post()
        record, measurement = HealthRecord.objects.get(), HealthMeasurementRecord.objects.get()
        token = self._operation_token(record, measurement, "correct")
        with self.assertRaises(HealthRecordOperationError):
            correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token, values={"systolic_blood_pressure": 120}, reason="")
        measurement.temperature = Decimal("37.0")
        measurement.save(update_fields=("temperature", "updated_at"))
        with self.assertRaises(HealthRecordOperationError):
            correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token, values={"temperature": Decimal("36.8")}, reason="")
        measurement.refresh_from_db()
        self.assertEqual(measurement.temperature, Decimal("37.0"))

    def test_correction_audit_failure_rolls_back_measurement_and_no16(self):
        from django.db import DatabaseError
        from .services import health_records
        from .services.health_records import HealthRecordOperationError, correct_health_measurement
        self.permission.edit_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("edit_permission",))
        self._post()
        record, measurement = HealthRecord.objects.get(), HealthMeasurementRecord.objects.get()
        token = self._operation_token(record, measurement, "correct")
        with patch.object(health_records, "_history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(HealthRecordOperationError):
                correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                    measurement_id=measurement.pk, token=token,
                    values={"temperature": Decimal("38.0")}, reason="訂正")
        measurement.refresh_from_db(); record.refresh_from_db()
        self.assertEqual(measurement.temperature, Decimal("36.5"))
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17", operation_type="変更").count(), 0)

    def test_replacement_rejects_measurement_from_another_no16(self):
        from .services.health_records import HealthRecordOperationError, change_health_measurement_source
        record, original = self._adoption_setup()
        self._adopt(record, original, "temperature")
        record.refresh_from_db(); original.refresh_from_db()
        other_user = FacilityUser.objects.create(full_name="別対象", name_kana="ベツタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date)
        other_record = HealthRecord.objects.create(facility_user=other_user, target_date=self.target_date)
        replacement = HealthMeasurementRecord.objects.create(health_record=other_record,
            measured_at=django_timezone.now(), measured_by=self.staff, temperature=Decimal("38.0"))
        with self.assertRaises(HealthRecordOperationError):
            change_health_measurement_source(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=original.pk, group="temperature", action="replace",
                token=self._operation_token(record, original, "replace"), replacement_id=replacement.pk)
        record.refresh_from_db()
        self.assertEqual(record.confirmed_temperature_source_id, original.pk)

    def test_currently_adopted_correction_requires_both_permissions_reason_and_syncs_no16(self):
        from .services.health_records import HealthRecordOperationError, correct_health_measurement
        record, measurement = self._adoption_setup()
        self._adopt(record, measurement, "temperature")
        record.refresh_from_db(); measurement.refresh_from_db()
        self.permission.edit_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.confirm_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("edit_permission", "confirm_permission"))
        token = self._operation_token(record, measurement, "correct")
        values = {"temperature": Decimal("37.5"), "systolic_blood_pressure": 120,
                  "diastolic_blood_pressure": 80, "pulse": 72, "oxygen_saturation": 97}
        with self.assertRaises(HealthRecordOperationError):
            correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token, values=values, reason="修正")
        record.refresh_from_db(); measurement.refresh_from_db()
        self.assertEqual(record.confirmed_temperature, Decimal("37.1"))
        self.permission.confirm_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("confirm_permission",))
        with self.assertRaises(HealthRecordOperationError):
            correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token,
                values={"systolic_blood_pressure": 120, "diastolic_blood_pressure": 80, "pulse": 72},
                reason="採用中の体温を消去")
        with self.assertRaises(HealthRecordOperationError):
            correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token, values=values, reason="")
        token = self._operation_token(record, measurement, "correct")
        correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=measurement.pk, token=token, values=values, reason="測定値誤記")
        record.refresh_from_db(); measurement.refresh_from_db()
        self.assertEqual(record.confirmed_temperature, Decimal("37.5"))
        self.assertTrue(measurement.adopted_history)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16", operation_type="確認").count(), 2)

    def test_past_adopted_correction_requires_both_permissions_and_keeps_no16_unchanged(self):
        from .services.health_records import HealthRecordOperationError, correct_health_measurement
        record, original = self._adoption_setup()
        self._adopt(record, original, "temperature")
        record.refresh_from_db(); original.refresh_from_db()
        replacement = HealthMeasurementRecord.objects.create(health_record=record, measured_at=django_timezone.now(),
            measured_by=self.staff, temperature=Decimal("37.3"), pulse=72)
        self._adopt(record, replacement, "temperature")
        record.refresh_from_db(); original.refresh_from_db()
        self.permission.edit_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("edit_permission",))
        before_confirmed = (record.confirmed_temperature, record.confirmed_temperature_source_id, record.updated_at)
        token = self._operation_token(record, original, "correct")
        with self.assertRaises(HealthRecordOperationError):
            correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=original.pk, token=token, values={"temperature": Decimal("36.9")}, reason="")
        correct_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=original.pk, token=token, values={"temperature": Decimal("36.9")}, reason="過去採用値の訂正")
        record.refresh_from_db(); original.refresh_from_db()
        self.assertEqual((record.confirmed_temperature, record.confirmed_temperature_source_id, record.updated_at), before_confirmed)
        self.assertTrue(original.adopted_history)


    def test_replace_and_release_update_group_atomically_and_preserve_last_confirmer(self):
        from .services.health_records import change_health_measurement_source
        record, original = self._adoption_setup()
        self._adopt(record, original, "temperature")
        record.refresh_from_db(); original.refresh_from_db()
        replacement = HealthMeasurementRecord.objects.create(health_record=record, measured_at=django_timezone.now(),
            measured_by=self.staff, temperature=Decimal("37.4"))
        token = self._operation_token(record, original, "replace")
        change_health_measurement_source(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=original.pk, group="temperature", action="replace", token=token, replacement_id=replacement.pk)
        record.refresh_from_db(); replacement.refresh_from_db()
        self.assertEqual(record.confirmed_temperature_source_id, replacement.pk)
        self.assertEqual(record.confirmed_temperature, Decimal("37.4"))
        self.assertTrue(replacement.adopted_history)
        previous_confirmer, previous_at = record.confirmed_by_id, record.confirmed_at
        token = self._operation_token(record, replacement, "release")
        change_health_measurement_source(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=replacement.pk, group="temperature", action="release", token=token, reason="再測定")
        record.refresh_from_db(); replacement.refresh_from_db()
        self.assertIsNone(record.confirmed_temperature_source_id)
        self.assertIsNone(record.confirmed_temperature)
        self.assertEqual(record.confirmation_status, HealthRecord.ConfirmationStatus.UNCONFIRMED)
        self.assertEqual(record.confirmed_by_id, previous_confirmer)
        self.assertEqual(record.confirmed_at, previous_at)
        self.assertTrue(replacement.adopted_history)
        # Blood pressure is replaced and released as one paired group.
        self._adopt(record, original, "blood_pressure")
        record.refresh_from_db(); original.refresh_from_db()
        replacement_bp = HealthMeasurementRecord.objects.create(health_record=record, measured_at=django_timezone.now(),
            measured_by=self.staff, systolic_blood_pressure=125, diastolic_blood_pressure=82)
        change_health_measurement_source(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=original.pk, group="blood_pressure", action="replace",
            token=self._operation_token(record, original, "replace"), replacement_id=replacement_bp.pk)
        record.refresh_from_db(); replacement_bp.refresh_from_db()
        self.assertEqual((record.confirmed_systolic_blood_pressure, record.confirmed_diastolic_blood_pressure), (125, 82))
        prior_confirmed_at = record.confirmed_at
        change_health_measurement_source(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=replacement_bp.pk, group="blood_pressure", action="release",
            token=self._operation_token(record, replacement_bp, "release"), reason="血圧再測定")
        record.refresh_from_db()
        self.assertIsNone(record.confirmed_systolic_blood_pressure)
        self.assertIsNone(record.confirmed_diastolic_blood_pressure)
        self.assertEqual(record.confirmed_at, prior_confirmed_at)

    def test_referenced_or_historically_adopted_measurement_cannot_be_deleted(self):
        from .services.health_records import HealthRecordOperationError, delete_health_measurement
        self.permission.delete_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("delete_permission",))
        record, measurement = self._adoption_setup()
        self._adopt(record, measurement, "temperature")
        record.refresh_from_db(); measurement.refresh_from_db()
        token = self._operation_token(record, measurement, "delete_measurement")
        with self.assertRaises(HealthRecordOperationError):
            delete_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token, reason="誤登録")
        self.assertTrue(HealthMeasurementRecord.objects.filter(pk=measurement.pk).exists())

    def test_unadopted_measurement_delete_requires_reason_and_records_before_state(self):
        from .services.health_records import HealthRecordOperationError, delete_health_measurement
        self.permission.delete_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("delete_permission",))
        self._post()
        record, measurement = HealthRecord.objects.get(), HealthMeasurementRecord.objects.get()
        token = self._operation_token(record, measurement, "delete_measurement")
        with self.assertRaises(HealthRecordOperationError):
            delete_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                measurement_id=measurement.pk, token=token, reason="")
        delete_health_measurement(SimpleNamespace(user=self.staff), health_record_id=record.pk,
            measurement_id=measurement.pk, token=token, reason="誤測定")
        self.assertFalse(HealthMeasurementRecord.objects.filter(pk=measurement.pk).exists())
        audit = OperationHistory.objects.get(target_entity="No.17", operation_type="削除")
        self.assertEqual(audit.change_details["before"]["temperature"], "36.5")
        self.assertEqual(audit.change_details["reason"], "誤測定")

    def test_empty_no16_can_be_deleted_but_record_with_no17_cannot(self):
        from .services.health_records import HealthRecordOperationError, delete_empty_health_record
        self.permission.delete_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("delete_permission",))
        record = HealthRecord.objects.create(facility_user=self.facility_user, target_date=self.target_date)
        token = self._operation_token(record, None, "delete_health_record")
        delete_empty_health_record(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                                   token=token, reason="誤登録")
        self.assertFalse(HealthRecord.objects.filter(pk=record.pk).exists())
        audit = OperationHistory.objects.get(target_entity="No.16", operation_type="削除")
        self.assertEqual(audit.change_details["reason"], "誤登録")
        self._post()
        record = HealthRecord.objects.get()
        token = self._operation_token(record, None, "delete_health_record")
        with self.assertRaises(HealthRecordOperationError):
            delete_empty_health_record(SimpleNamespace(user=self.staff), health_record_id=record.pk,
                                       token=token, reason="誤登録")

    def test_threshold_flags_use_inclusive_edges_pair_blood_pressure_and_current_settings_only(self):
        from .services.health_records import health_measurement_review_flags
        record, measurement = self._adoption_setup()
        thresholds = {
            "temperature_lower": "37.1", "temperature_upper": "38.0",
            "systolic_lower": "120", "systolic_upper": "140",
            "diastolic_lower": "70", "diastolic_upper": "80",
            "pulse_lower": "60", "pulse_upper": "100", "oxygen_saturation_lower": "97",
        }
        self.assertEqual(set(health_measurement_review_flags(measurement, thresholds)),
                         {"temperature", "blood_pressure", "oxygen_saturation"})
        self.assertEqual(health_measurement_review_flags(measurement, {}), ())
        # Re-derivation does not alter the recorded values or No.16 confirmation state.
        record.refresh_from_db()
        measurement.refresh_from_db()
        self.assertIsNone(record.confirmed_temperature)
        self.assertEqual(measurement.temperature, Decimal("37.1"))

    def test_health_page_offers_explicit_adoption_only_with_confirm_permission(self):
        self._post(fields={"temperature": "37.1"})
        measurement = HealthMeasurementRecord.objects.get()
        record = HealthRecord.objects.get()
        page_without = self.client.get(self.url)
        self.assertNotContains(page_without, "採用・再確認")
        self.permission.confirm_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("confirm_permission",))
        page_with = self.client.get(self.url)
        self.assertContains(page_with, "採用・再確認")
        token = re.search(rb'name="adoption_token" value="([^"]+)"', page_with.content).group(1).decode()
        post = self.client.post(self.url, {
            "health_action": "adopt", "target_date": self.target_date.isoformat(),
            "group": "temperature", "measurement_id": measurement.pk, "adoption_token": token,
        })
        self.assertEqual(post.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.confirmed_temperature, Decimal("37.1"))


class HealthMeasurementConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        from .services.health_records import issue_health_measurement_token

        self.role = PermissionRole.objects.create(
            role_name="健康測定競合テスト職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-HLTHCONCUR01",
            password="Concurrency-Health-Password-2026!",
            permission_role=self.role,
            full_name="架空の健康測定競合職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="HEALTH_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.DENY,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.target_date = django_timezone.localdate()
        self.facility_user = FacilityUser.objects.create(
            full_name="架空の健康測定競合対象者",
            name_kana="カクウノケンコウソクテイキョウゴウタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.target_date,
        )
        SystemSetting.objects.create(
            setting_code="HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
            setting_name="健康記録特記事項公開初期値", setting_category="公開初期値",
            setting_value="非公開", value_type="区分", is_active=True,
        )
        SystemSetting.objects.create(
            setting_code="HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_STATUS",
            setting_name="健康記録確認コメント公開初期値", setting_category="公開初期値",
            setting_value="非公開", value_type="区分", is_active=True,
        )
        self.tokens = [
            issue_health_measurement_token(
                actor_id=self.staff.pk, facility_user_id=self.facility_user.pk, target_date=self.target_date
            )
            for _ in range(2)
        ]

    def test_parallel_new_measurements_create_one_no16_and_two_no17_records(self):
        from threading import Barrier, Thread
        from .services.health_records import register_health_measurement

        barrier = Barrier(2)
        errors = []

        def register(token):
            close_old_connections()
            try:
                actor = SystemUser.objects.get(pk=self.staff.pk)
                barrier.wait(timeout=5)
                register_health_measurement(
                    SimpleNamespace(user=actor),
                    self.facility_user.pk,
                    self.target_date,
                    {"measured_at": django_timezone.now(), "temperature": Decimal("36.5")},
                    token,
                )
            except Exception as exc:
                errors.append(exc)
            finally:
                close_old_connections()

        workers = [Thread(target=register, args=(token,)) for token in self.tokens]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(HealthRecord.objects.filter(facility_user=self.facility_user, target_date=self.target_date).count(), 1)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17").count(), 2)

    def test_parallel_staff_register_different_items_without_overwriting_measurements(self):
        from threading import Barrier, Thread
        from .services.health_records import issue_health_measurement_token, register_health_measurement

        second_staff = SystemUser.objects.create_user(
            login_identifier="PA-HLTHCONCUR02",
            password="Concurrency-Health-Password-2026!",
            permission_role=self.role,
            full_name="架空の健康測定職員二",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        participants = (
            (self.staff.pk, {"temperature": Decimal("36.5")}, self.tokens[0]),
            (second_staff.pk, {"pulse": 72}, issue_health_measurement_token(
                actor_id=second_staff.pk, facility_user_id=self.facility_user.pk, target_date=self.target_date,
            )),
        )
        barrier = Barrier(2)
        errors = []

        def register(actor_id, values, token):
            close_old_connections()
            try:
                actor = SystemUser.objects.get(pk=actor_id)
                barrier.wait(timeout=5)
                register_health_measurement(
                    SimpleNamespace(user=actor), self.facility_user.pk, self.target_date,
                    {"measured_at": django_timezone.now(), **values}, token,
                )
            except Exception as exc:
                errors.append(exc)
            finally:
                close_old_connections()

        workers = [Thread(target=register, args=participant) for participant in participants]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(HealthRecord.objects.filter(facility_user=self.facility_user, target_date=self.target_date).count(), 1)
        measurements = list(HealthMeasurementRecord.objects.order_by("pk"))
        self.assertEqual(len(measurements), 2)
        self.assertEqual({measurement.measured_by_id for measurement in measurements}, {self.staff.pk, second_staff.pk})
        self.assertEqual({measurement.temperature for measurement in measurements if measurement.temperature is not None}, {Decimal("36.5")})
        self.assertEqual({measurement.pulse for measurement in measurements if measurement.pulse is not None}, {72})
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.17").count(), 2)

    def test_parallel_adoptions_serialize_and_reject_the_stale_confirmation(self):
        from threading import Barrier, Thread
        from .services.health_records import (HealthRecordOperationError, adopt_health_measurement,
                                               issue_health_adoption_token)

        permission = FunctionPermission.objects.get(permission_role=self.role, business_function="HEALTH_RECORD")
        permission.confirm_permission = FunctionPermission.PermissionValue.ALLOW
        permission.save(update_fields=("confirm_permission",))
        record = HealthRecord.objects.create(facility_user=self.facility_user, target_date=self.target_date)
        measurement = HealthMeasurementRecord.objects.create(
            health_record=record, measured_at=django_timezone.now(), measured_by=self.staff,
            temperature=Decimal("36.7"), pulse=70,
        )
        tokens = [
            issue_health_adoption_token(actor_id=self.staff.pk, health_record=record,
                                        measurement=measurement, group=group)
            for group in ("temperature", "pulse")
        ]
        barrier = Barrier(2)
        outcomes = []

        def adopt(group, token):
            close_old_connections()
            try:
                actor = SystemUser.objects.get(pk=self.staff.pk)
                barrier.wait(timeout=5)
                adopt_health_measurement(SimpleNamespace(user=actor), health_record_id=record.pk,
                                         measurement_id=measurement.pk, group=group, token=token)
                outcomes.append("saved")
            except HealthRecordOperationError:
                outcomes.append("stale")
            except Exception as exc:
                outcomes.append(exc)
            finally:
                close_old_connections()

        workers = [Thread(target=adopt, args=(group, token)) for group, token in zip(("temperature", "pulse"), tokens)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(sorted(outcomes), ["saved", "stale"])
        record.refresh_from_db()
        measurement.refresh_from_db()
        self.assertTrue((record.confirmed_temperature is None) ^ (record.confirmed_pulse is None))
        self.assertTrue(measurement.adopted_history)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.16", operation_type="確認").count(), 1)


class MealMenuTests(TestCase):
    def setUp(self):
        from django.test import RequestFactory

        self.role = PermissionRole.objects.create(
            role_name="食事メニューテスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-MENUTEST0001",
            full_name="架空の食事メニューテスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="MEAL_MENU",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.ALLOW,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.request = RequestFactory().post("/staff/meal-menus/")
        self.request.user = self.staff

    def _create(self, *, token=None, content="焼き魚・ごはん"):
        from .services.meal_menus import create_meal_menu, issue_meal_menu_create_token

        token = token or issue_meal_menu_create_token(actor_id=self.staff.pk, target_date=date(2026, 11, 7))
        return create_meal_menu(
            self.request, token=token, meal_type=MealMenu.MealType.LUNCH,
            menu_content=content, notes="架空テスト",
        )

    def test_meal_menu_visual_page_keeps_month_selection_and_disabled_ai_entry(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/meal-menus/?month=2026-11&date=2026-11-07")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "meal-menu-experience.css?v=1.0")
        self.assertContains(response, "data-month-calendar")
        self.assertContains(response, "月曜日始まり")
        self.assertContains(response, "AI読取（準備中）")
        self.assertContains(response, "disabled aria-disabled=\"true\"")
        self.assertContains(response, "data-open-dialog=\"meal-create-dialog\"")

    def test_meal_menu_create_modal_keeps_existing_signed_post_fields(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/meal-menus/?month=2026-11&date=2026-11-07")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "meal-create-dialog")
        self.assertContains(response, 'name="menu_token"')
        self.assertContains(response, 'name="meal_type"')
        self.assertContains(response, 'name="menu_content"')
        self.assertContains(response, 'name="notes"')
        self.assertContains(response, "対象日は選択中の日付です")

    def test_meal_menu_edit_page_retains_existing_tokenized_form_in_modal_markup(self):
        item = self._create().meal_menu
        self.client.force_login(self.staff)
        list_response = self.client.get("/staff/meal-menus/?month=2026-11&date=2026-11-07")
        edit_response = self.client.get(f"/staff/meal-menus/{item.pk}/edit/")

        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, f'data-edit-url="/staff/meal-menus/{item.pk}/edit/"')
        self.assertEqual(edit_response.status_code, 200)
        self.assertContains(edit_response, "data-meal-edit-content")
        self.assertContains(edit_response, 'name="menu_token"')
        self.assertContains(edit_response, 'name="menu_content"')

    def test_meal_source_and_csv_start_pages_use_shared_visual_theme(self):
        self.client.force_login(self.staff)
        source_response = self.client.get("/staff/meal-menu-sources/")
        csv_response = self.client.get("/staff/meal-menu-csv/?month=2026-11")

        self.assertEqual(source_response.status_code, 200)
        self.assertContains(source_response, "meal-menu-experience.css?v=1.0")
        self.assertContains(source_response, "PDF・JPEG・PNG")
        self.assertContains(source_response, "登録済みの献立表原本はありません")
        self.assertEqual(csv_response.status_code, 200)
        self.assertContains(csv_response, "meal-menu-experience.css?v=1.1")
        self.assertContains(csv_response, "meal-flow")
        self.assertContains(csv_response, "読み込んだだけでは")

    def test_meal_csv_conditions_place_document_name_encoding_and_notes_in_approved_grid(self):
        from pathlib import Path

        self.client.force_login(self.staff)
        start = self.client.get("/staff/meal-menu-csv/?month=2026-12")
        self.assertEqual(start.status_code, 200)
        self.assertContains(start, "開始")
        self.assertContains(start, "対象年月：2026-12")
        begin = self.client.post("/staff/meal-menu-csv/?month=2026-12", {"action": "begin"})
        self.assertEqual(begin.status_code, 302)
        conditions = self.client.get(begin.url)
        self.assertEqual(conditions.status_code, 200)
        self.assertContains(conditions, "meal-menu-experience.css?v=1.1")
        self.assertContains(conditions, 'class="meal-form-field field--document_name"')
        self.assertContains(conditions, 'class="meal-form-field field--encoding"')
        self.assertContains(conditions, 'class="meal-form-field field--notes"')

        stylesheet = Path(__file__).resolve().parent / "static" / "core" / "meal-menu-experience.css"
        css = stylesheet.read_text(encoding="utf-8")
        self.assertIn('grid-template-areas:"target_month meal_type" "provider_name provider_name_new" "csv_file csv_file" "document_name encoding" "notes notes"', css)
        self.assertIn(".meal-csv-page .meal-csv-form .field--notes{grid-area:notes}", css)

    def test_meal_csv_start_back_and_reentry_reset_only_ready_session_state(self):
        self.client.force_login(self.staff)
        session = self.client.session
        session["meal_menu_csv_form_ready"] = True
        session["unrelated_session_value"] = "preserve-me"
        session.save()
        baseline = (MealMenu.objects.count(), MealMenuSource.objects.count(), OperationHistory.objects.count())

        start = self.client.get("/staff/meal-menu-csv/?month=2026-12")
        self.assertEqual(start.status_code, 200)
        self.assertFalse(start.context["form_ready"])
        self.assertContains(start, "対象年月：2026-12")
        self.assertEqual(self.client.session.get("unrelated_session_value"), "preserve-me")
        self.assertNotIn("meal_menu_csv_form_ready", self.client.session)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.staff.pk))

        begin = self.client.post("/staff/meal-menu-csv/?month=2026-12", {"action": "begin"})
        self.assertEqual(begin.status_code, 302)
        self.assertEqual(begin.url, "/staff/meal-menu-csv/?month=2026-12&stage=conditions")
        conditions = self.client.get(begin.url)
        self.assertEqual(conditions.status_code, 200)
        self.assertTrue(conditions.context["form_ready"])
        self.assertContains(conditions, 'name="action" value="back"')
        self.assertEqual(self.client.session.get("unrelated_session_value"), "preserve-me")

        back = self.client.post(begin.url, {"action": "back"})
        self.assertEqual(back.status_code, 302)
        self.assertEqual(back.url, "/staff/meal-menu-csv/?month=2026-12")
        self.assertNotIn("meal_menu_csv_form_ready", self.client.session)
        self.assertEqual(self.client.session.get("unrelated_session_value"), "preserve-me")
        start_again = self.client.get(back.url)
        self.assertEqual(start_again.status_code, 200)
        self.assertFalse(start_again.context["form_ready"])

        begin_again = self.client.post(back.url, {"action": "begin"})
        self.assertEqual(begin_again.status_code, 302)
        self.assertEqual(self.client.get(begin_again.url).context["form_ready"], True)
        dashboard = self.client.get("/staff/meal-menus/?month=2026-12")
        self.assertEqual(dashboard.status_code, 200)
        reentry = self.client.get("/staff/meal-menu-csv/?month=2026-12")
        self.assertEqual(reentry.status_code, 200)
        self.assertFalse(reentry.context["form_ready"])
        self.assertNotIn("meal_menu_csv_form_ready", self.client.session)
        self.assertEqual(self.client.session.get("unrelated_session_value"), "preserve-me")
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.staff.pk))
        self.assertEqual(
            (MealMenu.objects.count(), MealMenuSource.objects.count(), OperationHistory.objects.count()),
            baseline,
        )

    def test_meal_csv_validation_error_keeps_conditions_stage_and_unrelated_session(self):
        self.client.force_login(self.staff)
        session = self.client.session
        session["unrelated_session_value"] = "preserve-me"
        session.save()
        begin = self.client.post("/staff/meal-menu-csv/?month=2026-12", {"action": "begin"})
        self.assertEqual(begin.status_code, 302)

        response = self.client.post(begin.url, {
            "action": "read",
            "target_month": "2026-12",
            "meal_type": "",
            "provider_name": "",
            "provider_name_new": "",
            "document_name": "",
            "notes": "",
            "encoding": "auto",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form_ready"])
        self.assertTrue(response.context["form"].errors)
        self.assertTrue(self.client.session.get("meal_menu_csv_form_ready"))
        self.assertEqual(self.client.session.get("unrelated_session_value"), "preserve-me")

    def test_create_stores_no7_reference_as_null_and_writes_no29_history(self):
        result = self._create()
        self.assertTrue(result.created)
        self.assertIsNone(result.meal_menu.source_document_id)
        history = OperationHistory.objects.get(target_entity="No.8", target_record_id=str(result.meal_menu.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.CREATE)
        self.assertEqual(history.actor, self.staff)
        self.assertEqual(history.change_details["after"]["menu_content"], "焼き魚・ごはん")
        self.assertEqual(history.change_details["before"], None)

    def test_create_permission_is_independent_of_view_permission(self):
        from .services.meal_menus import create_meal_menu

        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        result = self._create()
        self.assertTrue(result.created)
        self.assertEqual(MealMenu.objects.count(), 1)

    def test_missing_content_is_rejected_without_partial_rows(self):
        from .services.meal_menus import MealMenuOperationError

        with self.assertRaises(MealMenuOperationError):
            self._create(content="  ")
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 0)

    def test_duplicate_target_date_and_meal_type_is_rejected_without_overwrite(self):
        from .services.meal_menus import DuplicateMealMenuError

        first = self._create()
        with self.assertRaises(DuplicateMealMenuError):
            self._create(content="別の内容")
        first.meal_menu.refresh_from_db()
        self.assertEqual(first.meal_menu.menu_content, "焼き魚・ごはん")
        self.assertEqual(MealMenu.objects.count(), 1)

    def test_same_create_token_replay_is_idempotent(self):
        from .services.meal_menus import issue_meal_menu_create_token

        token = issue_meal_menu_create_token(actor_id=self.staff.pk, target_date=date(2026, 11, 7))
        first = self._create(token=token)
        replay = self._create(token=token, content="再送内容")
        self.assertTrue(replay.replay)
        self.assertEqual(replay.meal_menu.pk, first.meal_menu.pk)
        self.assertEqual(MealMenu.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 1)

    def test_create_and_audit_are_rolled_back_together_when_audit_fails(self):
        from unittest.mock import patch
        from .services.meal_menus import MealMenuOperationError

        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("audit unavailable")):
            with self.assertRaises(MealMenuOperationError):
                self._create()
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 0)

    def test_edit_and_delete_write_no29_history(self):
        from .services.meal_menus import (
            delete_meal_menu, edit_meal_menu, issue_meal_menu_record_token,
        )

        item = self._create().meal_menu
        edit_token = issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=item, operation="edit")
        edit_meal_menu(self.request, meal_menu_id=item.pk, token=edit_token,
                       menu_content="変更後の内容", notes="変更後")
        item.refresh_from_db()
        self.assertEqual(item.menu_content, "変更後の内容")
        delete_token = issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=item, operation="delete")
        delete_meal_menu(self.request, meal_menu_id=item.pk, token=delete_token, confirmed=True)
        self.assertFalse(MealMenu.objects.filter(pk=item.pk).exists())
        operations = list(OperationHistory.objects.filter(target_entity="No.8").order_by("id"))
        self.assertEqual([row.operation_type for row in operations], ["登録", "変更", "削除"])

    def test_unique_constraint_is_date_and_meal_type(self):
        from django.db import IntegrityError, transaction

        self._create()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                MealMenu.objects.create(
                    target_date=date(2026, 11, 7), meal_type=MealMenu.MealType.LUNCH,
                    menu_content="制約確認",
                )

    def test_no7_source_metadata_requires_original_file_reference(self):
        source = MealMenuSource(
            target_month="2026-11", document_name="11月献立表",
            original_file_reference="storage://test/meal-menu.pdf",
            registration_method=MealMenuSource.RegistrationMethod.PDF,
        )
        source.full_clean()
        source.save()
        item = MealMenu.objects.create(
            source_document=source, target_date=date(2026, 11, 7),
            meal_type=MealMenu.MealType.BREAKFAST, menu_content="おかゆ",
        )
        self.assertEqual(item.source_document_id, source.pk)


class MealMenuSourceTests(TransactionTestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        from django.test import RequestFactory
        from django.core.files.storage import FileSystemStorage
        from unittest.mock import patch
        from .services import meal_menu_sources

        self.tempdir = TemporaryDirectory()
        self.storage = FileSystemStorage(location=self.tempdir.name, base_url=None)
        self.storage_patch = patch.object(meal_menu_sources, "private_meal_menu_source_storage", self.storage)
        self.storage_patch.start()
        self.addCleanup(self.storage_patch.stop)
        self.addCleanup(self.tempdir.cleanup)
        self.role = PermissionRole.objects.create(
            role_name="献立表原本テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-SOURCE000001", full_name="架空の献立表原本テスト職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="MEAL_MENU",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.ALLOW,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.request = RequestFactory().post("/staff/meal-menu-sources/")
        self.request.user = self.staff

    @staticmethod
    def _pdf(name="menu.pdf"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        parts = [b"%PDF-1.4\n"]
        offsets = [0]
        for number, body in (
            (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
            (2, b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>"),
            (3, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>"),
            (4, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>"),
        ):
            offsets.append(sum(map(len, parts)))
            parts.append(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
        xref_offset = sum(map(len, parts))
        xref = b"xref\n0 5\n0000000000 65535 f \n" + b"".join(
            f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:]
        )
        parts.extend((xref, b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n",
                      str(xref_offset).encode(), b"\n%%EOF\n"))
        body = b"".join(parts)
        return SimpleUploadedFile(name, body, content_type="application/pdf")

    @staticmethod
    def _image(name="menu.png", image_format="PNG"):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        stream = BytesIO()
        Image.new("RGB", (2, 2), "white").save(stream, format=image_format)
        mime = "image/png" if image_format == "PNG" else "image/jpeg"
        return SimpleUploadedFile(name, stream.getvalue(), content_type=mime)

    def _create(self, *, token=None, uploaded=None, target_month="2026-11", document_name="2026年11月献立表"):
        from .services.meal_menu_sources import create_meal_menu_source, issue_source_create_token
        return create_meal_menu_source(
            self.request, token=token or issue_source_create_token(actor_id=self.staff.pk),
            target_month=target_month, document_name=document_name,
            registration_method=MealMenuSource.RegistrationMethod.PDF,
            uploaded=uploaded or self._pdf(), provider_name="架空給食センター", notes="テスト原本",
        )

    def test_pdf_source_and_audit_save_without_creating_no8_and_private_name_is_random(self):
        result = self._create()
        self.assertTrue(self.storage.exists(result.source.original_file_reference))
        self.assertRegex(result.source.original_file_reference.rsplit("/", 1)[-1], r"^[0-9a-f]{32}\.pdf$")
        self.assertEqual(MealMenuSource.objects.count(), 1)
        self.assertEqual(MealMenu.objects.count(), 0)
        history = OperationHistory.objects.get(target_entity="No.7", target_record_id=str(result.source.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.CREATE)
        self.assertEqual(history.actor, self.staff)
        self.assertEqual(history.change_details["after"]["document_name"], "2026年11月献立表")

    def test_multiple_same_month_sources_and_png_jpeg_are_supported(self):
        from .services.meal_menu_sources import create_meal_menu_source, issue_source_create_token
        one = self._create()
        two = create_meal_menu_source(
            self.request, token=issue_source_create_token(actor_id=self.staff.pk), target_month="2026-11",
            document_name="追加資料", registration_method=MealMenuSource.RegistrationMethod.IMAGE,
            uploaded=self._image(), provider_name="新規提供元",
        )
        three = create_meal_menu_source(
            self.request, token=issue_source_create_token(actor_id=self.staff.pk), target_month="2026-11",
            document_name="JPEG資料", registration_method=MealMenuSource.RegistrationMethod.SCAN,
            uploaded=self._image("menu.jpg", "JPEG"),
        )
        self.assertEqual(MealMenuSource.objects.filter(target_month="2026-11").count(), 3)
        self.assertTrue(all(self.storage.exists(row.original_file_reference) for row in (one.source, two.source, three.source)))
        self.assertTrue(two.source.original_file_reference.endswith(".png"))
        self.assertTrue(three.source.original_file_reference.endswith(".jpg"))

    def test_fake_extension_empty_oversize_bad_pdf_and_csv_method_are_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .services.meal_menu_sources import MealMenuSourceError, create_meal_menu_source, issue_source_create_token
        bad_uploads = [
            SimpleUploadedFile("fake.pdf", b"not a pdf"),
            SimpleUploadedFile("empty.pdf", b""),
            SimpleUploadedFile("large.pdf", b"%PDF-" + b"0" * (20 * 1024 * 1024)),
            SimpleUploadedFile("broken.pdf", b"%PDF-1.4\n%%EOF"),
            self._image("mismatch.png", "JPEG"),
        ]
        for upload in bad_uploads:
            with self.subTest(name=upload.name), self.assertRaises(MealMenuSourceError):
                self._create(uploaded=upload)
        with self.assertRaises(MealMenuSourceError):
            create_meal_menu_source(
                self.request, token=issue_source_create_token(actor_id=self.staff.pk),
                target_month="2026-11", document_name="CSVは禁止", registration_method="CSVデータ取込",
                uploaded=self._pdf(),
            )
        self.assertEqual(MealMenuSource.objects.count(), 0)

    def test_retry_with_same_token_is_idempotent_and_removes_extra_file(self):
        from .services.meal_menu_sources import issue_source_create_token
        token = issue_source_create_token(actor_id=self.staff.pk)
        first = self._create(token=token)
        replay = self._create(token=token, document_name="再送資料")
        self.assertTrue(replay.replay)
        self.assertEqual(replay.source.pk, first.source.pk)
        self.assertEqual(MealMenuSource.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 1)
        import os
        self.assertEqual(sum(len(files) for _root, _dirs, files in os.walk(self.tempdir.name)), 1)

    def test_audit_failure_rolls_back_row_and_compensates_file(self):
        from unittest.mock import patch
        from django.db import IntegrityError
        from .services.meal_menu_sources import MealMenuSourceError, _write_history
        with patch("core.services.meal_menu_sources._write_history", side_effect=IntegrityError("audit unavailable")):
            with self.assertRaises(MealMenuSourceError):
                self._create()
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 0)
        import os
        self.assertEqual(sum(len(files) for _root, _dirs, files in os.walk(self.tempdir.name)), 0)

    def test_creation_and_view_permissions_are_independent_and_view_checked_on_file_request(self):
        from .services.meal_menu_sources import MealMenuSourceError, get_meal_menu_source
        from django.test import Client
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        source = self._create().source
        with self.assertRaises(MealMenuSourceError):
            get_meal_menu_source(self.request, source_id=source.pk)
        client = Client()
        client.force_login(self.staff)
        self.assertEqual(client.get(f"/staff/meal-menu-sources/{source.pk}/").status_code, 403)
        self.assertEqual(client.get(f"/staff/meal-menu-sources/{source.pk}/original/").status_code, 403)

    def test_create_only_ui_does_not_list_existing_sources(self):
        from django.test import Client
        self._create()
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        client = Client()
        client.force_login(self.staff)
        response = client.get("/staff/meal-menu-sources/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "2026年11月献立表")
        self.assertNotContains(response, "架空給食センター")
        self.assertContains(response, "原本を登録")

    def test_concurrent_submission_of_same_token_creates_one_source_and_one_audit_row(self):
        from threading import Barrier, Thread
        from types import SimpleNamespace
        from django.db import close_old_connections
        from .services.meal_menu_sources import create_meal_menu_source, issue_source_create_token

        token = issue_source_create_token(actor_id=self.staff.pk)
        barrier = Barrier(2)
        outcomes = []

        def submit():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                result = create_meal_menu_source(
                    request, token=token, target_month="2026-11", document_name="並行送信",
                    registration_method=MealMenuSource.RegistrationMethod.PDF, uploaded=self._pdf(),
                )
                outcomes.append(("ok", result.source.pk, result.replay))
            except Exception as exc:
                outcomes.append(("error", type(exc).__name__, str(exc)))
            finally:
                close_old_connections()

        threads = [Thread(target=submit), Thread(target=submit)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual([item[0] for item in outcomes], ["ok", "ok"])
        self.assertEqual(len({item[1] for item in outcomes}), 1)
        self.assertEqual(MealMenuSource.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 1)


class MealMenuCSVImportTests(TransactionTestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        from django.contrib.sessions.backends.db import SessionStore
        from django.core.files.storage import FileSystemStorage
        from django.test import RequestFactory
        from core.services import meal_menu_csv_import
        from core.services import meal_menu_sources

        self.tempdir = TemporaryDirectory()
        self.storage = FileSystemStorage(location=self.tempdir.name, base_url=None)
        self.storage_patch = patch.object(meal_menu_csv_import, "private_meal_menu_source_storage", self.storage)
        self.storage_patch.start()
        self.addCleanup(self.storage_patch.stop)
        self.source_storage_patch = patch.object(meal_menu_sources, "private_meal_menu_source_storage", self.storage)
        self.source_storage_patch.start()
        self.addCleanup(self.source_storage_patch.stop)
        self.addCleanup(self.tempdir.cleanup)
        self.role = PermissionRole.objects.create(
            role_name="献立CSV取込テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-CSVIMPORT001", full_name="架空の献立CSV取込テスト職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="MEAL_MENU",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        self.factory = RequestFactory()
        self.request = self.factory.post("/staff/meal-menu-csv/")
        self.request.user = self.staff
        self.request.session = SessionStore()
        from core.services.meal_menu_csv_import import IMPORT_SESSION_KEY
        self.session_key = IMPORT_SESSION_KEY

    def _start(self, content, *, encoding="auto", name="menu.csv", month="2026-11", can_view=True, can_edit=True):
        from core.services.meal_menu_csv_import import start_import, issue_import_token
        return start_import(
            self.request, token=issue_import_token(actor_id=self.staff.pk),
            uploaded=SimpleUploadedFile(name, content), target_month=month,
            meal_type=MealMenu.MealType.LUNCH, provider_name="架空給食センター",
            document_name=name, notes="取込テスト", encoding=encoding, can_view=can_view, can_edit=can_edit,
        )

    def _review(self, state, *, action="confirm", changes=None, can_view=True, can_edit=True):
        from core.services.meal_menu_csv_import import update_review, issue_review_token
        post = {"action": action}
        for index, row in enumerate(state["rows"]):
            post[f"row_{index}_target_date"] = row["target_date"]
            post[f"row_{index}_menu_content"] = row["menu_content"]
            post[f"row_{index}_notes"] = row["notes"]
            post[f"row_{index}_disposition"] = row.get("disposition") or "include"
            post[f"row_{index}_duplicate_action"] = row.get("duplicate_action", "")
        post.update(changes or {})
        request = self.factory.post("/staff/meal-menu-csv/review/", post)
        request.user = self.staff
        request.session = self.request.session
        return update_review(
            request, action=action,
            token=issue_review_token(actor_id=self.staff.pk, state=state, action=action),
            can_view=can_view, can_edit=can_edit,
        )

    def _commit(self, *, request=None):
        from core.services.meal_menu_csv_import import commit_import, issue_commit_token
        request = request or self.request
        state = request.session[self.session_key]
        return commit_import(
            request, token=issue_commit_token(actor_id=self.staff.pk, state=state), can_edit=True,
        )

    def test_utf8_bom_cp932_crlf_lf_quotes_and_multiline_are_parsed(self):
        bom = "対象日,料理名・内容,備考\r\n2026-11-01,\"魚,煮付け\",\"温めて提供\"\r\n".encode("utf-8-sig")
        state = self._start(bom)
        self.assertEqual(state["encoding"], "utf-8")
        self.assertEqual(state["rows"][0]["menu_content"], "魚,煮付け")
        self.assertEqual(state["rows"][0]["notes"], "温めて提供")
        multiline = "対象日,料理名・内容,備考\n2026-11-02,\"豆腐\nハンバーグ\",\n".encode("cp932")
        second_request = self.factory.post("/staff/meal-menu-csv/")
        second_request.user = self.staff
        from django.contrib.sessions.backends.db import SessionStore
        second_request.session = SessionStore()
        self.request = second_request
        second = self._start(multiline, encoding="cp932")
        self.assertIn("\n", second["rows"][0]["menu_content"])
        self.assertEqual(second["rows"][0]["notes"], "")

    def test_ambiguous_encoding_requires_explicit_selection_and_read_has_no_persistent_rows(self):
        from core.services.meal_menu_csv_import import CSVEncodingAmbiguous, _decode_content
        content = "対象日,料理名・内容,備考\n2026-11-03,鯖の味噌煮,\u00a0\n".encode("utf-8")
        with self.assertRaises(CSVEncodingAmbiguous):
            _decode_content(b"\xc2\xa0", "auto")
        state = self._start(content, encoding="utf-8")
        self.assertEqual(state["rows"][0]["classification"], "新規登録")
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_header_shape_encoding_size_and_row_limits_are_rejected(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError, MAX_CSV_BYTES
        invalid = [
            (b"date,menu,notes\n2026-11-01,x,\n", "utf-8"),
            ("対象日,料理名・内容,備考\n2026-11-01,\"broken,\n".encode(), "utf-8"),
            ("対象日,料理名・内容,備考\n2026-11-01,x,\n".encode(), "cp932"),
            (b"\xff\xfe\xff", "auto"),
            (b"x" * (MAX_CSV_BYTES + 1), "utf-8"),
            (("対象日,料理名・内容,備考\n" + "2026-11-01,x,\n" * 1001).encode(), "utf-8"),
        ]
        for content, encoding in invalid:
            with self.subTest(encoding=encoding, length=len(content)), self.assertRaises(MealMenuCSVImportError):
                self._start(content, encoding=encoding)
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 0)

    def test_invalid_date_month_and_short_columns_can_be_fixed_or_excluded(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        state = self._start("対象日,料理名・内容,備考\n2026-13-40,,\n2026-10-01,月違い,\n".encode(), encoding="utf-8")
        self.assertEqual([row["classification"] for row in state["rows"]], ["要確認", "要確認"])
        with self.assertRaises(MealMenuCSVImportError):
            self._review(state)
        state = self._review(state, action="review", changes={
            "row_0_target_date": "2026-11-04", "row_0_menu_content": "修正済み", "row_0_notes": "",
            "row_1_disposition": "exclude",
        })
        self._review(state)
        result = self._commit()
        self.assertEqual(result["created"], 1)
        self.assertEqual(MealMenu.objects.get().menu_content, "修正済み")

    def test_confirm_creates_one_csv_source_menus_and_complete_audit_atomically(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        content = "対象日,料理名・内容,備考\n2026-11-05,鶏の照り焼き,主菜\n2026-11-06,野菜スープ,\n".encode()
        state = self._start(content, encoding="utf-8")
        with self.assertRaises(MealMenuCSVImportError):
            self._commit()
        state = self._review(state)
        result = self._commit()
        self.assertEqual((result["created"], result["updated"]), (2, 0))
        self.assertEqual(MealMenuSource.objects.count(), 1)
        source = MealMenuSource.objects.get()
        self.assertEqual(source.registration_method, MealMenuSource.RegistrationMethod.CSV)
        self.assertEqual(source.original_file_reference.rsplit("/", 1)[-1][-4:], ".csv")
        self.assertEqual(self.storage.open(source.original_file_reference).read(), content)
        menus = list(MealMenu.objects.order_by("target_date"))
        self.assertEqual([menu.source_document_id for menu in menus], [source.pk, source.pk])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 2)
        histories = list(OperationHistory.objects.filter(target_entity__in=("No.7", "No.8")))
        self.assertTrue(all(history.actor_id == self.staff.pk and history.change_details.get("request_nonce") for history in histories))

    def test_http_review_confirmation_and_commit_use_distinct_signed_tokens(self):
        from django.test import Client
        client = Client()
        client.force_login(self.staff)
        start = client.get("/staff/meal-menu-csv/?month=2026-11")
        self.assertEqual(start.status_code, 200)
        self.assertContains(start, "はじめる")
        begin = client.post("/staff/meal-menu-csv/?month=2026-11", {"action": "begin"})
        self.assertEqual(begin.status_code, 302)
        start = client.get(begin.url)
        self.assertEqual(start.status_code, 200)
        self.assertContains(start, "ファイルを読み込む")
        response = client.post("/staff/meal-menu-csv/", {
            "import_token": start.context["import_token"], "target_month": "2026-11",
            "meal_type": MealMenu.MealType.LUNCH, "provider_name_new": "",
            "document_name": "http.csv", "notes": "", "encoding": "utf-8",
            "csv_file": SimpleUploadedFile("http.csv", "対象日,料理名・内容,備考\n2026-11-12,HTTP昼食,\n".encode()),
        })
        self.assertEqual(response.status_code, 302)
        review = client.get(response.url)
        self.assertEqual(review.status_code, 200)
        response = client.post("/staff/meal-menu-csv/review/", {
            "action": "confirm", "review_token": review.context["review_token"],
            "confirm_token": review.context["confirm_token"],
            "row_0_target_date": "2026-11-12", "row_0_menu_content": "HTTP昼食",
            "row_0_notes": "", "row_0_disposition": "include", "row_0_duplicate_action": "",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["mode"], "confirm")
        response = client.post("/staff/meal-menu-csv/commit/", {"commit_token": response.context["commit_token"]})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(MealMenu.objects.get().menu_content, "HTTP昼食")
        source = MealMenuSource.objects.get()
        original = client.get(f"/staff/meal-menu-sources/{source.pk}/original/")
        self.assertEqual(original.status_code, 200)
        self.assertEqual(b"".join(original.streaming_content),
                         "対象日,料理名・内容,備考\n2026-11-12,HTTP昼食,\n".encode())
        self.assertTrue(original["Content-Disposition"].startswith("attachment;"))

    def test_duplicate_choices_preserve_or_explicitly_overwrite_existing_menu(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        existing = MealMenu.objects.create(
            target_date=date(2026, 11, 7), meal_type=MealMenu.MealType.LUNCH,
            menu_content="既存の昼食", notes="既存備考",
        )
        state = self._start("対象日,料理名・内容,備考\n2026-11-07,新しい昼食,新備考\n".encode(), encoding="utf-8")
        self.assertEqual(state["rows"][0]["classification"], "重複確認")
        with self.assertRaises(MealMenuCSVImportError):
            self._review(state)
        state = self._review(state, action="review", changes={"row_0_duplicate_action": "overwrite"})
        self._review(state)
        result = self._commit()
        existing.refresh_from_db()
        self.assertEqual(result["updated"], 1)
        self.assertEqual(existing.menu_content, "新しい昼食")
        self.assertIsNotNone(existing.source_document_id)
        history = OperationHistory.objects.get(target_entity="No.8", target_record_id=str(existing.pk))
        self.assertEqual(history.change_details["before"]["menu_content"], "既存の昼食")
        self.assertEqual(history.change_details["after"]["menu_content"], "新しい昼食")

    def test_csv_internal_duplicate_requires_exactly_one_explicitly_included_row(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        state = self._start(
            "対象日,料理名・内容,備考\n2026-11-14,候補A,\n2026-11-14,候補B,\n".encode(), encoding="utf-8",
        )
        self.assertEqual([row["classification"] for row in state["rows"]], ["CSV内重複", "CSV内重複"])
        with self.assertRaises(MealMenuCSVImportError):
            self._review(state)
        state = self._review(state, action="review", changes={"row_1_disposition": "exclude"})
        self.assertEqual(state["rows"][0]["classification"], "新規登録")
        self.assertEqual(state["rows"][1]["classification"], "取込対象外")
        self._review(state)
        result = self._commit()
        self.assertEqual(result["created"], 1)
        self.assertEqual(MealMenu.objects.get().menu_content, "候補A")

    def test_edit_permission_revoked_after_review_blocks_overwrite(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        existing = MealMenu.objects.create(
            target_date=date(2026, 11, 17), meal_type=MealMenu.MealType.LUNCH, menu_content="変更前",
        )
        state = self._start("対象日,料理名・内容,備考\n2026-11-17,変更後,\n".encode(), encoding="utf-8")
        state = self._review(state, action="review", changes={"row_0_duplicate_action": "overwrite"})
        self._review(state)
        self.permission.edit_permission = "DENY"
        self.permission.save(update_fields=("edit_permission",))
        with self.assertRaises(MealMenuCSVImportError):
            self._commit()
        existing.refresh_from_db()
        self.assertEqual(existing.menu_content, "変更前")
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertFalse(OperationHistory.objects.exists())

    def test_no_edit_permission_keeps_existing_duplicate_and_all_noop_skips_source(self):
        existing = MealMenu.objects.create(
            target_date=date(2026, 11, 15), meal_type=MealMenu.MealType.LUNCH, menu_content="既存の献立",
        )
        self.permission.edit_permission = "DENY"
        self.permission.save(update_fields=("edit_permission",))
        state = self._start(
            "対象日,料理名・内容,備考\n2026-11-15,上書き候補,\n2026-11-16,\n".encode(),
            encoding="utf-8", can_edit=False,
        )
        self.assertEqual(state["rows"][0]["duplicate_action"], "keep")
        self.assertTrue(state["rows"][0]["protected_reason"])
        state = self._review(state, action="review", can_edit=False, changes={"row_1_disposition": "exclude"})
        self._review(state, can_edit=False)
        result = self._commit()
        existing.refresh_from_db()
        self.assertTrue(result["no_change"])
        self.assertEqual(existing.menu_content, "既存の献立")
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 1)

    def test_no19_and_no23_references_block_overwrite_and_create_only_hides_details(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        target = date(2026, 11, 8)
        menu = MealMenu.objects.create(target_date=target, meal_type=MealMenu.MealType.LUNCH, menu_content="機微な既存内容")
        user = FacilityUser.objects.create(
            full_name="架空のCSV参照保護利用者", name_kana="カクウノCSV", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=target,
        )
        MealRecord.objects.create(
            facility_user=user, meal_menu=menu, recorder=self.staff,
            main_portion=MealRecord.Portion.FULL, side_portion=MealRecord.Portion.FULL,
            note_publish_status=MealRecord.PublishStatus.PRIVATE,
        )
        state = self._start("対象日,料理名・内容,備考\n2026-11-08,変更案,\n".encode(), encoding="utf-8", name="meal.csv")
        row = state["rows"][0]
        self.assertEqual(row["classification"], "重複確認")
        self.assertTrue(row["protected_reason"])
        self.assertEqual(row["duplicate_action"], "keep")
        self.permission.view_permission = "DENY"
        self.permission.save(update_fields=("view_permission",))
        hidden = self._start("対象日,料理名・内容,備考\n2026-11-08,変更案,\n".encode(), encoding="utf-8", name="meal2.csv", month="2026-11", can_view=False)
        self.assertIsNone(hidden["rows"][0]["existing_menu_content"])
        with self.assertRaises(MealMenuCSVImportError):
            hidden["rows"][0]["duplicate_action"] = "overwrite"
            hidden["rows"][0]["protected_reason"] = "食事記録から参照中"
            hidden["confirmed"] = True
            self.request.session[self.session_key] = hidden
            self._commit()

    def test_no23_reference_also_blocks_overwrite(self):
        target = date(2026, 11, 9)
        menu = MealMenu.objects.create(target_date=target, meal_type=MealMenu.MealType.LUNCH, menu_content="既存のおやつ")
        user = FacilityUser.objects.create(
            full_name="架空のNo23参照利用者", name_kana="カクウノNo23", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=target,
        )
        OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.MEAL, meal_menu=menu, facility_user=user,
            recorder=self.staff, content="食事の気づき", publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        state = self._start("対象日,料理名・内容,備考\n2026-11-09,変更案,\n".encode(), encoding="utf-8")
        self.assertTrue(state["rows"][0]["protected_reason"])
        self.assertEqual(state["rows"][0]["duplicate_action"], "keep")

    def test_rejected_save_and_audit_failure_leave_no_db_rows_or_file(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        state = self._start("対象日,料理名・内容,備考\n2026-11-10,原本失敗,\n".encode(), encoding="utf-8")
        self._review(state)
        save_original = self.storage.save
        def partial_save(name, content):
            save_original(name, content)
            raise OSError("storage failed after writing bytes")
        with patch.object(self.storage, "save", side_effect=partial_save):
            with self.assertRaises(MealMenuCSVImportError):
                self._commit()
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 0)
        state = self.request.session[self.session_key]
        state["confirmed"] = True
        self.request.session[self.session_key] = state
        with patch("core.services.meal_menu_csv_import._write_menu_history", side_effect=IntegrityError("audit unavailable")):
            with self.assertRaises(MealMenuCSVImportError):
                self._commit()
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        import os
        self.assertEqual(sum(len(files) for _root, _dirs, files in os.walk(self.tempdir.name)), 0)

    def test_existing_menu_race_after_preview_is_rejected_without_partial_source(self):
        from core.services.meal_menu_csv_import import MealMenuCSVImportError
        state = self._start("対象日,料理名・内容,備考\n2026-11-11,候補の昼食,\n".encode(), encoding="utf-8")
        self._review(state)
        MealMenu.objects.create(
            target_date=date(2026, 11, 11), meal_type=MealMenu.MealType.LUNCH, menu_content="別操作で先に登録",
        )
        with self.assertRaises(MealMenuCSVImportError):
            self._commit()
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 1)
        import os
        self.assertEqual(sum(len(files) for _root, _dirs, files in os.walk(self.tempdir.name)), 0)

    def test_parallel_resubmission_of_same_confirmation_is_idempotent(self):
        from copy import deepcopy
        from threading import Barrier, Thread
        from types import SimpleNamespace
        from django.db import close_old_connections
        from core.services.meal_menu_csv_import import issue_commit_token

        state = self._start("対象日,料理名・内容,備考\n2026-11-13,並行昼食,\n".encode(), encoding="utf-8")
        state = self._review(state)
        token = issue_commit_token(actor_id=self.staff.pk, state=state)
        barrier = Barrier(2)
        outcomes = []

        class Session(dict):
            modified = False

        def submit():
            close_old_connections()
            try:
                request = SimpleNamespace(
                    user=SystemUser.objects.get(pk=self.staff.pk),
                    session=Session({self.session_key: deepcopy(state)}),
                )
                barrier.wait(timeout=10)
                result = self._commit(request=request)
                outcomes.append(("ok", result.get("replay", False)))
            except Exception as exc:
                outcomes.append(("error", type(exc).__name__, str(exc)))
            finally:
                close_old_connections()

        threads = [Thread(target=submit), Thread(target=submit)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual([item[0] for item in outcomes], ["ok", "ok"])
        self.assertEqual(sum(bool(item[1]) for item in outcomes), 1)
        self.assertEqual(MealMenuSource.objects.count(), 1)
        self.assertEqual(MealMenu.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 1)


class MealRecordTests(TestCase):
    def setUp(self):
        from django.test import RequestFactory

        self.target_date = date(2026, 11, 7)
        self.role = PermissionRole.objects.create(
            role_name="食事記録テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-MEALTEST0001", full_name="架空の食事記録テスト職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="MEAL_RECORD",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="ALLOW", publish_permission="ALLOW",
            manage_permission="NOT_APPLICABLE",
        )
        self.menu_permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="MEAL_MENU",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        self.facility_user = FacilityUser.objects.create(
            full_name="架空の食事利用者", name_kana="カクウノショクジリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date,
        )
        self.menu = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.LUNCH, menu_content="架空の昼食",
        )
        self.request = RequestFactory().post("/staff/meal-records/")
        self.request.user = self.staff
        from core.services.meal_records import MEAL_RECORD_NOTE_PUBLISH_CODE
        self.setting_code = MEAL_RECORD_NOTE_PUBLISH_CODE
        self.setting = SystemSetting.objects.create(
            setting_code=self.setting_code, setting_name="食事記録特記事項公開初期値",
            setting_category="日中記録の公開初期値", setting_value="非公開", value_type="区分",
        )

    def _create(self, *, meal_menu=None, main="完食", side="8割", note=""):
        from core.services.meal_records import create_meal_record, issue_meal_record_token

        meal_menu = meal_menu or self.menu
        token = issue_meal_record_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk, meal_menu_id=meal_menu.pk,
        )
        return create_meal_record(
            self.request, token=token, main_portion=main, side_portion=side, special_note=note,
        )

    def _token(self, record, operation):
        from core.services.meal_records import issue_meal_record_token
        return issue_meal_record_token(
            actor_id=self.staff.pk, facility_user_id=record.facility_user_id,
            meal_menu_id=record.meal_menu_id, operation=operation, record=record,
        )

    def test_create_defaults_snack_and_audit_with_create_independent_of_view(self):
        self.permission.view_permission = "DENY"
        self.permission.save(update_fields=("view_permission",))
        record = self._create(note="食欲あり")
        self.assertEqual(record.confirmation_status, "未確認")
        self.assertEqual(record.note_publish_status, "非公開")
        self.assertEqual(record.comment_publish_status, "非公開")
        self.assertTrue(record.requires_review)
        audit = OperationHistory.objects.get(target_entity="No.19", target_record_id=str(record.pk))
        self.assertEqual(audit.operation_type, "登録")
        self.assertEqual(audit.actor, self.staff)

    def test_no19_registration_is_rejected_on_same_day_closure_without_history(self):
        from core.services.meal_records import MealRecordOperationError
        today = django_timezone.localdate()
        menu = MealMenu.objects.create(target_date=today, meal_type=MealMenu.MealType.LUNCH,
                                       menu_content="休業日のテスト献立")
        FacilityCalendar.objects.create(target_date=today, day_type=FacilityCalendar.DayType.CLOSED)
        with self.assertRaises(MealRecordOperationError):
            self._create(meal_menu=menu)
        self.assertFalse(MealRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.19").exists())

        self.client.force_login(self.staff)
        from core.services.meal_records import issue_meal_record_token
        token = issue_meal_record_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk, meal_menu_id=menu.pk,
        )
        response = self.client.post("/staff/meal-records/", {
            "target_date": today.isoformat(), "meal_action": "create",
            "meal_menu_id": str(menu.pk), "facility_user_id": str(self.facility_user.pk),
            "operation_token": token,
            "main_portion": "完食", "side_portion": "完食", "special_note": "",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "施設休業日のため、記録できません。")
        self.assertFalse(MealRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.19").exists())

    def test_snack_forces_side_to_not_served(self):
        snack = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.SNACK, menu_content="架空のおやつ",
        )
        record = self._create(meal_menu=snack, side="完食")
        self.assertEqual(record.side_portion, "提供なし")

    def test_outside_facility_user_usage_period_is_rejected(self):
        from core.services.meal_records import MealRecordOperationError
        self.facility_user.start_date = date(2026, 11, 8)
        self.facility_user.save(update_fields=("start_date",))
        with self.assertRaises(MealRecordOperationError):
            self._create()
        self.assertEqual(MealRecord.objects.count(), 0)

    def test_missing_or_invalid_no32_value_fails_closed(self):
        from core.services.meal_records import MealRecordOperationError
        self.setting.delete()
        with self.assertRaises(MealRecordOperationError):
            self._create()
        self.setting = SystemSetting.objects.create(
            setting_code=self.setting_code, setting_name="設定", setting_category="日中",
            setting_value="推測値", value_type="区分",
        )
        with self.assertRaises(MealRecordOperationError):
            self._create()
        self.assertEqual(MealRecord.objects.count(), 0)

    def test_duplicate_user_menu_is_rejected_and_database_constraint_is_unique(self):
        from core.services.meal_records import MealRecordOperationError
        self._create()
        with self.assertRaises(MealRecordOperationError):
            self._create()
        self.assertEqual(MealRecord.objects.count(), 1)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                MealRecord.objects.create(
                    facility_user=self.facility_user, meal_menu=self.menu, recorder=self.staff,
                    main_portion="完食", side_portion="完食", note_publish_status="非公開",
                )

    def test_create_and_no29_roll_back_together_when_audit_fails(self):
        from core.services.meal_records import MealRecordOperationError
        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("audit unavailable")):
            with self.assertRaises(MealRecordOperationError):
                self._create()
        self.assertEqual(MealRecord.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.19").count(), 0)

    def test_note_edit_resets_confirmation_and_publication_but_preserves_comment(self):
        from core.services.meal_records import update_meal_record
        record = self._create()
        record.confirmation_status = "確認済み"
        record.confirmer = self.staff
        record.confirmed_at = django_timezone.now()
        record.special_note = "旧特記事項"
        record.note_publish_status = "公開"
        record.confirmation_comment = "確認済みコメント"
        record.comment_publish_status = "公開"
        record.save()
        record.refresh_from_db()
        changed = update_meal_record(
            self.request, record_id=record.pk, token=self._token(record, "edit"),
            main_portion=record.main_portion, side_portion=record.side_portion,
            special_note="新特記事項", confirmation_comment="確認済みコメント",
        )
        self.assertEqual(changed.confirmation_status, "未確認")
        self.assertIsNone(changed.confirmer_id)
        self.assertIsNone(changed.confirmed_at)
        self.assertEqual(changed.note_publish_status, "非公開")
        self.assertEqual(changed.comment_publish_status, "非公開")
        self.assertEqual(changed.confirmation_comment, "確認済みコメント")

    def test_portion_only_edit_preserves_state_and_no_change_writes_no_audit(self):
        from core.services.meal_records import update_meal_record
        record = self._create()
        record.confirmation_status = "確認済み"
        record.confirmer = self.staff
        record.confirmed_at = django_timezone.now()
        record.note_publish_status = "公開"
        record.save()
        record.refresh_from_db()
        before_count = OperationHistory.objects.filter(target_entity="No.19").count()
        update_meal_record(
            self.request, record_id=record.pk, token=self._token(record, "edit"),
            main_portion="9割", side_portion=record.side_portion,
            special_note=record.special_note, confirmation_comment=record.confirmation_comment,
        )
        record.refresh_from_db()
        self.assertEqual(record.confirmation_status, "確認済み")
        self.assertEqual(record.note_publish_status, "公開")
        token = self._token(record, "edit")
        update_meal_record(
            self.request, record_id=record.pk, token=token, main_portion=record.main_portion,
            side_portion=record.side_portion, special_note=record.special_note,
            confirmation_comment=record.confirmation_comment,
        )
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.19").count(), before_count + 1)

    def test_confirmation_comment_only_edit_retains_confirmation_and_private_status(self):
        from core.services.meal_records import update_meal_record
        record = self._create()
        record.confirmation_status = "確認済み"
        record.confirmer = self.staff
        record.confirmed_at = django_timezone.now()
        record.comment_publish_status = "公開"
        record.save()
        record.refresh_from_db()
        changed = update_meal_record(
            self.request, record_id=record.pk, token=self._token(record, "edit"),
            main_portion=record.main_portion, side_portion=record.side_portion,
            special_note=record.special_note, confirmation_comment="コメント変更",
        )
        self.assertEqual(changed.confirmation_status, "確認済み")
        self.assertEqual(changed.confirmer, self.staff)
        self.assertIsNotNone(changed.confirmed_at)
        self.assertEqual(changed.comment_publish_status, "非公開")

    def test_individual_confirmation_allows_note_and_bulk_rejects_note(self):
        from core.services.meal_records import MealRecordOperationError, bulk_confirm_meal_records, confirm_meal_record
        record = self._create(note="要確認")
        with self.assertRaises(MealRecordOperationError):
            bulk_confirm_meal_records(self.request, operations=[(record.pk, self._token(record, "confirm"))])
        record.refresh_from_db()
        confirmed = confirm_meal_record(
            self.request, record_id=record.pk, token=self._token(record, "confirm"), confirmation_comment="確認済み",
        )
        self.assertEqual(confirmed.confirmation_status, "確認済み")
        self.assertEqual(confirmed.confirmer, self.staff)
        self.assertIsNotNone(confirmed.confirmed_at)

    def test_bulk_confirmation_succeeds_for_unconfirmed_no_note_records(self):
        from core.services.meal_records import bulk_confirm_meal_records
        first = self._create()
        other_menu = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.DINNER, menu_content="架空の夕食",
        )
        second = self._create(meal_menu=other_menu)
        result = bulk_confirm_meal_records(self.request, operations=[
            (first.pk, self._token(first, "confirm")), (second.pk, self._token(second, "confirm")),
        ])
        self.assertEqual(len(result), 2)
        self.assertEqual(MealRecord.objects.filter(confirmation_status="確認済み").count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.19", operation_type="確認").count(), 2)

    def test_publication_only_preserves_confirmation(self):
        from core.services.meal_records import change_meal_record_publication
        record = self._create()
        record.confirmation_status = "確認済み"
        record.confirmer = self.staff
        record.confirmed_at = django_timezone.now()
        record.save()
        record.refresh_from_db()
        change_meal_record_publication(
            self.request, record_id=record.pk, token=self._token(record, "publish"),
            note_publish_status="公開", comment_publish_status="非公開",
        )
        record.refresh_from_db()
        self.assertEqual(record.confirmation_status, "確認済み")
        self.assertEqual(record.note_publish_status, "公開")

    def test_delete_requires_reason_and_audit_is_atomic(self):
        from core.services.meal_records import MealRecordOperationError, delete_meal_record
        record = self._create()
        with self.assertRaises(MealRecordOperationError):
            delete_meal_record(self.request, record_id=record.pk, token=self._token(record, "delete"), reason="  ", confirmed=True)
        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("audit unavailable")):
            with self.assertRaises(MealRecordOperationError):
                delete_meal_record(self.request, record_id=record.pk, token=self._token(record, "delete"), reason="重複", confirmed=True)
        self.assertTrue(MealRecord.objects.filter(pk=record.pk).exists())
        delete_meal_record(self.request, record_id=record.pk, token=self._token(record, "delete"), reason="誤登録", confirmed=True)
        self.assertFalse(MealRecord.objects.filter(pk=record.pk).exists())
        audit = OperationHistory.objects.get(target_entity="No.19", operation_type="削除")
        self.assertEqual(audit.change_details["reason"], "誤登録")

    def test_no8_edit_and_delete_are_blocked_while_meal_record_references_it(self):
        from core.services.meal_menus import MealMenuOperationError, delete_meal_menu, edit_meal_menu, issue_meal_menu_record_token
        self._create()
        token = issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="edit")
        with self.assertRaises(MealMenuOperationError):
            edit_meal_menu(self.request, meal_menu_id=self.menu.pk, token=token, menu_content="変更", notes="")
        token = issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="delete")
        with self.assertRaises(MealMenuOperationError):
            delete_meal_menu(self.request, meal_menu_id=self.menu.pk, token=token, confirmed=True)
        self.menu.refresh_from_db()
        self.assertEqual(self.menu.menu_content, "架空の昼食")

    def test_create_without_view_does_not_render_existing_record_values_or_status(self):
        from django.test import RequestFactory
        from core.views import meal_record_list
        self._create(main="完食", side="8割", note="閲覧してはいけない特記事項")
        self.permission.view_permission = "DENY"
        self.permission.save(update_fields=("view_permission",))
        request = RequestFactory().get("/staff/meal-records/")
        request.user = self.staff
        response = meal_record_list(request)
        body = response.content.decode()
        self.assertNotIn("閲覧してはいけない特記事項", body)
        self.assertNotIn("確認済み", body)
        self.assertNotIn("完食</td>", body)

    def test_meal_list_uses_target_day_basic_and_additional_visit_only(self):
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.models import FacilityUser
        from core.views import meal_record_list

        extra = FacilityUser.objects.create(
            full_name="架空の追加利用者", name_kana="カクウノツイカリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date,
        )
        absent = FacilityUser.objects.create(
            full_name="架空の欠席者", name_kana="カクウノケッセキシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date,
        )
        statuses = {self.facility_user.pk: "基本利用", extra.pk: "追加利用", absent.pk: "当日欠席"}
        request = RequestFactory().get("/staff/meal-records/", {"date": self.target_date.isoformat()})
        request.user = self.staff
        with patch("core.views.derive_daily_visit", side_effect=lambda user, target: SimpleNamespace(
                status=statuses.get(user.pk, "来所予定なし"))):
            response = meal_record_list(request)
        body = response.content.decode()
        self.assertIn(f'data-meal-user="{self.facility_user.pk}"', body)
        self.assertIn(f'data-meal-user="{extra.pk}"', body)
        self.assertNotIn(f'data-meal-user="{absent.pk}"', body)
        self.assertEqual(body.count('name="operation_token"'), 2)

    def test_meal_list_keeps_registered_menu_when_no_user_is_scheduled(self):
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.views import meal_record_list

        request = RequestFactory().get("/staff/meal-records/", {"date": self.target_date.isoformat()})
        request.user = self.staff
        with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="来所予定なし")):
            response = meal_record_list(request)
        body = response.content.decode()
        self.assertContains(response, "架空の昼食")
        self.assertContains(response, "この日の食事記録対象者はいません。")
        self.assertNotIn(f'data-meal-user="{self.facility_user.pk}"', body)

    def test_meal_menu_tab_selection_is_limited_to_selected_date_menus(self):
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.views import meal_record_list

        other = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.DINNER, menu_content="架空の夕食",
        )
        request = RequestFactory().get("/staff/meal-records/", {
            "date": self.target_date.isoformat(), "menu_id": str(other.pk),
        })
        request.user = self.staff
        with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
            response = meal_record_list(request)
        self.assertContains(response, f'id="meal-panel-{other.pk}" role="tabpanel" aria-labelledby="meal-tab-{other.pk}" data-meal-panel="{other.pk}"')
        self.assertContains(response, f'id="meal-tab-{other.pk}"')
        self.assertNotContains(response, 'aria-selected="true" data-meal-tab="1"')

    def test_meal_list_confirmation_state_uses_responsive_slots_and_missing_is_explicit(self):
        from pathlib import Path
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.views import meal_record_list

        request = RequestFactory().get("/staff/meal-records/", {"date": self.target_date.isoformat()})
        request.user = self.staff
        with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
            response = meal_record_list(request)
        body = response.content.decode()
        self.assertIn('class="meal-person" role="cell"', body)
        self.assertIn('<div class="meal-confirm-cell" role="cell"><span class="meal-status is-empty">未記録</span></div>', body)

        css_path = Path(__file__).parent / "static" / "core" / "staff-meal" / "staff-meal-theme.css"
        css = css_path.read_text(encoding="utf-8")
        self.assertIn("@media(min-width:900px){.staff-meal .meal-person>.meal-status{display:none}}", css)
        self.assertIn("@media(max-width:899px){.staff-meal .meal-confirm-cell>.meal-status{display:none}", css)

    def test_editable_meal_modal_shows_each_saved_value_once_and_publication_by_heading(self):
        import re
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.models import MealRecord
        from core.views import meal_record_list

        record = self._create(main="7割", side="8割", note="記録済みの特記事項")
        record.confirmation_comment = "記録済みの確認コメント"
        record.note_publish_status = MealRecord.PublishStatus.PUBLISHED
        record.comment_publish_status = MealRecord.PublishStatus.PRIVATE
        record.save(update_fields=("confirmation_comment", "note_publish_status", "comment_publish_status"))
        request = RequestFactory().get("/staff/meal-records/", {"date": self.target_date.isoformat()})
        request.user = self.staff
        with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
            response = meal_record_list(request)

        body = response.content.decode()
        modal = re.search(
            rf'<dialog class="meal-editor" id="meal-editor-{self.menu.pk}-{self.facility_user.pk}".*?</dialog>',
            body, re.S,
        ).group(0)
        self.assertNotIn("meal-details-grid", modal)
        self.assertEqual(modal.count('name="main_portion"'), 1)
        self.assertEqual(modal.count('name="side_portion"'), 1)
        self.assertEqual(modal.count('name="special_note"'), 1)
        self.assertIn('name="confirmation_comment"', modal)
        self.assertIn('<option value="7割" selected>7割</option>', modal)
        self.assertIn('<option value="8割" selected>8割</option>', modal)
        self.assertEqual(modal.count("記録済みの特記事項"), 1)
        self.assertEqual(modal.count("記録済みの確認コメント"), 1)
        self.assertIn('meal-public-status is-published">公開</span>', modal)
        self.assertIn('meal-public-status is-private">非公開</span>', modal)
        self.assertIn("meal-record-meta", modal)
        self.assertIn("data-focus-target=\"meal-note-", modal)
        self.assertIn("data-focus-target=\"meal-comment-", modal)

    def test_meal_modal_without_edit_permission_is_read_only_and_keeps_other_actions(self):
        import re
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.views import meal_record_list

        record = self._create(note="閲覧可能な特記事項")
        self.permission.edit_permission = "DENY"
        self.permission.save(update_fields=("edit_permission",))
        request = RequestFactory().get("/staff/meal-records/", {"date": self.target_date.isoformat()})
        request.user = self.staff
        with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
            response = meal_record_list(request)

        body = response.content.decode()
        modal = re.search(
            rf'<dialog class="meal-editor" id="meal-editor-{self.menu.pk}-{self.facility_user.pk}".*?</dialog>',
            body, re.S,
        ).group(0)
        self.assertIn("meal-read-only", modal)
        self.assertNotIn("data-meal-edit-form", modal)
        self.assertNotIn('name="main_portion"', modal)
        self.assertNotIn('name="special_note"', modal)
        self.assertNotIn("変更を保存", modal)
        self.assertIn("閲覧可能な特記事項", modal)
        self.assertIn("記録日時", modal)
        self.assertIn("確認状態", modal)
        self.assertIn("個別確認", modal)
        self.assertIn("誤登録を削除", modal)

    def test_meal_v12_css_cache_busting_wave_and_confirmation_state_breakpoints(self):
        from pathlib import Path
        from types import SimpleNamespace
        from django.test import RequestFactory
        from core.views import meal_record_list

        self._create()
        request = RequestFactory().get("/staff/meal-records/", {"date": self.target_date.isoformat()})
        request.user = self.staff
        with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
            response = meal_record_list(request)
        body = response.content.decode()
        self.assertIn("staff-meal-theme.css?v=1.3", body)
        self.assertIn('data-meal-tab=', body)
        self.assertIn('name="bulk_record_ids"', body)

        css = (Path(__file__).parent / "static" / "core" / "staff-meal" / "staff-meal-theme.css").read_text(encoding="utf-8")
        self.assertIn('.staff-meal .meal-header:before{z-index:0;height:32px}', css)
        self.assertIn('.staff-meal .meal-header>*{position:relative;z-index:1}', css)
        self.assertIn('.staff-meal .meal-person>.meal-status{display:none}', css)
        self.assertIn('.staff-meal .meal-confirm-cell>.meal-status{display:none}', css)
        self.assertIn('.staff-meal .meal-edit-form .meal-input-pair,.staff-meal .meal-read-only-portions{grid-template-columns:repeat(2,minmax(0,1fr))}', css)

    def test_create_only_meal_list_shows_fixed_photo_link_today_but_not_past(self):
        from types import SimpleNamespace
        from django.test import RequestFactory
        from django.urls import reverse
        from django.utils import timezone as django_timezone
        from core.views import meal_record_list

        self.permission.view_permission = "DENY"
        self.permission.edit_permission = "DENY"
        self.permission.delete_permission = "DENY"
        self.permission.confirm_permission = "DENY"
        self.permission.publish_permission = "DENY"
        self.permission.save(update_fields=(
            "view_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission",
        ))
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="PHOTO_MANAGE", view_permission="DENY",
            create_permission="ALLOW", edit_permission="DENY", delete_permission="DENY",
            confirm_permission="NOT_APPLICABLE", publish_permission="DENY", manage_permission="NOT_APPLICABLE",
        )
        today = django_timezone.localdate()
        today_menu = MealMenu.objects.create(
            target_date=today, meal_type=MealMenu.MealType.LUNCH, menu_content="当日用の架空献立",
        )
        photo_list_url = reverse("photo-list")
        for target_date, menu, should_show in (
            (today, today_menu, True), (self.target_date, self.menu, False),
        ):
            request = RequestFactory().get("/staff/meal-records/", {"date": target_date.isoformat()})
            request.user = self.staff
            with patch("core.views.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
                response = meal_record_list(request)
            fixed_photo_href = f'href="{photo_list_url}?facility_user_id={self.facility_user.pk}"'
            self.assertEqual(fixed_photo_href in response.content.decode(), should_show)
            self.assertContains(response, "記録する")


class InsightRecordTests(TestCase):
    def setUp(self):
        from django.test import RequestFactory
        from django.utils import timezone as tz

        self.target_date = tz.localdate()
        self.role = PermissionRole.objects.create(
            role_name="気づき記録テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-INSIGHT00001", full_name="架空の気づき記録職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        self.permissions = {}
        for code in ("OTHER_RECORD", "HEALTH_RECORD", "MEAL_RECORD", "MEAL_MENU"):
            self.permissions[code] = FunctionPermission.objects.create(
                permission_role=self.role, business_function=code,
                view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
                delete_permission="ALLOW", confirm_permission="ALLOW", publish_permission="ALLOW",
                manage_permission="NOT_APPLICABLE",
            )
        self.facility_user = FacilityUser.objects.create(
            full_name="架空の気づき利用者", name_kana="カクウノキヅキリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.target_date,
        )
        FacilityOperationVersion.objects.create(
            effective_date=date(2000, 1, 1),
            sunday="営業", monday="営業", tuesday="営業", wednesday="営業",
            thursday="営業", friday="営業", saturday="営業",
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        self._set_weekly_plan(self.facility_user, self.target_date, attendance=WeeklyPlanVersion.DayValue.YES)
        self.menu = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.LUNCH, menu_content="架空の昼食",
        )
        self.request = RequestFactory().post("/staff/insights/")
        self.request.user = self.staff

    def _set_weekly_plan(self, user, effective_date, *, attendance):
        values = {}
        for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat"):
            values[f"attendance_{day}"] = attendance
            values[f"bathing_{day}"] = WeeklyPlanVersion.DayValue.NO
        return WeeklyPlanVersion.objects.create(
            facility_user=user, effective_date=effective_date,
            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED, **values,
        )

    def _new_user(self, name, *, target_date=None, attendance=WeeklyPlanVersion.DayValue.YES):
        target_date = target_date or self.target_date
        user = FacilityUser.objects.create(
            full_name=name, name_kana=f"{name}カナ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=target_date,
        )
        self._set_weekly_plan(user, target_date, attendance=attendance)
        return user

    def _visit_change(self, user, category, *, target_date=None):
        target_date = target_date or self.target_date
        return VisitPlanChange.objects.create(
            facility_user=user, target_date=target_date, change_category=category,
            bathing_preference=(VisitPlanChange.BathingPreference.NO
                                if category in (VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                                                VisitPlanChange.ChangeCategory.CONTENT_CHANGE) else None),
            applicant_type=VisitPlanChange.ApplicantType.PERSON,
            applicant_name="架空の申請者", reason="架空のテスト理由",
        )

    def _setting(self, category, value="非公開", *, active=True):
        from core.services.insight_records import INSIGHT_PUBLISH_CODES
        setting, _created = SystemSetting.objects.get_or_create(
            setting_code=INSIGHT_PUBLISH_CODES[category],
            defaults={"setting_name": f"{category}公開初期値", "setting_category": "公開初期値",
                      "setting_value": value, "value_type": "区分", "is_active": active},
        )
        return setting

    def _create(self, category="その他", *, menu=None, content="架空の気づき", token=None):
        from core.services.insight_records import create_insight, issue_insight_create_token
        self._setting(category)
        token = token or issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("健康", "食事", "その他"),
        )
        return create_insight(
            self.request, token=token, record_category=category,
            meal_menu_id=menu.pk if menu else None, content=content,
        )

    def test_no23_registration_is_rejected_on_same_day_closure_without_history(self):
        from core.services.insight_records import InsightOperationError
        FacilityCalendar.objects.create(target_date=self.target_date, day_type=FacilityCalendar.DayType.CLOSED)
        with self.assertRaises(InsightOperationError):
            self._create(category="その他")
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def test_in110_01_to_05_list_contains_only_basic_and_additional_visitors(self):
        additional = self._new_user("追加利用者", attendance=WeeklyPlanVersion.DayValue.NO)
        self._visit_change(additional, VisitPlanChange.ChangeCategory.ADDITIONAL_USE)
        absent = self._new_user("欠席利用者")
        self._visit_change(absent, VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
        no_visit = self._new_user("来所予定なし利用者", attendance=WeeklyPlanVersion.DayValue.NO)
        outside = self._new_user("期間外利用者", target_date=self.target_date + timedelta(days=1))

        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {"date": self.target_date.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.facility_user.full_name)
        self.assertContains(response, additional.full_name)
        self.assertNotContains(response, absent.full_name)
        self.assertNotContains(response, no_visit.full_name)
        self.assertNotContains(response, outside.full_name)
        self.assertContains(response, "2名")

    def test_in110_06_closed_day_has_no_eligible_rows(self):
        FacilityCalendar.objects.create(target_date=self.target_date, day_type=FacilityCalendar.DayType.CLOSED)
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {"date": self.target_date.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "0名")
        self.assertContains(response, "対象日の来所予定者はいません")
        self.assertNotContains(response, self.facility_user.full_name)

    def test_in110_07_past_date_is_filtered_by_its_own_visit_plan(self):
        past = date(2026, 11, 9)
        basic = self._new_user("過去日の基本利用者", target_date=past)
        absent = self._new_user("過去日の欠席者", target_date=past)
        self._visit_change(absent, VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE, target_date=past)
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {"date": past.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, basic.full_name)
        self.assertNotContains(response, absent.full_name)
        self.assertContains(response, "1名")

    def test_in110_08_and_09_search_and_count_are_scoped_to_eligible_rows(self):
        absent = self._new_user("検索対象外利用者")
        self._visit_change(absent, VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {"date": self.target_date.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-insight-visible-count>1名</span>')
        self.assertNotContains(response, f'data-search="{absent.full_name}"')

    def test_in110_10_direct_selection_of_nonvisitor_shows_reason_and_no_create_dialog(self):
        no_visit = self._new_user("直接遷移対象外利用者", attendance=WeeklyPlanVersion.DayValue.NO)
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {
            "date": self.target_date.isoformat(), "facility_user_id": no_visit.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "来所予定者ではないため、表示・新規登録できません")
        self.assertNotContains(response, f'data-user-id="{no_visit.pk}"')
        self.assertNotContains(response, f'id="insight-create-{no_visit.pk}"')

    def test_in110_10_direct_post_for_nonvisitor_is_rejected_without_no23_or_no29(self):
        from core.services.insight_records import issue_insight_create_token
        no_visit = self._new_user("直接POST対象外利用者", attendance=WeeklyPlanVersion.DayValue.NO)
        self._setting("その他")
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=no_visit.pk,
            categories=("その他",), target_date=self.target_date,
        )
        self.client.force_login(self.staff)
        response = self.client.post("/staff/insights/", {
            "target_date": self.target_date.isoformat(), "facility_user_id": str(no_visit.pk),
            "insight_action": "create", "operation_token": token,
            "record_category": "その他", "meal_menu": "", "content": "対象外記録の試行",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "操作を完了できませんでした")
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def test_in110_11_and_12_saved_visit_status_is_rechecked_before_no23_and_no29(self):
        from core.services.insight_records import InsightOperationError, create_insight, issue_insight_create_token
        self._setting("その他")
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("その他",), target_date=self.target_date,
        )
        self._visit_change(self.facility_user, VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE)
        with self.assertRaises(InsightOperationError):
            self._create(token=token)
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def test_in110_11_stale_date_token_and_post_cannot_create_for_past_target(self):
        from core.services.insight_records import InsightOperationError, create_insight, issue_insight_create_token
        self._setting("その他")
        past = self.target_date - timedelta(days=1)
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("その他",), target_date=past,
        )
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, target_date=past,
                           record_category="その他", meal_menu_id=None, content="過去日の記録")
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def test_in110_11_direct_post_cannot_retarget_a_current_token_to_past_date(self):
        from core.services.insight_records import issue_insight_create_token
        self._setting("その他")
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("その他",), target_date=self.target_date,
        )
        self.client.force_login(self.staff)
        response = self.client.post("/staff/insights/", {
            "target_date": (self.target_date - timedelta(days=1)).isoformat(),
            "facility_user_id": str(self.facility_user.pk), "insight_action": "create",
            "operation_token": token, "record_category": "その他", "meal_menu": "",
            "content": "対象日改ざんの試行",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "操作を完了できませんでした")
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def test_in110_13_additional_use_is_accepted_by_save_boundary(self):
        from core.services.insight_records import create_insight, issue_insight_create_token
        additional = self._new_user("追加利用で登録する利用者", attendance=WeeklyPlanVersion.DayValue.NO)
        self._visit_change(additional, VisitPlanChange.ChangeCategory.ADDITIONAL_USE)
        self._setting("その他")
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=additional.pk,
            categories=("その他",), target_date=self.target_date,
        )
        record = create_insight(self.request, token=token, target_date=self.target_date,
                                record_category="その他", meal_menu_id=None, content="追加利用者の記録")
        self.assertEqual(record.facility_user_id, additional.pk)
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.23", target_record_id=str(record.pk)).exists())

    def test_in110_14_to_17_existing_permission_and_actions_remain_independent(self):
        from core.services.insight_records import has_insight_permission
        self.permissions["OTHER_RECORD"].view_permission = "DENY"
        self.permissions["OTHER_RECORD"].save(update_fields=("view_permission",))
        self.assertTrue(has_insight_permission(self.request, "その他", "create"))
        self.assertFalse(has_insight_permission(self.request, "その他", "view"))
        self.permissions["OTHER_RECORD"].view_permission = "ALLOW"
        self.permissions["OTHER_RECORD"].save(update_fields=("view_permission",))
        record = self._create()
        self.assertTrue(self._record_token(record, "edit"))
        self.assertTrue(self._record_token(record, "confirm"))
        self.assertTrue(self._record_token(record, "publish"))
        self.assertTrue(self._record_token(record, "delete"))

    def test_insight_view_keeps_non_closure_errors_generic_and_hides_exception_text(self):
        from core.services.insight_records import issue_insight_create_token, InsightOperationError

        self.client.force_login(self.staff)
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("健康", "食事", "その他"),
        )
        with patch("core.views.create_insight", side_effect=InsightOperationError("内部の秘密エラー内容")):
            response = self.client.post("/staff/insights/", {
                "target_date": self.target_date.isoformat(),
                "facility_user_id": str(self.facility_user.pk),
                "insight_action": "create", "operation_token": token,
                "record_category": "その他", "meal_menu": "", "content": "架空の記録",
            })
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "操作を完了できませんでした。権限・対象・設定・最新状態を確認してください。".encode("utf-8"),
            response.content,
        )
        self.assertNotContains(response, "内部の秘密エラー内容")
        self.assertNotContains(response, "施設休業日のため、記録できません。")

        self.client.force_login(self.staff)
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("健康", "食事", "その他"),
        )
        with patch(
            "core.views.create_insight",
            side_effect=InsightOperationError("施設が当日休業のため、記録を登録できません。"),
        ):
            response = self.client.post("/staff/insights/", {
                "target_date": self.target_date.isoformat(),
                "facility_user_id": str(self.facility_user.pk),
                "insight_action": "create", "operation_token": token,
                "record_category": "その他", "meal_menu": "", "content": "架空の記録",
            })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "施設休業日のため、記録できません。")
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def _record_token(self, record, operation):
        from core.services.insight_records import issue_insight_record_token
        return issue_insight_record_token(actor_id=self.staff.pk, record=record, operation=operation)

    def test_model_contains_exactly_the_approved_eleven_fields(self):
        fields = {field.name for field in OtherRecord._meta.local_fields}
        self.assertEqual(fields, {
            "id", "record_category", "meal_menu", "facility_user", "recorder", "content",
            "publish_status", "confirmation_status", "confirmer", "confirmed_at", "created_at",
        })
        self.assertEqual(OtherRecord._meta.pk.get_internal_type(), "BigAutoField")
        self.assertTrue(OtherRecord._meta.get_field("meal_menu").null)
        self.assertEqual(OtherRecord._meta.get_field("meal_menu").remote_field.on_delete, models.PROTECT)

    def test_three_approved_setting_codes_are_used_without_creating_settings(self):
        from core.services.insight_records import INSIGHT_PUBLISH_CODES
        self.assertEqual(INSIGHT_PUBLISH_CODES, {
            "健康": "HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
            "食事": "MEAL_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
            "その他": "OTHER_RECORD_PUBLISH_STATUS",
        })
        self._setting("その他")
        before = SystemSetting.objects.count()
        record = self._create("その他")
        self.assertEqual(record.publish_status, "非公開")
        self.assertEqual(SystemSetting.objects.count(), before)

    def test_each_classification_uses_its_setting_and_accepts_public_or_private(self):
        from core.services.insight_records import create_insight, issue_insight_create_token
        for category, value in (("健康", "公開"), ("食事", "非公開"), ("その他", "公開")):
            self._setting(category, value)
            token = issue_insight_create_token(actor_id=self.staff.pk,
                facility_user_id=self.facility_user.pk, categories=(category,))
            record = create_insight(self.request, token=token, record_category=category,
                meal_menu_id=self.menu.pk if category == "食事" else None, content=f"{category}内容")
            self.assertEqual(record.publish_status, value)
            self.assertEqual(record.confirmation_status, "未確認")

    def test_missing_inactive_and_invalid_initial_settings_fail_closed(self):
        from core.services.insight_records import InsightOperationError, create_insight, issue_insight_create_token
        token = issue_insight_create_token(actor_id=self.staff.pk,
            facility_user_id=self.facility_user.pk, categories=("その他",))
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="内容")
        self.assertEqual(OtherRecord.objects.count(), 0)
        self._setting("その他", active=False)
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="内容")
        SystemSetting.objects.all().delete()
        self._setting("その他", "公開予定")
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="内容")
        self.assertEqual(OtherRecord.objects.count(), 0)

    def test_meal_classification_requires_a_same_day_menu_and_other_classes_forbid_it(self):
        from core.services.insight_records import InsightOperationError, create_insight, issue_insight_create_token
        token = issue_insight_create_token(actor_id=self.staff.pk,
            facility_user_id=self.facility_user.pk, categories=("食事", "健康"))
        self._setting("食事")
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="食事", meal_menu_id=None, content="内容")
        self._setting("健康")
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="健康", meal_menu_id=self.menu.pk, content="内容")
        old_menu = MealMenu.objects.create(target_date=self.target_date - timedelta(days=1),
            meal_type=MealMenu.MealType.BREAKFAST, menu_content="前日の食事")
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="食事", meal_menu_id=old_menu.pk, content="内容")
        self.assertEqual(OtherRecord.objects.count(), 0)

    def test_no4_outside_use_period_rejects_creation(self):
        from core.services.insight_records import InsightOperationError, create_insight, issue_insight_create_token
        self._setting("その他")
        self.facility_user.start_date = self.target_date + timedelta(days=1)
        self.facility_user.save(update_fields=("start_date",))
        token = issue_insight_create_token(actor_id=self.staff.pk,
            facility_user_id=self.facility_user.pk, categories=("その他",))
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="内容")
        self.assertFalse(OtherRecord.objects.exists())

    def test_separate_insights_for_same_user_day_category_and_recorder_are_allowed(self):
        first = self._create(content="一件目")
        second = self._create(content="二件目")
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(OtherRecord.objects.count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.23", operation_type="登録").count(), 2)

    def test_creation_writes_no29_snapshot_for_the_saved_record(self):
        record = self._create()
        history = OperationHistory.objects.get(target_entity="No.23", target_record_id=str(record.pk))
        self.assertEqual(history.operation_type, "登録")
        self.assertEqual(history.actor_type, "システム利用者")
        self.assertEqual(history.actor, self.staff)
        self.assertIsNone(history.change_details["before"])
        self.assertEqual(history.change_details["after"]["content"], record.content)
        self.assertEqual(history.change_details["after"]["record_category"], "その他")
        self.assertTrue(history.change_details["request_nonce"])

    def test_create_and_no29_audit_roll_back_together(self):
        from unittest.mock import patch
        from core.services.insight_records import InsightOperationError, create_insight, issue_insight_create_token
        self._setting("その他")
        token = issue_insight_create_token(actor_id=self.staff.pk,
            facility_user_id=self.facility_user.pk, categories=("その他",))
        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("audit failure")):
            with self.assertRaises(InsightOperationError):
                create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="内容")
        self.assertFalse(OtherRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23").exists())

    def test_create_replay_with_same_nonce_does_not_duplicate_record_or_history(self):
        from core.services.insight_records import create_insight, issue_insight_create_token
        self._setting("その他")
        token = issue_insight_create_token(actor_id=self.staff.pk,
            facility_user_id=self.facility_user.pk, categories=("その他",))
        first = create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="一度だけ")
        from core.services.insight_records import InsightOperationError
        with self.assertRaises(InsightOperationError):
            create_insight(self.request, token=token, record_category="その他", meal_menu_id=None, content="再送")
        self.assertEqual(OtherRecord.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.23").count(), 1)
        self.assertEqual(OtherRecord.objects.get().pk, first.pk)

    def test_classification_permission_requires_both_functions_for_health_and_meal(self):
        from core.services.insight_records import has_insight_permission
        for category, paired_code in (("健康", "HEALTH_RECORD"), ("食事", "MEAL_RECORD")):
            self.permissions[paired_code].create_permission = "DENY"
            self.permissions[paired_code].save(update_fields=("create_permission",))
            self.assertFalse(has_insight_permission(self.request, category, "create"))
            self.permissions[paired_code].create_permission = "ALLOW"
            self.permissions[paired_code].save(update_fields=("create_permission",))
        self.permissions["OTHER_RECORD"].create_permission = "DENY"
        self.permissions["OTHER_RECORD"].save(update_fields=("create_permission",))
        self.assertFalse(has_insight_permission(self.request, "その他", "create"))

    def test_creation_does_not_require_view_permission(self):
        self.permissions["OTHER_RECORD"].view_permission = "DENY"
        self.permissions["OTHER_RECORD"].save(update_fields=("view_permission",))
        record = self._create()
        self.assertEqual(record.content, "架空の気づき")

    def test_create_only_view_does_not_disclose_existing_record_content_or_status(self):
        from django.test import RequestFactory
        from core.views import insight_record_list
        self._create(content="秘密の既存気づき本文")
        self.permissions["OTHER_RECORD"].view_permission = "DENY"
        self.permissions["OTHER_RECORD"].save(update_fields=("view_permission",))
        req = RequestFactory().get("/staff/insights/")
        req.user = self.staff
        response = insight_record_list(req)
        body = response.content.decode()
        self.assertNotIn("秘密の既存気づき本文", body)
        self.assertNotIn("未確認あり", body)
        self.assertContains(response, "過去の記録を参照する権限はありません。")

    def test_list_discloses_only_categories_with_both_view_permissions(self):
        from django.test import RequestFactory
        from core.views import insight_record_list
        self._create("健康", content="非表示の健康気づき")
        self._create("その他", content="表示対象のその他気づき")
        self.permissions["HEALTH_RECORD"].view_permission = "DENY"
        self.permissions["HEALTH_RECORD"].save(update_fields=("view_permission",))
        req = RequestFactory().get("/staff/insights/")
        req.user = self.staff
        response = insight_record_list(req)
        body = response.content.decode()
        self.assertNotIn("非表示の健康気づき", body)
        self.assertIn("表示対象のその他気づき", body)

    def test_content_correction_resets_confirmation_and_hides_publication(self):
        from core.services.insight_records import confirm_insight, correct_insight, change_insight_publication
        record = self._create()
        confirm_insight(self.request, record_id=record.pk, token=self._record_token(record, "confirm"))
        record.refresh_from_db()
        change_insight_publication(self.request, record_id=record.pk,
            token=self._record_token(record, "publish"), publish_status="公開")
        record.refresh_from_db()
        correct_insight(self.request, record_id=record.pk, token=self._record_token(record, "edit"), content="訂正後")
        record.refresh_from_db()
        self.assertEqual(record.content, "訂正後")
        self.assertEqual(record.publish_status, "非公開")
        self.assertEqual(record.confirmation_status, "未確認")
        self.assertIsNone(record.confirmer_id)
        self.assertIsNone(record.confirmed_at)

    def test_no_change_correction_preserves_state_and_does_not_write_history(self):
        from core.services.insight_records import correct_insight
        record = self._create(content="同じ内容")
        before = OperationHistory.objects.filter(target_entity="No.23").count()
        result = correct_insight(self.request, record_id=record.pk,
            token=self._record_token(record, "edit"), content=" 同じ内容 ")
        self.assertEqual(result.publish_status, "非公開")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.23").count(), before)

    def test_confirm_is_single_record_and_writes_actor_and_time(self):
        from core.services.insight_records import confirm_insight
        record = self._create()
        confirm_insight(self.request, record_id=record.pk, token=self._record_token(record, "confirm"))
        record.refresh_from_db()
        self.assertEqual(record.confirmation_status, "確認済み")
        self.assertEqual(record.confirmer, self.staff)
        self.assertIsNotNone(record.confirmed_at)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.23", operation_type="確認").count(), 1)

    def test_confirmation_and_audit_are_rolled_back_together(self):
        from unittest.mock import patch
        from core.services.insight_records import InsightOperationError, confirm_insight
        record = self._create()
        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("audit failure")):
            with self.assertRaises(InsightOperationError):
                confirm_insight(self.request, record_id=record.pk, token=self._record_token(record, "confirm"))
        record.refresh_from_db()
        self.assertEqual(record.confirmation_status, "未確認")
        self.assertIsNone(record.confirmer_id)
        self.assertIsNone(record.confirmed_at)

    def test_content_correction_preserves_fixed_identity_fields(self):
        from core.services.insight_records import correct_insight
        record = self._create("食事", menu=self.menu)
        before = {name: getattr(record, name) for name in
                  ("record_category", "meal_menu_id", "facility_user_id", "recorder_id", "created_at")}
        correct_insight(self.request, record_id=record.pk,
            token=self._record_token(record, "edit"), content="訂正内容")
        record.refresh_from_db()
        self.assertEqual({name: getattr(record, name) for name in before}, before)

    def test_publication_change_keeps_confirmation_status(self):
        from core.services.insight_records import change_insight_publication
        record = self._create()
        record.confirmation_status = "確認済み"
        record.confirmer = self.staff
        record.confirmed_at = django_timezone.now()
        record.save(update_fields=("confirmation_status", "confirmer", "confirmed_at"))
        change_insight_publication(self.request, record_id=record.pk,
            token=self._record_token(record, "publish"), publish_status="公開")
        record.refresh_from_db()
        self.assertEqual(record.publish_status, "公開")
        self.assertEqual(record.confirmation_status, "確認済み")
        self.assertEqual(record.confirmer, self.staff)

    def test_delete_requires_reason_and_audit_failure_rolls_back(self):
        from unittest.mock import patch
        from core.services.insight_records import InsightOperationError, delete_insight
        record = self._create()
        with self.assertRaises(InsightOperationError):
            delete_insight(self.request, record_id=record.pk,
                token=self._record_token(record, "delete"), reason="   ")
        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("audit failure")):
            with self.assertRaises(InsightOperationError):
                delete_insight(self.request, record_id=record.pk,
                    token=self._record_token(record, "delete"), reason="重複誤登録")
        self.assertTrue(OtherRecord.objects.filter(pk=record.pk).exists())
        delete_insight(self.request, record_id=record.pk,
            token=self._record_token(record, "delete"), reason="重複誤登録")
        self.assertFalse(OtherRecord.objects.filter(pk=record.pk).exists())
        history = OperationHistory.objects.get(target_entity="No.23", operation_type="削除")
        self.assertEqual(history.change_details["reason"], "重複誤登録")
        self.assertEqual(history.change_details["before"]["content"], "架空の気づき")

    def test_stale_record_action_is_rejected_after_new_audit_history(self):
        from core.services.insight_records import confirm_insight, InsightOperationError
        record = self._create()
        old_token = self._record_token(record, "edit")
        confirm_insight(self.request, record_id=record.pk, token=self._record_token(record, "confirm"))
        with self.assertRaises(InsightOperationError):
            from core.services.insight_records import correct_insight
            correct_insight(self.request, record_id=record.pk, token=old_token, content="古い画面からの変更")
        record.refresh_from_db()
        self.assertEqual(record.content, "架空の気づき")

    def test_no23_reference_alone_blocks_no8_edit_and_delete(self):
        from core.services.meal_menus import MealMenuOperationError, delete_meal_menu, edit_meal_menu, issue_meal_menu_record_token
        self._create("食事", menu=self.menu)
        with self.assertRaises(MealMenuOperationError):
            edit_meal_menu(self.request, meal_menu_id=self.menu.pk,
                token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="edit"),
                menu_content="変更", notes="")
        with self.assertRaises(MealMenuOperationError):
            delete_meal_menu(self.request, meal_menu_id=self.menu.pk,
                token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="delete"),
                confirmed=True)

    def test_no23_reference_still_blocks_no8_after_no19_reference_is_removed(self):
        from core.services.meal_menus import MealMenuOperationError, delete_meal_menu, edit_meal_menu, issue_meal_menu_record_token
        self._create("食事", menu=self.menu)
        meal = MealRecord.objects.create(
            facility_user=self.facility_user, meal_menu=self.menu, recorder=self.staff,
            main_portion="完食", side_portion="8割", note_publish_status="非公開",
            confirmation_status="未確認", comment_publish_status="非公開",
        )
        meal.delete()
        with self.assertRaises(MealMenuOperationError):
            edit_meal_menu(self.request, meal_menu_id=self.menu.pk,
                token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="edit"),
                menu_content="変更", notes="")

    def test_database_constraints_reject_invalid_class_menu_status_and_blank_content(self):
        from django.db import transaction
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OtherRecord.objects.create(record_category="健康", meal_menu=self.menu,
                    facility_user=self.facility_user, recorder=self.staff, content="不整合",
                    publish_status="非公開")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OtherRecord.objects.create(record_category="その他", meal_menu=None,
                    facility_user=self.facility_user, recorder=self.staff, content="   ",
                    publish_status="非公開")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OtherRecord.objects.create(record_category="その他", meal_menu=None,
                    facility_user=self.facility_user, recorder=self.staff, content="不正状態",
                    publish_status="表示")

    def test_no19_and_no23_references_both_protect_no8_until_both_are_released(self):
        from core.services.meal_menus import MealMenuOperationError, delete_meal_menu, edit_meal_menu, issue_meal_menu_record_token
        self._create("食事", menu=self.menu)
        meal = MealRecord.objects.create(
            facility_user=self.facility_user, meal_menu=self.menu, recorder=self.staff,
            main_portion="完食", side_portion="8割", note_publish_status="非公開",
            confirmation_status="未確認", comment_publish_status="非公開",
        )
        with self.assertRaises(MealMenuOperationError):
            edit_meal_menu(self.request, meal_menu_id=self.menu.pk,
                token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="edit"),
                menu_content="変更", notes="")
        OtherRecord.objects.filter(record_category="食事").delete()
        with self.assertRaises(MealMenuOperationError):
            edit_meal_menu(self.request, meal_menu_id=self.menu.pk,
                token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="edit"),
                menu_content="変更", notes="")
        meal.delete()
        edit_meal_menu(self.request, meal_menu_id=self.menu.pk,
            token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="edit"),
            menu_content="参照解除後", notes="")
        self.menu.refresh_from_db()
        self.assertEqual(self.menu.menu_content, "参照解除後")
        delete_meal_menu(self.request, meal_menu_id=self.menu.pk,
            token=issue_meal_menu_record_token(actor_id=self.staff.pk, meal_menu=self.menu, operation="delete"),
            confirmed=True)
        self.assertFalse(MealMenu.objects.filter(pk=self.menu.pk).exists())

    def test_future_no26_reference_fails_closed_for_insight_deletion(self):
        from core.services.insight_records import InsightOperationError, delete_insight

        record = self._create()
        Notebook.objects.create(
            facility_user=record.facility_user,
            target_date=django_timezone.localdate(record.created_at),
            body="確認済み連絡帳",
            notebook_status=Notebook.Status.CONFIRMED,
            confirmer=self.staff,
            confirmed_at=django_timezone.now(),
        )
        with self.assertRaises(InsightOperationError):
            delete_insight(self.request, record_id=record.pk,
                token=self._record_token(record, "delete"), reason="誤登録")
        self.assertTrue(OtherRecord.objects.filter(pk=record.pk).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.23", operation_type="削除").exists())

    def test_insight_list_uses_scoped_assets_and_shows_only_authorized_user_rows(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {"date": self.target_date.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "core/staff-insight/staff-insight-theme.css?v=1.0")
        self.assertContains(response, "core/staff-insight/staff-insight.js?v=1.2")
        self.assertContains(response, "data-search=\"架空の気づき利用者\"")
        self.assertContains(response, "架空の気づき利用者")
        self.assertContains(response, "1名")
        self.assertContains(response, "本日の利用者一覧へ戻る")

    def test_create_form_starts_without_category_and_disables_hidden_meal_input(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {"date": self.target_date.isoformat()})
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('value="健康"', body)
        self.assertIn('value="食事"', body)
        self.assertIn('value="その他"', body)
        self.assertRegex(body, r'<select[^>]+name="meal_menu"[^>]+disabled')
        self.assertIn('data-meal-field hidden', body)
        self.assertNotIn('name="publish_status"', body)
        self.assertNotIn("公開初期値", body)
        self.assertNotIn("施設設定を確認できません", body)
        self.assertIn("確認状態", body)
        self.assertIn("未確認", body)

    def test_meal_entry_keeps_selected_target_date_and_uses_formal_menu_label(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/insights/", {
            "date": self.target_date.isoformat(), "facility_user_id": self.facility_user.pk,
            "category": "食事", "meal_menu_id": self.menu.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'name="facility_user_id" value="{self.facility_user.pk}"')
        self.assertContains(response, "昼食：架空の昼食")
        self.assertRegex(response.content.decode(), rf'<option value="{self.menu.pk}" selected')

    def test_invalid_create_reopens_only_target_user_modal_and_preserves_values(self):
        from core.services.insight_records import issue_insight_create_token

        self.client.force_login(self.staff)
        token = issue_insight_create_token(
            actor_id=self.staff.pk, facility_user_id=self.facility_user.pk,
            categories=("健康", "食事", "その他"),
        )
        response = self.client.post("/staff/insights/", {
            "target_date": self.target_date.isoformat(),
            "facility_user_id": str(self.facility_user.pk),
            "insight_action": "create", "operation_token": token,
            "record_category": "その他", "meal_menu": "", "content": "",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'id="insight-create-{self.facility_user.pk}"')
        self.assertContains(response, 'data-open-on-load="true"')
        self.assertContains(response, "記録分類・食事メニュー・記録内容を確認してください。")
        self.assertFalse(OtherRecord.objects.exists())

    def test_invalid_edit_reopens_record_history_and_keeps_existing_content(self):
        record = self._create(content="訂正前の表示内容")
        self.client.force_login(self.staff)
        response = self.client.post("/staff/insights/", {
            "target_date": self.target_date.isoformat(),
            "facility_user_id": str(self.facility_user.pk),
            "insight_action": "edit", "record_id": str(record.pk),
            "operation_token": self._record_token(record, "edit"), "content": "",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'id="insight-history-{self.facility_user.pk}"')
        self.assertContains(response, 'data-open-on-load="true"')
        self.assertContains(response, "入力内容を確認してください。")
        self.assertContains(response, "訂正前の表示内容")
        self.assertEqual(OtherRecord.objects.get(pk=record.pk).content, "訂正前の表示内容")


    def _enable_permission(self, business_function, *, create="ALLOW", delete="ALLOW", manage="ALLOW"):
        return FunctionPermission.objects.create(
            permission_role=self.role, business_function=business_function,
            view_permission="ALLOW", create_permission=create, edit_permission="ALLOW",
            delete_permission=delete, confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission=manage,
        )

    def _future_insight(self, facility_user, target_date):
        record = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER, meal_menu=None,
            facility_user=facility_user, recorder=self.staff, content="整合性テスト用記録",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
            confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED,
        )
        OtherRecord.objects.filter(pk=record.pk).update(
            created_at=django_timezone.make_aware(datetime.combine(target_date, datetime.min.time()))
        )
        return record

    def test_in120_no9_same_day_absence_is_rejected_when_no23_exists(self):
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change

        self._create("その他")
        self._enable_permission("VISIT_CHANGE")
        before_history = OperationHistory.objects.filter(target_entity="No.9").count()
        with self.assertRaises(VisitScheduleOperationError):
            create_visit_change(
                self.request, facility_user_id=self.facility_user.pk, target_date=self.target_date,
                category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                applicant_type=VisitPlanChange.ApplicantType.PERSON,
                applicant_name="架空の申請者", reason="架空の欠席理由",
            )
        self.assertEqual(OtherRecord.objects.count(), 1)
        self.assertEqual(VisitPlanChange.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.9").count(), before_history)

    def test_in120_no9_additional_use_cancel_is_rejected_if_no23_would_be_off_visit(self):
        from core.services.visit_schedule import VisitScheduleOperationError, cancel_visit_change

        target_date = self.target_date + timedelta(days=2)
        user = self._new_user("追加利用整合性対象", target_date=target_date,
                              attendance=WeeklyPlanVersion.DayValue.NO)
        change = self._visit_change(user, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                                    target_date=target_date)
        self._future_insight(user, target_date)
        self._enable_permission("VISIT_CHANGE")
        before_history = OperationHistory.objects.filter(target_entity="No.9").count()
        with self.assertRaises(VisitScheduleOperationError):
            cancel_visit_change(self.request, change_id=change.pk, reason="架空の取消理由")
        change.refresh_from_db()
        self.assertTrue(change.is_active)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.9").count(), before_history)

    def test_in120_no37_new_version_cannot_make_existing_no23_off_visit(self):
        from core.services.facility_operations import FacilityOperationError, WEEKLY_FIELDS, register_weekly_plan

        target_date = self.target_date + timedelta(days=2)
        self._future_insight(self.facility_user, target_date)
        self._enable_permission("BASIC_WEEKLY_PLAN", delete="NOT_APPLICABLE")
        before_versions = WeeklyPlanVersion.objects.filter(facility_user=self.facility_user).count()
        before_history = OperationHistory.objects.filter(target_entity="No.37").count()
        values = {"effective_date": target_date,
                  **{field: WeeklyPlanVersion.DayValue.NO for field in WEEKLY_FIELDS}}
        with self.assertRaises(FacilityOperationError):
            register_weekly_plan(self.request, self.facility_user, values)
        self.assertEqual(WeeklyPlanVersion.objects.filter(facility_user=self.facility_user).count(), before_versions)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.37").count(), before_history)

    def test_in120_no37_change_is_allowed_when_additional_use_preserves_no23_visit_day(self):
        from core.services.facility_operations import WEEKLY_FIELDS, register_weekly_plan

        target_date = self.target_date + timedelta(days=2)
        user = self._new_user("追加利用継続対象", target_date=self.target_date,
                              attendance=WeeklyPlanVersion.DayValue.NO)
        change = self._visit_change(user, VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                                    target_date=target_date)
        self._future_insight(user, target_date)
        self._enable_permission("BASIC_WEEKLY_PLAN", delete="NOT_APPLICABLE")
        values = {"effective_date": target_date,
                  **{field: WeeklyPlanVersion.DayValue.NO for field in WEEKLY_FIELDS}}
        result = register_weekly_plan(self.request, user, values)
        self.assertEqual(result.facility_user_id, user.pk)
        self.assertTrue(change.is_active)


class InsightVisitChangeConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.today = django_timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="No.23・No.9同時操作テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-RACE12345678", password="Insight-Race-Test-Password-1",
            full_name="同時操作テスト職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        for function in ("OTHER_RECORD", "VISIT_CHANGE"):
            FunctionPermission.objects.create(
                permission_role=self.role, business_function=function,
                view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
                delete_permission="ALLOW", confirm_permission="ALLOW", publish_permission="ALLOW",
                manage_permission="NOT_APPLICABLE",
            )
        self.facility_user = FacilityUser.objects.create(
            full_name="同時操作対象利用者", name_kana="ドウジソウサタイショウリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today,
        )
        weekdays = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
        WeeklyPlanVersion.objects.create(
            facility_user=self.facility_user, effective_date=self.today,
            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
            **{f"attendance_{day}": WeeklyPlanVersion.DayValue.YES for day in weekdays},
            **{f"bathing_{day}": WeeklyPlanVersion.DayValue.NO for day in weekdays},
        )
        FacilityOperationVersion.objects.create(
            effective_date=date(2000, 1, 1),
            sunday="営業", monday="営業", tuesday="営業", wednesday="営業",
            thursday="営業", friday="営業", saturday="営業",
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        SystemSetting.objects.create(
            setting_code="OTHER_RECORD_PUBLISH_STATUS", setting_name="その他公開初期値",
            setting_category="公開初期値", setting_value="非公開", value_type="区分", is_active=True,
        )

    def test_concurrent_insight_create_and_same_day_absence_cannot_both_commit(self):
        from types import SimpleNamespace
        from core.services.insight_records import create_insight, issue_insight_create_token
        from core.services.visit_schedule import create_visit_change, derive_daily_visit

        barrier = threading.Barrier(2)
        result_lock = threading.Lock()
        outcomes = []

        def run_insight():
            outcome = "insight-error:unexpected"
            close_old_connections()
            try:
                staff = SystemUser.objects.get(pk=self.staff.pk)
                request = SimpleNamespace(user=staff)
                token = issue_insight_create_token(
                    actor_id=staff.pk, facility_user_id=self.facility_user.pk,
                    categories=("その他",), target_date=self.today,
                )
                barrier.wait(timeout=10)
                create_insight(request, token=token, target_date=self.today,
                               record_category="その他", meal_menu_id=None, content="同時操作記録")
                outcome = "insight"
            except Exception as exc:
                outcome = f"insight-error:{type(exc).__name__}"
            finally:
                with result_lock:
                    outcomes.append(outcome)
                close_old_connections()

        def run_absence():
            outcome = "absence-error:unexpected"
            close_old_connections()
            try:
                staff = SystemUser.objects.get(pk=self.staff.pk)
                request = SimpleNamespace(user=staff)
                barrier.wait(timeout=10)
                create_visit_change(
                    request, facility_user_id=self.facility_user.pk, target_date=self.today,
                    category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                    applicant_type=VisitPlanChange.ApplicantType.PERSON,
                    applicant_name="架空の申請者", reason="同時操作テスト",
                )
                outcome = "absence"
            except Exception as exc:
                outcome = f"absence-error:{type(exc).__name__}"
            finally:
                with result_lock:
                    outcomes.append(outcome)
                close_old_connections()

        threads = [threading.Thread(target=run_insight), threading.Thread(target=run_absence)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertTrue(all(not thread.is_alive() for thread in threads), "同時操作テストが終了しませんでした。")
        self.assertEqual(len(outcomes), 2)
        self.assertFalse("insight" in outcomes and "absence" in outcomes)
        self.assertEqual(OtherRecord.objects.count() + VisitPlanChange.objects.count(), 1)
        if OtherRecord.objects.exists():
            self.assertIn(derive_daily_visit(self.facility_user, self.today).status, {"基本利用", "追加利用"})

    def test_concurrent_insight_create_and_no37_version_cannot_both_commit(self):
        from types import SimpleNamespace
        from core.services.facility_operations import WEEKLY_FIELDS, register_weekly_plan
        from core.services.insight_records import create_insight, issue_insight_create_token

        prior_date = self.today - timedelta(days=1)
        FacilityUser.objects.filter(pk=self.facility_user.pk).update(start_date=prior_date)
        WeeklyPlanVersion.objects.filter(facility_user=self.facility_user).update(effective_date=prior_date)
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="BASIC_WEEKLY_PLAN",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="NOT_APPLICABLE", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="ALLOW",
        )
        barrier = threading.Barrier(2)
        result_lock = threading.Lock()
        outcomes = []
        no_visit_values = {
            "effective_date": self.today,
            **{field: WeeklyPlanVersion.DayValue.NO for field in WEEKLY_FIELDS},
        }

        def run_insight():
            outcome = "insight-error:unexpected"
            close_old_connections()
            try:
                staff = SystemUser.objects.get(pk=self.staff.pk)
                request = SimpleNamespace(user=staff)
                token = issue_insight_create_token(
                    actor_id=staff.pk, facility_user_id=self.facility_user.pk,
                    categories=("その他",), target_date=self.today,
                )
                barrier.wait(timeout=10)
                create_insight(request, token=token, target_date=self.today,
                               record_category="その他", meal_menu_id=None, content="同時操作記録")
                outcome = "insight"
            except Exception as exc:
                outcome = f"insight-error:{type(exc).__name__}"
            finally:
                with result_lock:
                    outcomes.append(outcome)
                close_old_connections()

        def run_weekly_plan():
            outcome = "weekly-error:unexpected"
            close_old_connections()
            try:
                staff = SystemUser.objects.get(pk=self.staff.pk)
                request = SimpleNamespace(user=staff)
                user = FacilityUser.objects.get(pk=self.facility_user.pk)
                barrier.wait(timeout=10)
                register_weekly_plan(request, user, no_visit_values)
                outcome = "weekly"
            except Exception as exc:
                outcome = f"weekly-error:{type(exc).__name__}"
            finally:
                with result_lock:
                    outcomes.append(outcome)
                close_old_connections()

        threads = [threading.Thread(target=run_insight), threading.Thread(target=run_weekly_plan)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertTrue(all(not thread.is_alive() for thread in threads), "No.37同時操作テストが終了しませんでした。")
        self.assertEqual(len(outcomes), 2)
        self.assertFalse("insight" in outcomes and "weekly" in outcomes)
        committed_insight = OtherRecord.objects.exists()
        committed_weekly_version = WeeklyPlanVersion.objects.filter(facility_user=self.facility_user).count() == 2
        self.assertEqual(int(committed_insight) + int(committed_weekly_version), 1)


class ActivityMasterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="活動マスタテスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-ACTIVITY0001", password="Activity-Master-Test-Password-1",
            permission_role=cls.role, full_name="活動マスタ職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.permission = FunctionPermission.objects.create(
            permission_role=cls.role, business_function="ACTIVITY_MASTER",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )

    def setUp(self):
        from types import SimpleNamespace
        self.request = SimpleNamespace(user=self.staff)
        self.client.force_login(self.staff)

    def _set_permissions(self, *, view="ALLOW", create="ALLOW", edit="ALLOW", manage="ALLOW"):
        FunctionPermission.objects.filter(pk=self.permission.pk).update(
            view_permission=view, create_permission=create, edit_permission=edit, manage_permission=manage,
        )

    def _create(self, name, *, status="有効", category="体操"):
        from core.services.activity_master import create_activity, issue_create_token
        return create_activity(
            self.request, token=issue_create_token(actor_id=self.staff.pk), activity_name=name,
            activity_category=category, activity_description="説明", is_active=status,
        )

    def test_no5_contains_exactly_eight_attributes_and_eight_initial_categories(self):
        fields = {field.name for field in ActivityMaster._meta.fields}
        self.assertEqual(fields, {"id", "activity_name", "activity_category", "activity_description",
                                  "is_active", "sort_order", "created_at", "updated_at"})
        self.assertEqual(ActivityMaster._meta.pk.verbose_name, "活動マスタID")
        self.assertEqual(len(ActivityMaster.Category.choices), 8)
        self.assertFalse(any(field.is_relation for field in ActivityMaster._meta.fields))

    def test_active_create_requires_create_and_places_new_row_first_with_history(self):
        self._create("既存活動")
        row = self._create("新しい活動")
        self.assertEqual(row.sort_order, 0)
        self.assertEqual(list(ActivityMaster.objects.filter(is_active="有効").order_by("sort_order", "pk").values_list("activity_name", flat=True)),
                         ["新しい活動", "既存活動"])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.5", target_record_id=str(row.pk),
                                                          operation_type="登録").count(), 1)

    def test_inactive_create_requires_both_create_and_manage(self):
        from core.services.activity_master import ActivityMasterOperationError, create_activity, issue_create_token
        self._set_permissions(manage="DENY")
        with self.assertRaises(ActivityMasterOperationError):
            create_activity(self.request, token=issue_create_token(actor_id=self.staff.pk),
                            activity_name="無効", activity_category="その他", is_active="無効")
        self.assertEqual(ActivityMaster.objects.count(), 0)
        self._set_permissions(manage="ALLOW")
        row = self._create("無効", status="無効", category="その他")
        self.assertIsNone(row.sort_order)

    def test_unique_name_is_enforced_across_status_and_categories(self):
        from core.services.activity_master import ActivityMasterOperationError, create_activity, issue_create_token
        self._create("同名")
        with self.assertRaises(ActivityMasterOperationError):
            create_activity(self.request, token=issue_create_token(actor_id=self.staff.pk),
                            activity_name="同名", activity_category="音楽", is_active="無効")
        self.assertEqual(ActivityMaster.objects.count(), 1)

    def test_edit_and_manage_permissions_are_independent_and_combined_changes_require_both(self):
        from core.services.activity_master import ActivityMasterOperationError, edit_activity, issue_record_token
        row = self._create("変更対象")
        token = issue_record_token(actor_id=self.staff.pk, record=row, operation="edit")
        self._set_permissions(edit="DENY", manage="ALLOW")
        with self.assertRaises(ActivityMasterOperationError):
            edit_activity(self.request, record_id=row.pk, token=token, activity_name="編集",
                           activity_category="体操", activity_description="説明")
        edit_activity(self.request, record_id=row.pk, token=token, activity_name="変更対象",
                      activity_category="体操", activity_description="説明", is_active="無効")
        row.refresh_from_db()
        self.assertEqual(row.is_active, "無効")
        self._set_permissions(edit="ALLOW", manage="DENY")
        token = issue_record_token(actor_id=self.staff.pk, record=row, operation="edit")
        with self.assertRaises(ActivityMasterOperationError):
            edit_activity(self.request, record_id=row.pk, token=token, activity_name="編集",
                          activity_category="体操", activity_description="説明", is_active="有効")
        self.assertEqual(ActivityMaster.objects.get(pk=row.pk).activity_name, "変更対象")

    def test_disable_and_reenable_keep_record_identity_and_reenable_promotes(self):
        from core.services.activity_master import change_activity_status, issue_record_token
        first = self._create("一番目")
        second = self._create("二番目")
        token = issue_record_token(actor_id=self.staff.pk, record=second, operation="status")
        change_activity_status(self.request, record_id=second.pk, token=token, is_active="無効")
        self.assertTrue(ActivityMaster.objects.filter(pk=second.pk, is_active="無効").exists())
        second.refresh_from_db()
        token = issue_record_token(actor_id=self.staff.pk, record=second, operation="status")
        change_activity_status(self.request, record_id=second.pk, token=token, is_active="有効")
        self.assertEqual(list(ActivityMaster.objects.filter(is_active="有効").order_by("sort_order", "pk").values_list("pk", flat=True)),
                         [second.pk, first.pk])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.5", target_record_id=str(second.pk)).count(), 3)

    def test_null_order_rows_are_last_and_tied_by_primary_key(self):
        first = self._create("先頭")
        null_a = ActivityMaster.objects.create(activity_name="末尾A", activity_category="体操", sort_order=None)
        null_b = ActivityMaster.objects.create(activity_name="末尾B", activity_category="体操", sort_order=None)
        self.assertEqual(list(ActivityMaster.objects.filter(is_active="有効").order_by("sort_order", "pk").values_list("pk", flat=True)),
                         [first.pk, null_a.pk, null_b.pk])

    def test_order_save_updates_each_changed_row_and_rejects_stale_or_incomplete_lists(self):
        from core.services.activity_master import ActivityMasterOperationError, issue_order_token, save_activity_order
        a, b, c = self._create("順A"), self._create("順B"), self._create("順C")
        records = list(ActivityMaster.objects.filter(is_active="有効").order_by("sort_order", "pk"))
        token = issue_order_token(actor_id=self.staff.pk, records=records)
        stale_token = token
        before = OperationHistory.objects.filter(target_entity="No.5").count()
        save_activity_order(self.request, token=token, ordered_ids=[a.pk, b.pk, c.pk])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.5").count(), before + 2)
        with self.assertRaises(ActivityMasterOperationError):
            save_activity_order(self.request, token=stale_token, ordered_ids=[a.pk, b.pk, c.pk])
        stale = issue_order_token(actor_id=self.staff.pk, records=list(ActivityMaster.objects.filter(is_active="有効").order_by("sort_order", "pk")))
        with self.assertRaises(ActivityMasterOperationError):
            save_activity_order(self.request, token=stale, ordered_ids=[a.pk, b.pk])

    def test_order_save_requires_view_and_manage(self):
        self._set_permissions(manage="DENY")
        self.assertEqual(self.client.get("/staff/activity-masters/order/").status_code, 403)
        self._set_permissions(view="DENY", manage="ALLOW")
        self.assertEqual(self.client.get("/staff/activity-masters/order/").status_code, 403)

    def test_create_only_cannot_view_existing_activities_or_access_details(self):
        row = self._create("閲覧非許可")
        self._set_permissions(view="DENY", edit="ALLOW", manage="DENY")
        response = self.client.get("/staff/activity-masters/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["rows"], [])
        self.assertEqual(self.client.get(f"/staff/activity-masters/{row.pk}/edit/").status_code, 403)
        self.assertNotContains(response, "閲覧非許可")

    def test_http_create_defaults_active_and_status_post_requires_manage(self):
        from core.services.activity_master import issue_create_token
        payload = {"operation_token": issue_create_token(actor_id=self.staff.pk),
                   "activity_name": "画面登録", "activity_category": "交流", "activity_description": ""}
        response = self.client.post("/staff/activity-masters/", payload)
        self.assertEqual(response.status_code, 302, response.content.decode())
        row = ActivityMaster.objects.get(activity_name="画面登録")
        self.assertEqual(row.is_active, "有効")
        self._set_permissions(manage="DENY")
        status_token = __import__("core.services.activity_master", fromlist=["issue_record_token"]).issue_record_token(
            actor_id=self.staff.pk, record=row, operation="status")
        self.assertEqual(self.client.post(f"/staff/activity-masters/{row.pk}/status/", {
            "operation_token": status_token, "is_active": "無効",
        }).status_code, 403)
        row.refresh_from_db()
        self.assertEqual(row.is_active, "有効")

    def test_audit_failure_rolls_back_creation(self):
        from core.services.activity_master import create_activity, issue_create_token
        with patch("core.services.activity_master.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                create_activity(self.request, token=issue_create_token(actor_id=self.staff.pk),
                                activity_name="監査失敗", activity_category="体操")
        self.assertFalse(ActivityMaster.objects.filter(activity_name="監査失敗").exists())

    def test_double_submission_token_cannot_create_duplicate(self):
        from core.services.activity_master import ActivityMasterOperationError, create_activity, issue_create_token
        token = issue_create_token(actor_id=self.staff.pk)
        create_activity(self.request, token=token, activity_name="二重送信", activity_category="音楽")
        with self.assertRaises(ActivityMasterOperationError):
            create_activity(self.request, token=token, activity_name="二重送信", activity_category="音楽")
        self.assertEqual(ActivityMaster.objects.filter(activity_name="二重送信").count(), 1)


class ActivityPlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="活動予定テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-ACTPLAN00001", password="Activity-Plan-Test-Password-1",
            permission_role=cls.role, full_name="活動予定職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.other_staff = SystemUser.objects.create_user(
            login_identifier="PA-ACTPLAN00002", password="Activity-Plan-Test-Password-2",
            permission_role=cls.role, full_name="別の活動予定職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.permission = FunctionPermission.objects.create(
            permission_role=cls.role, business_function="ACTIVITY_PLAN",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.ALLOW,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )

    def setUp(self):
        from types import SimpleNamespace
        self.request = SimpleNamespace(user=self.staff)
        self.client.force_login(self.staff)
        self.master_a = ActivityMaster.objects.create(activity_name="体操A", activity_category="体操", sort_order=2)
        self.master_b = ActivityMaster.objects.create(activity_name="体操B", activity_category="体操", sort_order=1)

    def _create(self, **overrides):
        from core.services.activity_plans import create_activity_plan, issue_create_token
        values = {
            "activity_master_id": self.master_a.pk, "target_date": date(2026, 11, 9),
            "start_time": None, "end_time": None, "plan_description": "", "place": "施設内",
            "assigned_staff_id": None, "notes": "",
        }
        values.update(overrides)
        return create_activity_plan(self.request, token=issue_create_token(actor_id=self.staff.pk), **values)

    def test_no6_has_exactly_eleven_attributes_and_correct_foreign_keys(self):
        fields = {field.name for field in ActivityPlan._meta.fields}
        self.assertEqual(fields, {
            "id", "activity_master", "target_date", "start_time", "end_time", "plan_description",
            "place", "assigned_staff", "notes", "created_at", "updated_at",
        })
        self.assertEqual(ActivityPlan._meta.pk.verbose_name, "活動予定ID")
        self.assertEqual(ActivityPlan._meta.get_field("activity_master").remote_field.on_delete, __import__("django.db.models", fromlist=["PROTECT"]).PROTECT)
        self.assertEqual(ActivityPlan._meta.get_field("assigned_staff").remote_field.model, SystemUser)
        self.assertTrue(ActivityPlan._meta.get_field("assigned_staff").null)

    def test_create_allows_undecided_time_and_writes_no6_history(self):
        row = self._create(plan_description="当日内容", notes="備考")
        self.assertIsNone(row.start_time)
        self.assertIsNone(row.end_time)
        history = OperationHistory.objects.get(target_entity="No.6", target_record_id=str(row.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.CREATE)
        self.assertEqual(history.actor_id, self.staff.pk)
        self.assertEqual(history.change_details["after"]["activity_master_id"], self.master_a.pk)

    def test_time_pair_and_order_are_checked_by_service_and_database(self):
        from core.services.activity_plans import ActivityPlanOperationError
        with self.assertRaises(ActivityPlanOperationError):
            self._create(start_time="09:00", end_time=None)
        with self.assertRaises(ActivityPlanOperationError):
            self._create(start_time="10:00", end_time="10:00")
        with self.assertRaises(ActivityPlanOperationError):
            self._create(start_time="11:00", end_time="10:00")
        self.assertEqual(ActivityPlan.objects.count(), 0)

    def test_same_staff_overlap_is_rejected_but_other_staff_and_unassigned_are_allowed(self):
        self._create(start_time="09:00", end_time="10:00", assigned_staff_id=self.staff.pk)
        from core.services.activity_plans import ActivityPlanOperationError
        with self.assertRaises(ActivityPlanOperationError):
            self._create(start_time="09:30", end_time="10:30", assigned_staff_id=self.staff.pk)
        other = self._create(start_time="09:30", end_time="10:30", assigned_staff_id=self.other_staff.pk)
        unassigned = self._create(start_time="09:30", end_time="10:30")
        self.assertEqual(ActivityPlan.objects.count(), 3)
        self.assertEqual(other.assigned_staff_id, self.other_staff.pk)
        self.assertIsNone(unassigned.assigned_staff_id)

    def test_adjacent_time_slots_are_allowed_and_other_date_does_not_overlap(self):
        self._create(start_time="09:00", end_time="10:00", assigned_staff_id=self.staff.pk)
        self._create(start_time="10:00", end_time="11:00", assigned_staff_id=self.staff.pk)
        self._create(start_time="09:30", end_time="10:30", assigned_staff_id=self.staff.pk,
                     target_date=date(2026, 11, 10))
        self.assertEqual(ActivityPlan.objects.count(), 3)

    def test_disabled_existing_master_is_preserved_but_cannot_be_selected_for_new_plan(self):
        from core.services.activity_plans import ActivityPlanOperationError, issue_record_token, update_activity_plan
        row = self._create()
        ActivityMaster.objects.filter(pk=self.master_a.pk).update(is_active="無効")
        updated = update_activity_plan(
            self.request, record_id=row.pk,
            token=issue_record_token(actor_id=self.staff.pk, record=row, operation="edit"),
            activity_master_id=self.master_a.pk, target_date=row.target_date,
            plan_description="説明を変更", place="施設内", notes="", assigned_staff_id=None,
        )
        self.assertEqual(updated.activity_master_id, self.master_a.pk)
        with self.assertRaises(ActivityPlanOperationError):
            self._create(activity_master_id=self.master_a.pk)
        self.assertEqual(ActivityPlan.objects.count(), 1)

    def test_update_stale_token_double_submission_and_delete_history(self):
        from core.services.activity_plans import (
            ActivityPlanOperationError, delete_activity_plan, issue_record_token, update_activity_plan,
        )
        row = self._create(start_time="09:00", end_time="10:00")
        stale = issue_record_token(actor_id=self.staff.pk, record=row, operation="edit")
        current = issue_record_token(actor_id=self.staff.pk, record=row, operation="edit")
        update_activity_plan(self.request, record_id=row.pk, token=current, activity_master_id=self.master_a.pk,
                             target_date=row.target_date, start_time="10:00", end_time="11:00",
                             plan_description="変更", place="施設内", assigned_staff_id=None, notes="備考")
        with self.assertRaises(ActivityPlanOperationError):
            update_activity_plan(self.request, record_id=row.pk, token=stale,
                                 activity_master_id=self.master_a.pk, target_date=row.target_date,
                                 start_time="10:00", end_time="11:00", place="施設内")
        row.refresh_from_db()
        delete_token = issue_record_token(actor_id=self.staff.pk, record=row, operation="delete")
        delete_activity_plan(self.request, record_id=row.pk, token=delete_token)
        self.assertFalse(ActivityPlan.objects.filter(pk=row.pk).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.6", target_record_id=str(row.pk)).count(), 3)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.6", target_record_id=str(row.pk)).latest("pk").operation_type,
                         OperationHistory.OperationType.DELETE)


class ActivityRecordTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="活動記録テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-ACTREC000001", password="Activity-Record-Test-Password-1",
            permission_role=cls.role, full_name="活動記録職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.permission = FunctionPermission.objects.create(
            permission_role=cls.role, business_function="ACTIVITY_RECORD",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW", delete_permission="ALLOW",
            confirm_permission="NOT_APPLICABLE", publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.request = SimpleNamespace(user=self.staff)
        self.today = django_timezone.localdate()
        self.master = ActivityMaster.objects.create(activity_name="体操活動記録", activity_category="体操")
        self.other_master = ActivityMaster.objects.create(activity_name="その他活動記録", activity_category="その他")
        self.user_a = FacilityUser.objects.create(
            full_name="活動対象A", name_kana="かつどうたいしょうえー", care_level="要介護1", start_date=date(2020, 1, 1),
        )
        self.user_b = FacilityUser.objects.create(
            full_name="活動対象B", name_kana="かつどうたいしょうびー", care_level="要介護1", start_date=date(2020, 1, 1),
        )
        operation_values = {
            day: FacilityOperationVersion.DayValue.OPEN
            for day in ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
        }
        FacilityOperationVersion.objects.create(
            effective_date=self.today - timedelta(days=30), **operation_values,
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        weekly_values = {
            **{f"attendance_{day}": WeeklyPlanVersion.DayValue.YES for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
            **{f"bathing_{day}": WeeklyPlanVersion.DayValue.YES for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
        }
        for user in (self.user_a, self.user_b):
            WeeklyPlanVersion.objects.create(
                facility_user=user, effective_date=self.today - timedelta(days=30), **weekly_values,
            )
        self.plan = ActivityPlan.objects.create(activity_master=self.master, target_date=self.today, place="施設内")

    def _create(self, *, user_ids=None, planned=True, activity_id=None, attendance="参加", supplement=""):
        from core.services.activity_records import create_activity_records, issue_batch_token
        return create_activity_records(self.request, token=issue_batch_token(
            actor_id=self.staff.pk, facility_user_ids=user_ids or [self.user_a.pk], planned=planned,
            activity_id=activity_id or self.plan.pk if planned else activity_id or self.master.pk,
            attendance=attendance, supplement=supplement,
        ))

    def test_no21_registration_is_rejected_on_same_day_closure_without_history(self):
        from core.services.activity_records import ActivityRecordOperationError
        FacilityCalendar.objects.create(target_date=self.today, day_type=FacilityCalendar.DayType.CLOSED)
        with self.assertRaises(ActivityRecordOperationError):
            self._create()
        self.assertFalse(ActivityRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.21").exists())

    def test_no21_has_exactly_nine_attributes_and_xor_database_constraint(self):
        self.assertEqual({field.name for field in ActivityRecord._meta.fields}, {
            "id", "facility_user", "activity_plan", "activity_master", "recorder", "attendance",
            "supplement", "created_at", "updated_at",
        })
        self.assertEqual(ActivityRecord._meta.get_field("facility_user").remote_field.model, FacilityUser)
        self.assertEqual(ActivityRecord._meta.get_field("activity_plan").remote_field.model, ActivityPlan)
        self.assertEqual(ActivityRecord._meta.get_field("activity_master").remote_field.model, ActivityMaster)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActivityRecord.objects.create(facility_user=self.user_a, recorder=self.staff, attendance="参加")
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActivityRecord.objects.create(facility_user=self.user_a, activity_plan=self.plan,
                activity_master=self.master, recorder=self.staff, attendance="参加")

    def test_batch_planned_records_are_individual_and_protect_no6(self):
        from core.services.activity_plans import ActivityPlanOperationError, delete_activity_plan, issue_record_token, update_activity_plan
        from core.services.activity_records import ActivityRecordOperationError
        rows = self._create(user_ids=[self.user_a.pk, self.user_b.pk], supplement="音楽に合わせた体操")
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.facility_user_id for row in rows}, {self.user_a.pk, self.user_b.pk})
        self.assertTrue(all(row.activity_plan_id == self.plan.pk and row.activity_master_id is None for row in rows))
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.21", operation_type="登録").count(), 2)
        token = issue_record_token(actor_id=self.staff.pk, record=self.plan, operation="edit")
        with self.assertRaises(ActivityPlanOperationError):
            update_activity_plan(self.request, record_id=self.plan.pk, token=token,
                activity_master_id=self.master.pk, target_date=self.today, place="別室")
        with self.assertRaises(ActivityPlanOperationError):
            delete_activity_plan(self.request, record_id=self.plan.pk,
                token=issue_record_token(actor_id=self.staff.pk, record=self.plan, operation="delete"))
        with self.assertRaises(ActivityRecordOperationError):
            self._create()

    def test_unplanned_today_only_no5_reference_allows_multiple_and_blocks_same_nonce_replay(self):
        from core.services.activity_records import (
            ActivityRecordOperationError, create_activity_records, issue_batch_token,
        )

        first = self._create(
            planned=False, activity_id=self.other_master.pk, attendance="参加", supplement="園芸"
        )[0]
        second = self._create(
            planned=False, activity_id=self.other_master.pk, attendance="不参加", supplement="折り紙"
        )[0]
        same_content_new_operation = self._create(
            planned=False, activity_id=self.other_master.pk, attendance="不参加", supplement="折り紙"
        )[0]
        self.assertEqual(
            [first.activity_plan_id, second.activity_plan_id, same_content_new_operation.activity_plan_id],
            [None, None, None],
        )
        self.assertEqual(
            {first.activity_master_id, second.activity_master_id, same_content_new_operation.activity_master_id},
            {self.other_master.pk},
        )
        self.assertEqual(
            [first.supplement, second.supplement, same_content_new_operation.supplement],
            ["園芸", "折り紙", "折り紙"],
        )

        batch_token = issue_batch_token(
            actor_id=self.staff.pk, facility_user_ids=[self.user_a.pk, self.user_b.pk],
            planned=False, activity_id=self.other_master.pk, attendance="参加", supplement="園芸",
        )
        batch_rows = create_activity_records(self.request, token=batch_token)
        self.assertEqual({row.facility_user_id for row in batch_rows}, {self.user_a.pk, self.user_b.pk})
        self.assertEqual(ActivityRecord.objects.count(), 5)

        histories = list(OperationHistory.objects.filter(
            target_entity="No.21", operation_type=OperationHistory.OperationType.CREATE,
        ).order_by("pk"))
        self.assertEqual(len(histories), 5)
        self.assertEqual(
            {history.change_details["request_nonce"] for history in histories[-2:]},
            {histories[-1].change_details["request_nonce"]},
        )
        self.assertEqual(
            {history.target_record_id for history in histories[-2:]},
            {str(row.pk) for row in batch_rows},
        )

        with self.assertRaises(ActivityRecordOperationError):
            create_activity_records(self.request, token=batch_token)
        self.assertEqual(ActivityRecord.objects.count(), 5)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.21", operation_type=OperationHistory.OperationType.CREATE,
        ).count(), 5)

    def test_edit_only_changes_attendance_and_supplement_and_delete_requires_reason(self):
        from core.services.activity_records import (
            ActivityRecordOperationError, delete_activity_record, issue_record_token, update_activity_record,
        )
        record = self._create()[0]
        changed = update_activity_record(self.request, record_id=record.pk,
            token=issue_record_token(actor_id=self.staff.pk, record=record, operation="edit"),
            attendance="不参加", supplement="休憩")
        self.assertEqual(changed.attendance, "不参加")
        record.refresh_from_db()
        with self.assertRaises(ActivityRecordOperationError):
            delete_activity_record(self.request, record_id=record.pk,
                token=issue_record_token(actor_id=self.staff.pk, record=record, operation="delete"), reason="  ")
        delete_activity_record(self.request, record_id=record.pk,
            token=issue_record_token(actor_id=self.staff.pk, record=record, operation="delete"), reason="誤登録")
        history = OperationHistory.objects.get(target_entity="No.21", target_record_id=str(record.pk), operation_type="削除")
        self.assertEqual(history.change_details["reason"], "誤登録")
        self.assertFalse(ActivityRecord.objects.filter(pk=record.pk).exists())

    def test_audit_failure_rolls_back_record_creation_and_independent_create_permission(self):
        from core.services.activity_records import create_activity_records
        from core.services.activity_records import issue_batch_token
        with patch("core.services.activity_records.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                self._create()
        self.assertEqual(ActivityRecord.objects.count(), 0)
        FunctionPermission.objects.filter(pk=self.permission.pk).update(view_permission="DENY")
        response = self.client.get("/staff/activity-records/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "活動記録職員")
        self.assertContains(response, "対象を確認する")
        token = issue_batch_token(actor_id=self.staff.pk, facility_user_ids=[self.user_a.pk], planned=True,
            activity_id=self.plan.pk, attendance="参加", supplement="")
        records = create_activity_records(self.request, token=token)
        self.assertEqual(len(records), 1)

    def test_http_flow_requires_confirmation_and_filters_record_text_without_view_right(self):
        initial = self.client.get("/staff/activity-records/")
        self.assertEqual(initial.status_code, 200)
        self.assertContains(initial, "対象者全員を選択")
        response = self.client.post("/staff/activity-records/", {
            "action": "prepare_batch", "activity_type": "planned", "activity_plan": str(self.plan.pk),
            "facility_users": [str(self.user_a.pk)], "attendance": "参加", "supplement": "体操",
            "target_date": self.today.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "登録前の確認")
        self.assertContains(response, self.master.activity_name)
        self.assertEqual(ActivityRecord.objects.count(), 0)
        FunctionPermission.objects.filter(pk=self.permission.pk).update(view_permission="DENY")
        hidden = self.client.get("/staff/activity-records/")
        self.assertNotContains(hidden, "活動記録の活動予定")
        self.assertNotContains(hidden, "この日の活動記録はありません")

    def test_new_record_candidates_require_daily_visit_and_form_is_bound_to_target_day(self):
        from core.services.visit_schedule import derive_daily_visit
        VisitPlanChange.objects.create(
            facility_user=self.user_b, target_date=self.today,
            change_category=VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY, applicant_name="テスト",
            reason="予定欠席テスト", is_active=True,
        )
        self.assertEqual(derive_daily_visit(self.user_b, self.today).status, "予定欠席")
        response = self.client.get(f"/staff/activity-records/?date={self.today.isoformat()}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([user.pk for user in response.context["eligible_users"]], [self.user_a.pk])
        self.assertEqual(list(response.context["form"].fields["activity_plan"].queryset), [self.plan])
        mismatch = self.client.get(
            f"/staff/activity-records/?date={(self.today - timedelta(days=1)).isoformat()}&plan_id={self.plan.pk}"
        )
        self.assertEqual(mismatch.status_code, 200)
        self.assertEqual(mismatch.context["target_date"], self.today - timedelta(days=1))
        self.assertFalse(mismatch.context["form"].fields["activity_plan"].queryset.exists())
        self.assertContains(mismatch, "選択した活動予定と対象日が一致しません")

    def test_signed_batch_target_date_mismatch_is_rejected_before_writing(self):
        from core.services.activity_records import ActivityRecordOperationError, create_activity_records, issue_batch_token
        token = issue_batch_token(
            actor_id=self.staff.pk, facility_user_ids=[self.user_a.pk], planned=True,
            activity_id=self.plan.pk, attendance="参加", supplement="",
            target_date=self.today - timedelta(days=1),
        )
        with self.assertRaises(ActivityRecordOperationError):
            create_activity_records(self.request, token=token)
        self.assertFalse(ActivityRecord.objects.exists())

    def test_activity_results_are_grouped_by_plan_identity(self):
        second_plan = ActivityPlan.objects.create(
            activity_master=self.master, target_date=self.today, place="別室",
        )
        self._create(user_ids=[self.user_a.pk], activity_id=self.plan.pk)
        self._create(user_ids=[self.user_b.pk], activity_id=second_plan.pk)
        response = self.client.get(f"/staff/activity-records/?date={self.today.isoformat()}")
        self.assertEqual(response.status_code, 200)
        groups = response.context["records"]
        self.assertEqual(len(groups), 2)
        self.assertEqual({group["activity"].pk for group in groups}, {self.master.pk})
        self.assertEqual({len(group["records"]) for group in groups}, {1})

class ActivityPlanRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ActivityPlanTests.setUpTestData.__func__(cls)

    def setUp(self):
        ActivityPlanTests.setUp(self)

    def _create(self, **overrides):
        return ActivityPlanTests._create(self, **overrides)

    def test_audit_failure_rolls_back_create_edit_and_delete(self):
        from core.services.activity_plans import delete_activity_plan, issue_record_token, update_activity_plan
        with patch("core.services.activity_plans.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                self._create()
        self.assertEqual(ActivityPlan.objects.count(), 0)
        row = self._create()
        token = issue_record_token(actor_id=self.staff.pk, record=row, operation="edit")
        with patch("core.services.activity_plans.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                update_activity_plan(self.request, record_id=row.pk, token=token,
                                     activity_master_id=self.master_a.pk, target_date=date(2026, 11, 10),
                                     place="施設内")
        row.refresh_from_db()
        self.assertEqual(row.target_date, date(2026, 11, 9))
        token = issue_record_token(actor_id=self.staff.pk, record=row, operation="delete")
        with patch("core.services.activity_plans.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                delete_activity_plan(self.request, record_id=row.pk, token=token)
        self.assertTrue(ActivityPlan.objects.filter(pk=row.pk).exists())


class ActivityObservationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="活動観察記録テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-ACTOBS000001", password="Activity-Observation-Test-Password-1",
            permission_role=cls.role, full_name="観察職員A", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED, credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.staff_b = SystemUser.objects.create_user(
            login_identifier="PA-ACTOBS000002", password="Activity-Observation-Test-Password-2",
            permission_role=cls.role, full_name="観察職員B", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED, credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.observation_permission = FunctionPermission.objects.create(
            permission_role=cls.role, business_function="ACTIVITY_OBSERVATION",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE", publish_permission="ALLOW",
            manage_permission="NOT_APPLICABLE",
        )
        cls.activity_permission = FunctionPermission.objects.create(
            permission_role=cls.role, business_function="ACTIVITY_RECORD",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.request = SimpleNamespace(user=self.staff)
        self.today = django_timezone.localdate()
        self.master = ActivityMaster.objects.create(activity_name="観察対象体操", activity_category="体操")
        self.other_master = ActivityMaster.objects.create(activity_name="観察対象その他", activity_category="その他")
        self.user = FacilityUser.objects.create(
            full_name="観察対象利用者", name_kana="かんさつたいしょう", care_level="要介護1",
            start_date=date(2020, 1, 1),
        )
        self.plan = ActivityPlan.objects.create(activity_master=self.master, target_date=self.today, place="施設内")
        self.planned_parent = ActivityRecord.objects.create(
            facility_user=self.user, activity_plan=self.plan, recorder=self.staff, attendance="参加",
        )
        self.setting = SystemSetting.objects.create(
            setting_code="ACTIVITY_OBSERVATION_PUBLISH_STATUS", setting_name="活動観察記録公開初期値",
            setting_category="公開初期値", setting_value="非公開", value_type="区分", is_active=True,
        )

    def _token(self, parent=None, *, user=None, category="様子・反応", content="笑顔で参加"):
        from core.services.activity_observations import issue_create_token
        return issue_create_token(
            actor_id=(user or self.staff).pk, activity_record_id=(parent or self.planned_parent).pk,
            record_category=category, content=content,
        )

    def _create(self, parent=None, *, user=None, limited_selection=None, content="笑顔で参加"):
        from core.services.activity_observations import create_observation, issue_create_token
        actor = user or self.staff
        return create_observation(SimpleNamespace(user=actor), token=issue_create_token(
            actor_id=actor.pk, activity_record_id=(parent or self.planned_parent).pk,
            record_category="様子・反応", content=content, limited_selection=limited_selection,
        ))

    def _record_token(self, record, operation):
        from core.services.activity_observations import issue_record_token
        return issue_record_token(actor_id=self.staff.pk, record=record, operation=operation)

    def test_selection_form_shows_full_name_and_preserves_selected_user_id(self):
        from core.forms import ActivityObservationSelectionForm

        second_user = FacilityUser.objects.create(
            full_name="西川 デモ子", name_kana="にしかわ でもこ", care_level="要介護1",
            start_date=date(2020, 1, 1),
        )
        selection_date = self.today + timedelta(days=1)
        response = self.client.get("/staff/activity-observations/", {
            "facility_user": str(self.user.pk), "target_date": selection_date.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user.full_name)
        self.assertContains(response, second_user.full_name)
        self.assertNotContains(response, "FacilityUser object")
        form = response.context["selection_form"]
        self.assertEqual(form.cleaned_data["facility_user"].pk, self.user.pk)
        self.assertEqual(
            list(form.fields["facility_user"].queryset.values_list("pk", flat=True)),
            [self.user.pk, second_user.pk],
        )

    def test_t01_planned_no6_to_no21_to_no22_parent_chain(self):
        observation = self._create()
        self.assertEqual(observation.activity_record.activity_plan_id, self.plan.pk)
        self.assertIsNone(observation.activity_record.activity_master_id)

    def test_no21_parent_blocks_same_day_closure_before_no22_registration(self):
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="CALENDAR_EXCEPTION",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW", delete_permission="ALLOW",
            confirm_permission="NOT_APPLICABLE", publish_permission="NOT_APPLICABLE", manage_permission="ALLOW",
        )
        FacilityOperationVersion.objects.create(
            effective_date=self.today - timedelta(days=30), sunday="営業", monday="営業", tuesday="営業",
            wednesday="営業", thursday="営業", friday="営業", saturday="営業", holiday_policy="原則営業",
        )
        with self.assertRaises(FacilityCalendarError):
            change_calendar_exception(
                self.request, action="emergency_close", target_date=self.today,
                nonce=uuid4().hex, reason="No.21親レコード保護確認", confirm_change=True, before_open=True,
                expected=_calendar_closure_expected(self.today),
            )
        observation = self._create()
        self.assertIsNotNone(observation.pk)
        self.assertFalse(FacilityCalendar.objects.filter(target_date=self.today).exists())

    def test_t02_unplanned_no5_to_no21_to_no22_parent_chain(self):
        parent = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=self.other_master, recorder=self.staff,
            attendance="参加", supplement="園芸",
        )
        observation = self._create(parent)
        self.assertEqual(observation.activity_record.activity_master_id, self.other_master.pk)
        self.assertIsNone(observation.activity_record.activity_plan_id)

    def test_t03_multiple_staff_create_individual_observations(self):
        first = self._create(content="午前の様子")
        second = self._create(user=self.staff_b, content="午後の様子")
        self.assertEqual(first.activity_record_id, second.activity_record_id)
        self.assertEqual({first.recorder_id, second.recorder_id}, {self.staff.pk, self.staff_b.pk})
        self.assertEqual(ActivityObservationRecord.objects.count(), 2)

    def test_t04_same_day_same_master_distinct_no21_selection_stays_with_selected_parent(self):
        from core.services.activity_observations import limited_parent_candidates
        first = ActivityRecord.objects.create(facility_user=self.user, activity_master=self.other_master,
            recorder=self.staff, attendance="参加", supplement="園芸")
        second = ActivityRecord.objects.create(facility_user=self.user, activity_master=self.other_master,
            recorder=self.staff, attendance="参加", supplement="折り紙")
        candidates = limited_parent_candidates(facility_user_id=self.user.pk, target_date=self.today)
        self.assertTrue({first.pk, second.pk}.issubset({row["id"] for row in candidates}))
        observation = self._create(second, limited_selection=(self.user.pk, self.today))
        self.assertEqual(observation.activity_record_id, second.pk)

    def test_t05_invalid_required_values_and_parent_id_do_not_partially_save(self):
        from core.services.activity_observations import (
            ActivityObservationOperationError, create_observation, issue_create_token,
        )
        before = OperationHistory.objects.filter(target_entity="No.22").count()
        with self.assertRaises(ActivityObservationOperationError):
            create_observation(self.request, token=issue_create_token(actor_id=self.staff.pk,
                activity_record_id=self.planned_parent.pk, record_category="invalid", content="内容"))
        with self.assertRaises(ActivityObservationOperationError):
            create_observation(self.request, token=issue_create_token(actor_id=self.staff.pk,
                activity_record_id=99999999, record_category="様子・反応", content="内容"))
        with self.assertRaises(ActivityObservationOperationError):
            create_observation(self.request, token=issue_create_token(actor_id=self.staff.pk,
                activity_record_id=self.planned_parent.pk, record_category="様子・反応", content="   "))
        self.assertEqual(ActivityObservationRecord.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.22").count(), before)

    def test_t06_current_no32_initial_value_applies_without_publish_permission(self):
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(publish_permission="DENY")
        row = self._create()
        self.assertEqual(row.publish_status, "非公開")

    def test_t07_missing_inactive_or_invalid_no32_value_fails_closed(self):
        from core.services.activity_observations import ActivityObservationOperationError
        self.setting.delete()
        with self.assertRaises(ActivityObservationOperationError):
            self._create()
        self.assertEqual(SystemSetting.objects.filter(setting_code="ACTIVITY_OBSERVATION_PUBLISH_STATUS").count(), 0)
        self.setting = SystemSetting.objects.create(
            setting_code="ACTIVITY_OBSERVATION_PUBLISH_STATUS", setting_name="活動観察記録公開初期値",
            setting_category="公開初期値", setting_value="不正値", value_type="区分", is_active=True,
        )
        with self.assertRaises(ActivityObservationOperationError):
            self._create()
        self.setting.setting_category = "日中記録の公開初期値"
        self.setting.setting_value = "公開"
        self.setting.is_active = True
        self.setting.save()
        with self.assertRaises(ActivityObservationOperationError):
            self._create()
        self.setting.setting_value = "公開"
        self.setting.setting_category = "公開初期値"
        self.setting.is_active = False
        self.setting.save()
        with self.assertRaises(ActivityObservationOperationError):
            self._create()
        self.assertEqual(ActivityObservationRecord.objects.count(), 0)

    def test_t08_no21_view_denied_but_no22_create_allows_limited_selection(self):
        from core.services.activity_observations import create_observation, issue_create_token
        FunctionPermission.objects.filter(pk=self.activity_permission.pk).update(view_permission="DENY")
        token = issue_create_token(actor_id=self.staff.pk, activity_record_id=self.planned_parent.pk,
            record_category="様子・反応", content="確認した反応", limited_selection=(self.user.pk, self.today))
        row = create_observation(self.request, token=token)
        self.assertEqual(row.activity_record_id, self.planned_parent.pk)

    def test_t09_limited_candidate_response_contains_only_six_approved_fields(self):
        from core.services.activity_observations import limited_parent_candidates
        FunctionPermission.objects.filter(pk=self.activity_permission.pk).update(view_permission="DENY")
        response = self.client.get("/staff/activity-observations/", {
            "facility_user": self.user.pk, "target_date": self.today.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        candidate = limited_parent_candidates(facility_user_id=self.user.pk, target_date=self.today)[0]
        self.assertEqual(set(candidate), {"id", "facility_user_name", "target_date", "activity_name", "activity_type", "registered_at"})
        for forbidden in ("attendance", "supplement", "recorder", "updated_at", "activity_plan_id"):
            self.assertNotIn(forbidden, candidate)
        self.assertNotContains(response, "観察職員A")

    def test_t10_create_permission_does_not_reveal_existing_observation_content(self):
        self._create(content="極秘の既存観察内容")
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(view_permission="DENY")
        response = self.client.get("/staff/activity-observations/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "極秘の既存観察内容")

    def test_t11_without_create_permission_limited_selection_and_create_are_denied(self):
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(
            view_permission="DENY", create_permission="DENY", edit_permission="DENY",
            delete_permission="DENY", publish_permission="DENY",
        )
        self.assertEqual(self.client.get("/staff/activity-observations/").status_code, 403)

    def test_t12_tampered_parent_selection_is_rejected(self):
        from core.services.activity_observations import ActivityObservationOperationError
        foreign_user = FacilityUser.objects.create(full_name="別利用者", name_kana="べつ", care_level="要介護1")
        FunctionPermission.objects.filter(pk=self.activity_permission.pk).update(view_permission="DENY")
        with self.assertRaises(ActivityObservationOperationError):
            self._create(self.planned_parent, limited_selection=(foreign_user.pk, self.today))
        response = self.client.post("/staff/activity-observations/", {
            "action": "prepare_create", "activity_record_id": "99999999",
            "limited_facility_user_id": self.user.pk, "limited_target_date": self.today.isoformat(),
            "record_category": "様子・反応", "content": "不正な対象",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ActivityObservationRecord.objects.count(), 0)

    def test_t13_publish_without_no21_view_and_without_exposing_parent_details(self):
        from core.services.activity_observations import change_observation_publication
        row = self._create(content="公開操作対象")
        FunctionPermission.objects.filter(pk=self.activity_permission.pk).update(view_permission="DENY")
        response = self.client.get("/staff/activity-observations/", {"record_id": row.pk, "operation": "publish"})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "観察対象利用者")
        changed = change_observation_publication(self.request, record_id=row.pk,
            token=self._record_token(row, "publish"), publish_status="公開")
        self.assertEqual(changed.publish_status, "公開")

    def test_t14_reasoned_correction_changes_only_allowed_fields_and_logs_history(self):
        from core.services.activity_observations import update_observation
        row = self._create()
        before = row.created_at
        updated = update_observation(self.request, record_id=row.pk, token=self._record_token(row, "edit"),
            record_category="特記事項", content="訂正済み内容", reason="入力誤り")
        self.assertEqual((updated.record_category, updated.content), ("特記事項", "訂正済み内容"))
        self.assertEqual((updated.activity_record_id, updated.recorder_id, updated.created_at),
                         (self.planned_parent.pk, self.staff.pk, before))
        history = OperationHistory.objects.get(target_entity="No.22", target_record_id=str(row.pk), operation_type="変更")
        self.assertEqual(history.change_details["reason"], "入力誤り")

    def test_t15_posted_parent_recorder_and_timestamp_changes_are_rejected(self):
        row = self._create()
        initial = (row.record_category, row.content, row.activity_record_id, row.recorder_id, row.created_at)
        history_count = OperationHistory.objects.filter(target_entity="No.22", target_record_id=str(row.pk)).count()
        forbidden_payloads = [
            {"activity_record_id": str(self.planned_parent.pk)},
            {"recorder_id": str(self.staff.pk)},
            {"created_at": row.created_at.isoformat()},
            {"activity_record_id": str(self.planned_parent.pk), "recorder_id": str(self.staff.pk),
             "created_at": row.created_at.isoformat()},
        ]
        for forbidden in forbidden_payloads:
            with self.subTest(forbidden=tuple(forbidden)):
                response = self.client.post("/staff/activity-observations/", {
                    "action": "edit", "record_id": row.pk, "operation_token": self._record_token(row, "edit"),
                    "record_category": "特記事項", "content": "拒否される訂正", "reason": "変更禁止値を含む",
                    **forbidden,
                })
                self.assertEqual(response.status_code, 403)
                row.refresh_from_db()
                self.assertEqual((row.record_category, row.content, row.activity_record_id,
                                  row.recorder_id, row.created_at), initial)
                self.assertEqual(OperationHistory.objects.filter(
                    target_entity="No.22", target_record_id=str(row.pk)).count(), history_count)

        response = self.client.post("/staff/activity-observations/", {
            "action": "edit", "record_id": row.pk, "operation_token": self._record_token(row, "edit"),
            "record_category": "特記事項", "content": "正規訂正", "reason": "入力誤り",
        })
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual((row.record_category, row.content, row.activity_record_id, row.recorder_id, row.created_at),
                         ("特記事項", "正規訂正", self.planned_parent.pk, self.staff.pk, initial[4]))
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.22", target_record_id=str(row.pk)).count(), history_count + 1)

    def test_t16_delete_requires_reason_and_bulk_operations_are_rejected(self):
        from core.services.activity_observations import ActivityObservationOperationError, delete_observation
        row = self._create()
        with self.assertRaises(ActivityObservationOperationError):
            delete_observation(self.request, record_id=row.pk, token=self._record_token(row, "delete"), reason=" ")
        response = self.client.post("/staff/activity-observations/", {"record_ids": [str(row.pk)], "action": "publish"})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(ActivityObservationRecord.objects.filter(pk=row.pk).exists())

    def test_t17_publication_requires_view_and_publish_permissions_and_one_record(self):
        from core.services.activity_observations import ActivityObservationOperationError, change_observation_publication
        row = self._create()
        token = self._record_token(row, "publish")
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(view_permission="DENY")
        with self.assertRaises(ActivityObservationOperationError):
            change_observation_publication(self.request, record_id=row.pk, token=token, publish_status="公開")
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(view_permission="ALLOW", publish_permission="DENY")
        with self.assertRaises(ActivityObservationOperationError):
            change_observation_publication(self.request, record_id=row.pk, token=token, publish_status="公開")

    def test_t18_no21_delete_is_blocked_by_service_and_database_foreign_key(self):
        from core.services.activity_records import ActivityRecordOperationError, delete_activity_record, issue_record_token
        row = self._create()
        with self.assertRaises(ActivityRecordOperationError):
            delete_activity_record(self.request, record_id=self.planned_parent.pk,
                token=issue_record_token(actor_id=self.staff.pk, record=self.planned_parent, operation="delete"),
                reason="誤登録")
        with self.assertRaises(ProtectedError):
            self.planned_parent.delete()
        self.assertTrue(ActivityObservationRecord.objects.filter(pk=row.pk).exists())

    def test_t19_same_nonce_replay_and_stale_operation_are_rejected(self):
        from core.services.activity_observations import (
            ActivityObservationOperationError, create_observation, update_observation, issue_create_token,
        )
        token = self._token()
        create_observation(self.request, token=token)
        with self.assertRaises(ActivityObservationOperationError):
            create_observation(self.request, token=token)
        row = ActivityObservationRecord.objects.get()
        stale = self._record_token(row, "edit")
        update_observation(self.request, record_id=row.pk, token=stale,
            record_category="特記事項", content="先行訂正", reason="競合試験")
        with self.assertRaises(ActivityObservationOperationError):
            update_observation(self.request, record_id=row.pk, token=stale,
                record_category="様子・反応", content="古い画面", reason="古い操作")
        self.assertEqual(ActivityObservationRecord.objects.count(), 1)

    def test_t20_no29_history_failure_rolls_back_observation_mutation(self):
        with patch("core.services.activity_observations.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                self._create()
        self.assertEqual(ActivityObservationRecord.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.22").count(), 0)

    def test_t21_no26_is_not_created_as_a_side_effect(self):
        row = self._create()
        self.assertTrue(ActivityObservationRecord.objects.filter(pk=row.pk).exists())
        self.assertTrue(any(model._meta.verbose_name == "連絡帳" for model in ActivityObservationRecord._meta.apps.get_models()))
        self.assertFalse(Notebook.objects.exists())

    def test_model_has_exactly_seven_attributes_and_foreign_key_protection(self):
        self.assertEqual({field.name for field in ActivityObservationRecord._meta.fields}, {
            "id", "activity_record", "recorder", "record_category", "content", "publish_status", "created_at",
        })
        self.assertEqual(ActivityObservationRecord._meta.verbose_name, "活動観察記録")
        self.assertEqual(ActivityObservationRecord._meta.get_field("activity_record").remote_field.on_delete, models.PROTECT)
        self.assertEqual(ActivityObservationRecord._meta.get_field("recorder").remote_field.on_delete, models.PROTECT)

    def test_a22_create_entry_is_separate_from_four_existing_shortcuts(self):
        response = self.client.get("/staff/today/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "観察記録")
        self.assertEqual(response.content.count(b"href=\"/staff/activity-observations/\""), 1)


    def test_activity_record_row_has_one_observation_link_only_with_create_permission(self):
        self._create()
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(create_permission="ALLOW")
        response = self.client.get("/staff/activity-records/", {"date": self.today.isoformat()})
        href = f"/staff/activity-observations/?activity_record_id=".encode()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.count(href), 1)
        FunctionPermission.objects.filter(pk=self.observation_permission.pk).update(create_permission="DENY")
        hidden = self.client.get("/staff/activity-records/", {"date": self.today.isoformat()})
        self.assertEqual(hidden.status_code, 200)
        self.assertNotIn(href, hidden.content)

class ActivityObservationConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="活動観察並行テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-ACTCONCUR001", password="Activity-Observation-Concurrency-Password-1",
            permission_role=self.role, full_name="並行観察職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED, credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="ACTIVITY_OBSERVATION", view_permission="ALLOW",
            create_permission="ALLOW", edit_permission="ALLOW", delete_permission="ALLOW",
            confirm_permission="NOT_APPLICABLE", publish_permission="ALLOW", manage_permission="NOT_APPLICABLE",
        )
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="ACTIVITY_RECORD", view_permission="ALLOW",
            create_permission="ALLOW", edit_permission="ALLOW", delete_permission="ALLOW",
            confirm_permission="NOT_APPLICABLE", publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        self.today = django_timezone.localdate()
        self.user = FacilityUser.objects.create(full_name="並行対象", name_kana="へいこう", care_level="要介護1")
        master = ActivityMaster.objects.create(activity_name="並行対象活動", activity_category="体操")
        plan = ActivityPlan.objects.create(activity_master=master, target_date=self.today, place="施設内")
        self.planned_parent = ActivityRecord.objects.create(
            facility_user=self.user, activity_plan=plan, recorder=self.staff, attendance="参加",
        )
        SystemSetting.objects.create(
            setting_code="ACTIVITY_OBSERVATION_PUBLISH_STATUS", setting_name="活動観察記録公開初期値",
            setting_category="公開初期値", setting_value="非公開", value_type="区分", is_active=True,
        )

    def test_t19_concurrent_replay_commits_only_one_observation(self):
        from core.services.activity_observations import create_observation, issue_create_token
        token = issue_create_token(actor_id=self.staff.pk, activity_record_id=self.planned_parent.pk,
            record_category="様子・反応", content="並行再送")
        barrier = threading.Barrier(2)
        outcomes = []
        outcomes_lock = threading.Lock()

        def submit():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                create_observation(SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk)), token=token)
                result = "saved"
            except Exception as exc:
                result = type(exc).__name__
            finally:
                close_old_connections()
            with outcomes_lock:
                outcomes.append(result)

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(outcomes.count("saved"), 1)
        self.assertEqual(ActivityObservationRecord.objects.count(), 1)

    def test_t19_concurrent_edit_and_publication_allow_one_current_operation(self):
        from django.core import signing
        from core.services.activity_observations import (
            ActivityObservationOperationError, change_observation_publication, create_observation,
            issue_create_token, issue_record_token, TOKEN_SALT, update_observation,
        )
        row = create_observation(SimpleNamespace(user=self.staff), token=issue_create_token(
            actor_id=self.staff.pk, activity_record_id=self.planned_parent.pk,
            record_category="様子・反応", content="競合前の内容",
        ))
        edit_token = issue_record_token(actor_id=self.staff.pk, record=row, operation="edit")
        publish_token = issue_record_token(actor_id=self.staff.pk, record=row, operation="publish")
        self.assertNotEqual(
            signing.loads(edit_token, salt=TOKEN_SALT)["nonce"],
            signing.loads(publish_token, salt=TOKEN_SALT)["nonce"],
        )
        barrier = threading.Barrier(2)
        outcomes = []
        outcome_lock = threading.Lock()

        def submit(label):
            close_old_connections()
            try:
                actor = SystemUser.objects.get(pk=self.staff.pk)
                request = SimpleNamespace(user=actor)
                barrier.wait(timeout=10)
                if label == "edit":
                    update_observation(request, record_id=row.pk, token=edit_token,
                        record_category="特記事項", content="訂正結果", reason="並行訂正")
                else:
                    change_observation_publication(request, record_id=row.pk, token=publish_token,
                        publish_status="公開")
                result = "success"
            except ActivityObservationOperationError:
                result = "stale"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with outcome_lock:
                outcomes.append((label, result))

        threads = [threading.Thread(target=submit, args=(label,)) for label in ("edit", "publish")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(sorted(result for _, result in outcomes), ["stale", "success"])
        winner = next(label for label, result in outcomes if result == "success")
        row.refresh_from_db()
        if winner == "edit":
            self.assertEqual((row.record_category, row.content, row.publish_status), ("特記事項", "訂正結果", "非公開"))
        else:
            self.assertEqual((row.record_category, row.content, row.publish_status), ("様子・反応", "競合前の内容", "公開"))
        histories = list(OperationHistory.objects.filter(
            target_entity="No.22", target_record_id=str(row.pk),
            operation_type=OperationHistory.OperationType.UPDATE,
        ))
        self.assertEqual(len(histories), 1)
        self.assertEqual(histories[0].actor_id, self.staff.pk)
        self.assertIsNotNone(histories[0].change_details.get("before"))
        self.assertIsNotNone(histories[0].change_details.get("after"))
        self.assertEqual(len({history.change_details["request_nonce"] for history in histories}), 1)


class ActivityPlanRegressionAdditionalTests(ActivityPlanRegressionTests):
    def test_independent_permissions_are_enforced_server_side(self):
        FunctionPermission.objects.filter(pk=self.permission.pk).update(
            view_permission="DENY", create_permission="ALLOW", edit_permission="DENY", delete_permission="DENY"
        )
        response = self.client.get("/staff/activity-plans/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "活動予定を登録")
        self.assertNotContains(response, "体操A")
        FunctionPermission.objects.filter(pk=self.permission.pk).update(
            view_permission="DENY", create_permission="DENY", edit_permission="DENY", delete_permission="DENY"
        )
        self.assertEqual(self.client.get("/staff/activity-plans/").status_code, 403)

    def test_calendar_modes_activity_choice_order_and_staff_only_birthdays(self):
        FacilityUser.objects.create(full_name="誕生日利用者", name_kana="たんじょうび", care_level="要介護1",
                                    date_of_birth=date(1950, 11, 9), start_date=date(2020, 1, 1))
        FacilityUser.objects.create(full_name="利用終了者", name_kana="りようしゅうりょう", care_level="要介護1",
                                    date_of_birth=date(1950, 11, 9), start_date=date(2020, 1, 1),
                                    end_date=date(2026, 11, 8))
        self._create(start_time="09:00", end_time="10:00", target_date=date(2026, 11, 9))
        for mode in ("day", "week", "month"):
            response = self.client.get("/staff/activity-plans/", {"mode": mode, "date": "2026-11-09"})
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "誕生日利用者")
            self.assertNotContains(response, "利用終了者")
        options = self.client.get("/staff/activity-plans/activity-options/", {"category": "体操"})
        self.assertEqual(options.status_code, 200)
        self.assertEqual([row["id"] for row in options.json()["activities"]], [self.master_b.pk, self.master_a.pk])

    def test_day_calendar_renders_collapsible_hours_untimed_area_and_boundary_sources(self):
        early = ActivityMaster.objects.create(activity_name="朝の活動", activity_category="体操")
        morning = ActivityMaster.objects.create(activity_name="午前境界活動", activity_category="体操")
        evening = ActivityMaster.objects.create(activity_name="夕方境界活動", activity_category="体操")
        late = ActivityMaster.objects.create(activity_name="夜の活動", activity_category="体操")
        self._create(activity_master_id=early.pk, target_date=date(2026, 11, 9),
                     start_time="08:00", end_time="08:45")
        self._create(activity_master_id=morning.pk, target_date=date(2026, 11, 9),
                     start_time="08:30", end_time="09:30")
        self._create(activity_master_id=evening.pk, target_date=date(2026, 11, 9),
                     start_time="16:30", end_time="17:30")
        self._create(activity_master_id=late.pk, target_date=date(2026, 11, 9),
                     start_time="17:00", end_time="18:00")
        self._create(activity_master_id=self.master_a.pk, target_date=date(2026, 11, 9))

        response = self.client.get("/staff/activity-plans/", {"mode": "day", "date": "2026-11-09"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-window="before"')
        self.assertContains(response, 'data-window="after"')
        self.assertContains(response, 'data-boundary-slot="morning"')
        self.assertContains(response, 'data-boundary-slot="evening"')
        self.assertContains(response, "時刻未定")
        self.assertContains(response, "08:00")
        self.assertContains(response, "17:00")
        self.assertContains(response, 'data-title="午前境界活動"')
        self.assertContains(response, 'data-title="夕方境界活動"')
        self.assertContains(response, 'data-title="夜の活動"')
        self.assertNotContains(response, 'data-title="体操A"')

    def test_week_calendar_uses_shared_seven_day_time_grid_and_window_registration_links(self):
        early = ActivityMaster.objects.create(activity_name="週朝の活動", activity_category="体操")
        daytime = ActivityMaster.objects.create(activity_name="週昼の活動", activity_category="体操")
        late = ActivityMaster.objects.create(activity_name="週夜の活動", activity_category="体操")
        self._create(activity_master_id=early.pk, target_date=date(2026, 11, 9),
                     start_time="08:00", end_time="09:00")
        self._create(activity_master_id=daytime.pk, target_date=date(2026, 11, 10),
                     start_time="09:00", end_time="10:00")
        self._create(activity_master_id=late.pk, target_date=date(2026, 11, 15),
                     start_time="17:00", end_time="18:00")

        response = self.client.get("/staff/activity-plans/", {"mode": "week", "date": "2026-11-09"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="week-grid week-grid--normal"')
        self.assertContains(response, 'data-range-start="9" data-range-end="17"')
        self.assertContains(response, 'data-hour="9" data-day-column="3"')
        self.assertContains(response, 'data-hour="17" data-day-column="8"')
        self.assertContains(response, 'data-title="週朝の活動"')
        self.assertContains(response, 'data-title="週昼の活動"')
        self.assertContains(response, 'data-title="週夜の活動"')
        self.assertContains(response, "＋予定")

    def test_activity_plan_staff_choice_shows_name_preserves_id_and_saves_selection(self):
        from core.forms import ActivityPlanForm
        from core.services.activity_plans import issue_create_token

        form = ActivityPlanForm(initial={
            "activity_category": "体操", "activity_master": self.master_a.pk,
        })
        choice_html = str(form["assigned_staff"])
        self.assertIn(f'value="{self.staff.pk}"', choice_html)
        self.assertIn(self.staff.full_name, choice_html)
        self.assertNotIn(self.staff.login_identifier, choice_html)

        response = self.client.post("/staff/activity-plans/", {
            "intent": "create", "mode": "day", "anchor": "2026-11-09",
            "operation_token": issue_create_token(actor_id=self.staff.pk),
            "target_date": "2026-11-09", "activity_category": "体操",
            "activity_master": str(self.master_a.pk), "start_time": "09:00", "end_time": "10:00",
            "plan_description": "", "place": "施設内", "assigned_staff": str(self.staff.pk), "notes": "",
        })
        self.assertEqual(response.status_code, 302)
        plan = ActivityPlan.objects.get()
        self.assertEqual(plan.assigned_staff_id, self.staff.pk)

        edit_response = self.client.get("/staff/activity-plans/", {
            "mode": "day", "date": "2026-11-09", "plan_id": plan.pk, "edit": "1",
        })
        self.assertEqual(edit_response.status_code, 200)
        self.assertContains(edit_response, f'<option value="{self.staff.pk}" selected>{self.staff.full_name}</option>')
        self.assertNotContains(edit_response, self.staff.login_identifier)

        card_response = self.client.get("/staff/activity-plans/", {"mode": "day", "date": "2026-11-09"})
        self.assertContains(card_response, f"担当：{self.staff.full_name}")
        detail_response = self.client.get("/staff/activity-plans/", {
            "mode": "day", "date": "2026-11-09", "plan_id": plan.pk,
        })
        self.assertContains(detail_response, self.staff.full_name)
        self.assertNotContains(detail_response, self.staff.login_identifier)

    def test_activity_calendar_window_and_modal_controls_keep_state_and_scroll_behavior(self):
        response = self.client.get("/staff/activity-plans/", {
            "mode": "day", "date": "2026-11-09", "add": "1",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-window-action>展開</span>')
        self.assertContains(response, 'timeWindow.open ? "閉じる" : "展開"')
        self.assertContains(response, '.time-window[open]>summary::before { content:"▼"; }')
        self.assertContains(response, '.dialog-body { flex:1 1 auto; min-height:0; overflow-y:auto; overscroll-behavior:contain;')
        self.assertContains(response, '.modal-actions { position:sticky; bottom:0;')
        self.assertContains(response, 'class="dialog-close cancel-link"')

    def test_http_register_and_delete_require_confirmation_and_preserve_calendar_position(self):
        from core.services.activity_plans import issue_create_token, issue_record_token
        payload = {
            "intent": "create", "mode": "week", "anchor": "2026-11-09",
            "operation_token": issue_create_token(actor_id=self.staff.pk),
            "target_date": "2026-11-10", "activity_category": "体操", "activity_master": str(self.master_a.pk),
            "start_time": "09:00", "end_time": "10:00", "place": "施設内", "plan_description": "", "notes": "",
            "assigned_staff": "",
        }
        response = self.client.post("/staff/activity-plans/", payload)
        self.assertEqual(response.status_code, 302)
        self.assertIn("mode=week&date=2026-11-09", response.url)
        row = ActivityPlan.objects.get()
        token = issue_record_token(actor_id=self.staff.pk, record=row, operation="delete")
        delete_payload = {"intent": "delete", "mode": "week", "anchor": "2026-11-09", "plan_id": row.pk,
                          "operation_token": token}
        response = self.client.post("/staff/activity-plans/", delete_payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(ActivityPlan.objects.filter(pk=row.pk).exists())
        delete_payload["confirm_delete"] = "yes"
        response = self.client.post("/staff/activity-plans/", delete_payload)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ActivityPlan.objects.filter(pk=row.pk).exists())


class PhotoManagementTests(TestCase):
    def setUp(self):
        import tempfile
        from django.test import RequestFactory
        from core.photo_storage import private_photo_storage

        self._temp = tempfile.TemporaryDirectory(prefix="project-a-photo-test-")
        self._old_storage_location = private_photo_storage.location
        private_photo_storage.location = self._temp.name
        self.addCleanup(self._temp.cleanup)
        self.addCleanup(setattr, private_photo_storage, "location", self._old_storage_location)
        self.role = PermissionRole.objects.create(
            role_name="写真機能テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-PHOTO0000001", full_name="架空の写真職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        self.photo_permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="PHOTO_MANAGE",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        self.publish_permission = FunctionPermission.objects.create(
            permission_role=self.role, business_function="PHOTO_PUBLISH",
            view_permission="NOT_APPLICABLE", create_permission="NOT_APPLICABLE",
            edit_permission="NOT_APPLICABLE", delete_permission="NOT_APPLICABLE",
            confirm_permission="NOT_APPLICABLE", publish_permission="ALLOW",
            manage_permission="NOT_APPLICABLE",
        )
        self.user_a = FacilityUser.objects.create(
            full_name="架空の写真対象A", name_kana="カクウノシャシンタイショウエー",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        self.user_b = FacilityUser.objects.create(
            full_name="架空の写真対象B", name_kana="カクウノシャシンタイショウビー",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        from core.models import FacilityOperationVersion, WeeklyPlanVersion
        FacilityOperationVersion.objects.create(
            effective_date=date(2000, 1, 1),
            sunday=FacilityOperationVersion.DayValue.OPEN,
            monday=FacilityOperationVersion.DayValue.OPEN,
            tuesday=FacilityOperationVersion.DayValue.OPEN,
            wednesday=FacilityOperationVersion.DayValue.OPEN,
            thursday=FacilityOperationVersion.DayValue.OPEN,
            friday=FacilityOperationVersion.DayValue.OPEN,
            saturday=FacilityOperationVersion.DayValue.OPEN,
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        for user in (self.user_a, self.user_b):
            WeeklyPlanVersion.objects.create(
                facility_user=user, effective_date=date(2000, 1, 1),
                **{f"attendance_{day}": WeeklyPlanVersion.DayValue.YES
                   for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
                **{f"bathing_{day}": WeeklyPlanVersion.DayValue.NO
                   for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
            )
        self.request = RequestFactory().post("/staff/photos/")
        self.request.user = self.staff

    def _set_user_off_visit(self, user, target_date):
        from core.models import WeeklyPlanVersion
        field = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[target_date.weekday()]
        WeeklyPlanVersion.objects.filter(facility_user=user).update(
            **{f"attendance_{field}": WeeklyPlanVersion.DayValue.NO}
        )

    def _upload(self, *, name="test.png", content=None):
        from io import BytesIO
        from PIL import Image
        if content is None:
            image = Image.new("RGB", (3, 2), "red")
            stream = BytesIO()
            image.save(stream, format="PNG" if name.lower().endswith("png") else "JPEG")
            content = stream.getvalue()
        return SimpleUploadedFile(name, content, content_type="image/png")

    def _create(self, *, users=(), token=None, upload=None, comment="内部のみ"):
        from core.services.photos import create_photo, issue_photo_create_token
        return create_photo(
            self.request, token=token or issue_photo_create_token(actor_id=self.staff.pk),
            uploaded=upload or self._upload(), facility_users=list(users), comment=comment,
        )

    def _operation_token(self, photo, operation, tag_id=None):
        from core.services.photos import issue_photo_token
        return issue_photo_token(actor_id=self.staff.pk, photo=photo, operation=operation, tag_id=tag_id)

    def test_individual_photo_token_enforces_fixed_user_and_mode(self):
        from core.services.photos import PhotoOperationError, create_photo, issue_photo_create_token
        today = django_timezone.localdate()
        def token(mode="individual", user=None, day=None):
            return issue_photo_create_token(actor_id=self.staff.pk, mode=mode,
                facility_user_id=(user or self.user_a).pk, target_date=day or today)
        def create(value, **kwargs):
            return create_photo(self.request, token=value, uploaded=self._upload(), facility_users=kwargs.pop("users", []),
                expected_mode=kwargs.pop("mode", "individual"),
                expected_facility_user_id=kwargs.pop("user_id", self.user_a.pk), **kwargs)
        for value, options in [
            (token("normal"), {}), (token("bath"), {}),
            (token(user=self.user_b), {}), (token(day=today - timedelta(days=1)), {}),
            (token(), {"mode": "normal"}), (token(), {"mode": "bath"}),
            (token(), {"users": [self.user_a]}), ("", {}),
            (issue_photo_create_token(actor_id=self.staff.pk + 999, mode="individual",
                facility_user_id=self.user_a.pk, target_date=today), {}),
        ]:
            with self.subTest(options=options), self.assertRaises(PhotoOperationError):
                create(value, **options)
        value = token()
        photo = create(value, users=[self.user_b])
        self.assertSetEqual(set(photo.facility_user_relations.values_list("facility_user_id", flat=True)),
                            {self.user_a.pk, self.user_b.pk})
        with self.assertRaises(PhotoOperationError):
            create(value)
        self.photo_permission.create_permission = "DENY"
        self.photo_permission.save(update_fields=["create_permission"])
        with self.assertRaises(PhotoOperationError):
            create(token())

    def test_individual_photo_screen_keeps_fixed_target_and_rejects_token_swap(self):
        from core.services.photos import issue_photo_create_token
        self.client.force_login(self.staff)
        url = f"/staff/photos/?facility_user_id={self.user_a.pk}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user_a.full_name)
        self.assertNotContains(response, f'name="facility_users" value="{self.user_a.pk}"')
        token = issue_photo_create_token(actor_id=self.staff.pk, mode="individual",
            facility_user_id=self.user_b.pk, target_date=django_timezone.localdate())
        response = self.client.post(url, {"action": "create", "operation_token": token,
            "photo_category": "一般写真", "photo_file": self._upload()})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(PhotoFacilityUserRelation.objects.exists())
        self.assertEqual(self.client.get("/staff/photos/?facility_user_id=").status_code, 403)

    def test_individual_photo_screen_saves_fixed_and_additional_user(self):
        from core.services.photos import issue_photo_create_token
        self.client.force_login(self.staff)
        self.photo_permission.view_permission = "DENY"
        self.photo_permission.save(update_fields=["view_permission"])
        token = issue_photo_create_token(actor_id=self.staff.pk, mode="individual",
            facility_user_id=self.user_a.pk, target_date=django_timezone.localdate())
        response = self.client.post(f"/staff/photos/?facility_user_id={self.user_a.pk}", {
            "action": "create", "operation_token": token, "photo_category": "一般写真",
            "facility_users": [str(self.user_b.pk)], "photo_file": self._upload(),
        })
        self.assertEqual(response.status_code, 302)
        photo = Photo.objects.get()
        self.assertSetEqual(set(photo.facility_user_relations.values_list("facility_user_id", flat=True)),
                            {self.user_a.pk, self.user_b.pk})

    def test_individual_photo_invalid_tokens_and_additional_ids_do_not_save(self):
        from core.services.photos import issue_photo_create_token
        self.client.force_login(self.staff)
        url = f"/staff/photos/?facility_user_id={self.user_a.pk}"
        token = issue_photo_create_token(actor_id=self.staff.pk, mode="individual",
            facility_user_id=self.user_a.pk, target_date=django_timezone.localdate())
        for supplied, extra in [("", []), (token + "x", []), (token, [str(self.user_a.pk)]),
                                (token, ["999999999"]),
                                (issue_photo_create_token(actor_id=self.staff.pk, mode="normal"), [])]:
            with self.subTest(extra=extra, supplied=bool(supplied)):
                response = self.client.post(url, {"action": "create", "operation_token": supplied,
                    "photo_category": "一般写真", "facility_users": extra, "photo_file": self._upload()})
                self.assertEqual(response.status_code, 200)
                self.assertFalse(Photo.objects.exists())
                self.assertFalse(PhotoFacilityUserRelation.objects.exists())
        self.assertEqual(self.client.get(url + "&bathing_record_id=1").status_code, 403)

    def test_photo_screen_can_select_bath_from_general_form_with_bath_token(self):
        from core.services.photos import issue_photo_create_token
        slot = BathSlot.objects.create(setting_version_id=uuid4(), slot_number=1,
            start_time=datetime.strptime("09:00", "%H:%M").time(),
            end_time=datetime.strptime("09:30", "%H:%M").time(), slot_type="区分なし", is_active=True)
        plan = BathPlan.objects.create(target_date=django_timezone.localdate(), bath_slot=slot,
            facility_user=self.user_a, assigned_staff=self.staff)
        record = BathRecord.objects.create(bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合", special_note_publish_status=BathRecord.PublishStatus.PRIVATE)
        self.client.force_login(self.staff)
        response = self.client.post("/staff/photos/", {
            "action": "create", "operation_token": issue_photo_create_token(actor_id=self.staff.pk, mode="normal"),
            "alternate_operation_token": issue_photo_create_token(actor_id=self.staff.pk, mode="bath"),
            "photo_category": Photo.Category.BATHING_SKIN, "bathing_record": str(record.pk),
            "photo_file": self._upload(),
        })
        self.assertEqual(response.status_code, 302)
        photo = Photo.objects.get()
        self.assertEqual(photo.bathing_record_id, record.pk)
        self.assertTrue(photo.facility_user_relations.filter(facility_user=self.user_a).exists())

    def test_photo_create_and_tag_forms_render_full_names_with_facility_user_ids(self):
        photo = self._create()
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        for user in (self.user_a, self.user_b):
            self.assertIn(user.full_name, body)
            self.assertIn(f'value="{user.pk}"', body)
        self.assertNotIn("FacilityUser object (", body)
        self.assertContains(response, f'id="photo-{photo.pk}"')

    def test_photo_tag_form_preserves_selected_facility_user_id(self):
        from core.models import PhotoFacilityUserRelation

        photo = self._create()
        self.client.force_login(self.staff)
        response = self.client.post("/staff/photos/", {
            "action": "tag_add",
            "photo_id": str(photo.pk),
            "operation_token": self._operation_token(photo, "tag_add"),
            "facility_user": str(self.user_b.pk),
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(PhotoFacilityUserRelation.objects.filter(photo=photo).values_list("facility_user_id", flat=True)),
            [self.user_b.pk],
        )

    def test_photo_tag_candidates_are_derived_for_the_photo_target_day(self):
        from core.services.photos import photo_tag_candidates

        today = django_timezone.localdate()
        self._set_user_off_visit(self.user_b, today)
        self.assertEqual(
            [row.pk for row in photo_tag_candidates(today)],
            [self.user_a.pk],
        )
        self.assertEqual(
            [row.pk for row in photo_tag_candidates(today - timedelta(days=1))],
            sorted([self.user_a.pk, self.user_b.pk], key=lambda pk: (
                FacilityUser.objects.get(pk=pk).name_kana,
                FacilityUser.objects.get(pk=pk).full_name,
                pk,
            )),
        )

    def test_photo_creation_rejects_off_visit_user_without_partial_photo(self):
        from core.services.photos import PhotoOperationError, create_photo, issue_photo_create_token

        self._set_user_off_visit(self.user_b, django_timezone.localdate())
        with self.assertRaises(PhotoOperationError):
            create_photo(
                self.request, token=issue_photo_create_token(actor_id=self.staff.pk),
                uploaded=self._upload(), facility_users=[self.user_b],
            )
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(PhotoFacilityUserRelation.objects.exists())

    def test_adding_tag_rejects_user_without_visit_on_photo_target_day(self):
        from core.services.photos import PhotoOperationError, add_photo_tag

        photo = self._create()
        self._set_user_off_visit(self.user_b, django_timezone.localdate())
        with self.assertRaises(PhotoOperationError):
            add_photo_tag(
                self.request, photo_id=photo.pk,
                token=self._operation_token(photo, "tag_add"),
                facility_user_id=self.user_b.pk,
            )
        self.assertFalse(PhotoFacilityUserRelation.objects.filter(
            photo=photo, facility_user=self.user_b
        ).exists())

    def test_photo_list_filters_by_target_day_search_and_tag_state(self):
        first = self._create(users=[self.user_a], comment="朝の様子")
        second = self._create(users=[], comment="昼の風景")
        self.client.force_login(self.staff)
        today = django_timezone.localdate().isoformat()
        response = self.client.get("/staff/photos/", {"date": today, "q": "朝", "tag": "tagged"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'id="photo-{first.pk}"')
        self.assertNotContains(response, f'id="photo-{second.pk}"')
        self.assertContains(response, "1</strong> 枚")

    def test_photo_ui_uses_private_image_route_and_no_photo_publication_action(self):
        photo = self._create(users=[self.user_a])
        self.client.force_login(self.staff)
        response = self.client.get("/staff/photos/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"/staff/photos/{photo.pk}/image/")
        self.assertContains(response, 'data-open-dialog="photo-create-dialog"')
        self.assertContains(response, 'data-open-dialog="photo-detail-')
        self.assertNotContains(response, 'name="action" value="publish"')

    def test_photo_v11_list_shows_up_to_two_sorted_name_pills_and_remainder(self):
        from core.models import PhotoFacilityUserRelation

        user_c = FacilityUser.objects.create(
            full_name="架空の写真対象C", name_kana="アオキ カナ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )
        empty = self._create()
        one = self._create(users=[self.user_a])
        two = self._create(users=[self.user_a, self.user_b])
        three = self._create(users=[self.user_a, self.user_b])
        PhotoFacilityUserRelation.objects.create(photo=three, facility_user=user_c)
        user_d = FacilityUser.objects.create(
            full_name="架空の写真対象D", name_kana="ヤマダ デモ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )
        PhotoFacilityUserRelation.objects.create(photo=three, facility_user=user_d)
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        by_id = {row["record"].pk: row for row in response.context["photos"]}
        self.assertEqual(by_id[empty.pk]["related_count"], 0)
        self.assertEqual(by_id[empty.pk]["preview_tags"], [])
        self.assertEqual(by_id[one.pk]["related_count"], 1)
        self.assertEqual(len(by_id[one.pk]["preview_tags"]), 1)
        self.assertEqual(by_id[two.pk]["related_count"], 2)
        self.assertEqual(len(by_id[two.pk]["preview_tags"]), 2)
        self.assertEqual(by_id[three.pk]["related_count"], 4)
        self.assertEqual(len(by_id[three.pk]["preview_tags"]), 2)
        self.assertEqual(by_id[three.pk]["tag_remainder_count"], 2)
        ordered = sorted(
            [self.user_a, self.user_b, user_c, user_d],
            key=lambda user: (user.name_kana, user.full_name, user.pk),
        )
        self.assertEqual([tag["user"] for tag in by_id[three.pk]["preview_tags"]], ordered[:2])

    def test_photo_v11_detail_shows_all_sorted_names_and_distinct_relation_ids(self):
        from core.models import PhotoFacilityUserRelation

        same_name_user = FacilityUser.objects.create(
            full_name=self.user_a.full_name, name_kana=self.user_a.name_kana,
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        photo = self._create(users=[self.user_a, self.user_b])
        duplicate_name_tag = PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=same_name_user)
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        detail = response.content.decode().split(f'id="photo-detail-{photo.pk}"', 1)[1].split("</dialog>", 1)[0]
        self.assertGreaterEqual(detail.count(self.user_a.full_name), 2)
        tag_ids = re.findall(r'data-tag-id="(\d+)"', detail)
        self.assertIn(str(duplicate_name_tag.pk), tag_ids)
        self.assertEqual(len(tag_ids), 3)

    def test_photo_v11_removal_requires_selection_then_confirmation_and_cancel_does_not_write(self):
        photo = self._create(users=[self.user_a, self.user_b])
        count_before = photo.facility_user_relations.count()
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-start-tag-removal')
        self.assertContains(response, 'data-tag-select')
        self.assertContains(response, 'id="tag-removal-dialog"')
        self.assertContains(response, 'data-unsaved-comment-warning hidden')
        self.assertContains(response, 'data-comment-form')
        self.assertContains(response, "タグ解除の確認")
        self.assertContains(response, "写真本体や他の利用者のタグは削除されません")
        self.assertEqual(photo.facility_user_relations.count(), count_before)

    def test_photo_v11_successful_tag_removal_returns_to_same_detail_and_filters(self):
        from core.models import PhotoFacilityUserRelation

        photo = self._create(users=[self.user_a, self.user_b])
        selected_tag = photo.facility_user_relations.get(facility_user=self.user_a)
        self.client.force_login(self.staff)
        query = "date=all&q=%E5%86%99%E7%9C%9F&tag=tagged"

        response = self.client.post(f"/staff/photos/?{query}", {
            "action": "tag_remove", "photo_id": str(photo.pk), "tag_id": str(selected_tag.pk),
            "operation_token": self._operation_token(photo, "tag_remove", selected_tag.pk),
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn(f"date=all&q=%E5%86%99%E7%9C%9F&tag=tagged", response["Location"])
        self.assertIn(f"photo={photo.pk}", response["Location"])
        self.assertFalse(PhotoFacilityUserRelation.objects.filter(pk=selected_tag.pk).exists())
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(photo=photo, facility_user=self.user_b).exists())
        detail = self.client.get(response["Location"])
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(str(detail.context["selected_photo_id"]), str(photo.pk))
        self.assertEqual(detail.context["photos"][0]["related_count"], 1)

    def test_photo_v11_failed_tag_removal_keeps_latest_detail_and_error(self):
        photo = self._create(users=[self.user_a])
        tag = photo.facility_user_relations.get(facility_user=self.user_a)
        self.client.force_login(self.staff)

        response = self.client.post(f"/staff/photos/?date=all", {
            "action": "tag_remove", "photo_id": str(photo.pk), "tag_id": str(tag.pk),
            "operation_token": "invalid-token",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(str(response.context["selected_photo_id"]), str(photo.pk))
        self.assertEqual(response.context["photos"][0]["related_count"], 1)
        self.assertContains(response, "対象")
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(pk=tag.pk).exists())

    def test_photo_v11_view_only_staff_sees_names_without_tag_controls(self):
        photo = self._create(users=[self.user_a])
        self.photo_permission.edit_permission = "DENY"
        self.photo_permission.save(update_fields=["edit_permission"])
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user_a.full_name)
        self.assertNotContains(response, 'data-start-tag-removal')
        self.assertNotContains(response, 'data-tag-select')
        self.assertNotContains(response, 'name="action" value="tag_remove"')

    def test_photo_v11_registration_modal_has_empty_preview_and_collapsed_optional_fields(self):
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-preview-empty')
        self.assertContains(response, "写真を撮影・選択してください")
        self.assertContains(response, 'data-clear-preview hidden')
        self.assertContains(response, '<details class="ph-optional" data-photo-optional>')
        self.assertContains(response, 'data-bath-select hidden')
        self.assertNotContains(response, "登録後も職員向けの非公開状態です")
        self.assertNotContains(response, '<img data-preview-image src=""')

    def test_photo_v11_card_and_detail_tag_chips_have_olive_pill_styles(self):
        photo = self._create(users=[self.user_a])
        self.client.force_login(self.staff)

        response = self.client.get("/staff/photos/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="ph-user-tag"')
        self.assertContains(response, "ph-user-tag--selectable")
        self.assertContains(response, 'data-tag-name="%s"' % self.user_a.full_name)
        self.assertContains(response, 'href="/static/core/staff-photo/staff-photo-theme.css?v=1.1"')

    def test_t19_3_16_bathing_photo_is_linked_to_no18_and_auto_tagged_to_its_user(self):
        from core.models import BathRecord
        from core.services.photos import create_photo, issue_photo_create_token
        today = django_timezone.localdate()
        slot = BathSlot.objects.create(
            setting_version_id=uuid4(), slot_number=1,
            start_time=datetime.strptime("09:00", "%H:%M").time(),
            end_time=datetime.strptime("09:30", "%H:%M").time(), slot_type="区分なし", is_active=True,
        )
        plan = BathPlan.objects.create(target_date=today, bath_slot=slot,
                                       facility_user=self.user_a, assigned_staff=self.staff)
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        photo = create_photo(
            self.request, token=issue_photo_create_token(actor_id=self.staff.pk),
            uploaded=self._upload(), facility_users=(),
            photo_category=Photo.Category.BATHING_SKIN, bathing_record_id=record.pk,
        )
        self.assertEqual(photo.bathing_record_id, record.pk)
        self.assertEqual(list(photo.facility_user_relations.values_list("facility_user_id", flat=True)),
                         [self.user_a.pk])

    def test_t01_t02_t03_register_private_photo_with_zero_one_or_multiple_tags(self):
        photo = self._create()
        self.assertEqual(photo.recorder_id, self.staff.pk)
        self.assertEqual(photo.photo_category, "一般写真")
        self.assertEqual(photo.facility_user_relations.count(), 0)
        with photo.file_reference.open("rb") as stored:
            self.assertTrue(stored.read().startswith(b"\x89PNG"))
        tagged = self._create(users=(self.user_a, self.user_b), comment="利用者2名")
        self.assertEqual(set(tagged.facility_user_relations.values_list("facility_user_id", flat=True)),
                         {self.user_a.pk, self.user_b.pk})
        self.assertEqual(tagged.recorder_id, self.staff.pk)
        self.assertIsNotNone(tagged.created_at)

    def test_model_has_approved_attributes_and_database_prevents_duplicate_tag(self):
        self.assertEqual({field.name for field in Photo._meta.local_fields}, {
            "id", "recorder", "bathing_record", "photo_category", "file_reference", "comment", "captured_at", "created_at",
        })
        self.assertEqual({field.name for field in PhotoFacilityUserRelation._meta.local_fields},
                         {"id", "photo", "facility_user"})
        photo = self._create(users=(self.user_a,))
        with self.assertRaises(IntegrityError), transaction.atomic():
            PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=self.user_a)

    def test_t04_duplicate_tag_is_rejected_by_service(self):
        from core.services.photos import PhotoOperationError, add_photo_tag
        photo = self._create(users=(self.user_a,))
        with self.assertRaises(PhotoOperationError):
            add_photo_tag(self.request, photo_id=photo.pk,
                          token=self._operation_token(photo, "tag_add"), facility_user_id=self.user_a.pk)
        self.assertEqual(photo.facility_user_relations.count(), 1)

    def test_no24_tagged_creation_and_later_no25_tagging_are_blocked_on_same_day_closure(self):
        from core.services.photos import PhotoOperationError, add_photo_tag
        FacilityCalendar.objects.create(target_date=django_timezone.localdate(), day_type=FacilityCalendar.DayType.CLOSED)
        with self.assertRaises(PhotoOperationError):
            self._create(users=(self.user_a,))
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.24", "No.25")).exists())

        untagged = self._create()
        self.assertEqual(untagged.facility_user_relations.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.24").count(), 1)
        with self.assertRaises(PhotoOperationError):
            add_photo_tag(self.request, photo_id=untagged.pk,
                          token=self._operation_token(untagged, "tag_add"), facility_user_id=self.user_a.pk)
        self.assertEqual(untagged.facility_user_relations.count(), 0)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.25").exists())

    def test_t05_tag_removal_only_removes_selected_relation(self):
        from core.services.photos import remove_photo_tag
        photo = self._create(users=(self.user_a, self.user_b))
        first = photo.facility_user_relations.get(facility_user=self.user_a)
        remove_photo_tag(self.request, photo_id=photo.pk, tag_id=first.pk,
                         token=self._operation_token(photo, "tag_remove", first.pk))
        photo.refresh_from_db()
        self.assertTrue(Photo.objects.filter(pk=photo.pk).exists())
        self.assertEqual(list(photo.facility_user_relations.values_list("facility_user_id", flat=True)),
                         [self.user_b.pk])

    def test_t06_only_comment_is_editable_and_forbidden_attributes_reject_whole_request(self):
        from core.services.photos import PhotoOperationError, edit_photo_comment
        photo = self._create()
        original_file = photo.file_reference.name
        self.request.POST = {"photo_id": str(photo.pk), "comment": "改訂",
                             "created_at": photo.created_at.isoformat()}
        with self.assertRaises(PhotoOperationError):
            edit_photo_comment(self.request, photo_id=photo.pk,
                               token=self._operation_token(photo, "comment"), comment="改訂")
        photo.refresh_from_db()
        self.assertEqual(photo.comment, "内部のみ")
        self.assertEqual(photo.file_reference.name, original_file)
        self.request.POST = {"photo_id": str(photo.pk), "comment": "変更後"}
        edit_photo_comment(self.request, photo_id=photo.pk,
                           token=self._operation_token(photo, "comment"), comment="変更後")
        photo.refresh_from_db()
        self.assertEqual(photo.comment, "変更後")

    def test_t07_each_operation_permission_is_checked_independently(self):
        from core.services.photos import (
            PhotoOperationError, create_photo, delete_photo, edit_photo_comment,
            get_photo_for_image, issue_photo_create_token,
        )
        FunctionPermission.objects.filter(pk=self.photo_permission.pk).update(
            view_permission="DENY", create_permission="ALLOW", edit_permission="DENY", delete_permission="DENY",
        )
        photo = self._create()
        self.assertTrue(Photo.objects.filter(pk=photo.pk).exists())
        with self.assertRaises(PhotoOperationError):
            get_photo_for_image(self.request, photo_id=photo.pk)
        FunctionPermission.objects.filter(pk=self.photo_permission.pk).update(
            view_permission="ALLOW", create_permission="DENY", edit_permission="DENY", delete_permission="DENY",
        )
        with self.assertRaises(PhotoOperationError):
            create_photo(self.request, token=issue_photo_create_token(actor_id=self.staff.pk),
                         uploaded=self._upload(), facility_users=())
        FunctionPermission.objects.filter(pk=self.photo_permission.pk).update(
            view_permission="DENY", create_permission="DENY", edit_permission="ALLOW", delete_permission="DENY",
        )
        edit_photo_comment(self.request, photo_id=photo.pk,
                           token=self._operation_token(photo, "comment"), comment="編集権限のみ")
        photo.refresh_from_db()
        with self.assertRaises(PhotoOperationError):
            delete_photo(self.request, photo_id=photo.pk,
                         token=self._operation_token(photo, "delete"), reason="削除権限なし")
        FunctionPermission.objects.filter(pk=self.photo_permission.pk).update(
            view_permission="DENY", create_permission="DENY", edit_permission="DENY", delete_permission="ALLOW",
        )
        delete_photo(self.request, photo_id=photo.pk,
                     token=self._operation_token(photo, "delete"), reason="削除権限のみ")

    def test_t08_authenticated_view_permission_controls_direct_image_endpoint_and_family_is_denied(self):
        from django.core.exceptions import PermissionDenied
        from django.test import RequestFactory
        from core.views import photo_image
        photo = self._create()
        anonymous_request = RequestFactory().get(f"/staff/photos/{photo.pk}/image/")
        with self.assertRaises(PermissionDenied):
            photo_image(anonymous_request, photo.pk)
        family_role = PermissionRole.objects.create(
            role_name="家族・本人", target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        family = SystemUser.objects.create_user(
            login_identifier="PA-PHOTO0000002", full_name="架空の家族",
            account_type=SystemUser.AccountType.FAMILY, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=family_role,
            facility_user=self.user_a,
        )
        request = RequestFactory().get(f"/staff/photos/{photo.pk}/image/")
        request.user = family
        with self.assertRaises(PermissionDenied):
            photo_image(request, photo.pk)
        staff_request = RequestFactory().get(f"/staff/photos/{photo.pk}/image/")
        staff_request.user = self.staff
        response = photo_image(staff_request, photo.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store, max-age=0")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        response.file_to_stream.close()

    def test_t09_no_publication_attribute_or_direct_media_route_exists(self):
        from django.urls import resolve, Resolver404
        self.assertNotIn("publish_status", {field.name for field in Photo._meta.local_fields})
        self.assertNotIn("updated_at", {field.name for field in Photo._meta.local_fields})
        with self.assertRaises(Resolver404):
            resolve("/media/photos/test.png")

    def test_t10_non_images_corrupt_images_and_oversize_files_are_rejected(self):
        from core.services.photos import PhotoOperationError
        for filename, body in (("bad.jpg", b"not an image"),
                               ("renamed.png", b"not an image"),
                               ("large.png", b"x" * (10 * 1024 * 1024 + 1))):
            with self.subTest(filename=filename), self.assertRaises(PhotoOperationError):
                self._create(upload=self._upload(name=filename, content=body))
        self.assertEqual(Photo.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.24").count(), 0)

    def test_t11_delete_requires_reason_removes_only_target_and_leaves_unservable_private_orphan(self):
        from core.services.photos import PhotoOperationError, delete_photo
        from django.test import RequestFactory
        from django.http import Http404
        from core.views import photo_image
        photo = self._create(users=(self.user_a, self.user_b))
        file_path = photo.file_reference.path
        with self.assertRaises(PhotoOperationError):
            delete_photo(self.request, photo_id=photo.pk,
                         token=self._operation_token(photo, "delete"), reason="  ")
        delete_photo(self.request, photo_id=photo.pk,
                     token=self._operation_token(photo, "delete"), reason="撮影対象誤り")
        self.assertFalse(Photo.objects.filter(pk=photo.pk).exists())
        self.assertFalse(PhotoFacilityUserRelation.objects.filter(photo_id=photo.pk).exists())
        from pathlib import Path
        self.assertTrue(Path(file_path).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.24", target_record_id=str(photo.pk),
                                                         operation_type="削除").count(), 1)
        request = RequestFactory().get(f"/staff/photos/{photo.pk}/image/")
        request.user = self.staff
        with self.assertRaises(Http404):
            photo_image(request, photo.pk)

    def test_t12_same_create_token_replay_is_rejected_and_storage_failure_is_atomic(self):
        from core.services.photos import PhotoOperationError, create_photo, issue_photo_create_token
        from core.photo_storage import private_photo_storage
        token = issue_photo_create_token(actor_id=self.staff.pk)
        self._create(token=token)
        with self.assertRaises(PhotoOperationError):
            create_photo(self.request, token=token, uploaded=self._upload(), facility_users=())
        self.assertEqual(Photo.objects.count(), 1)
        with patch.object(private_photo_storage, "save", side_effect=OSError("test storage failure")):
            with self.assertRaises(PhotoOperationError):
                self._create()
        self.assertEqual(Photo.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.24", operation_type="登録").count(), 1)

    def test_t13_registration_comment_tag_and_deletion_are_audited(self):
        from core.services.photos import add_photo_tag, edit_photo_comment, remove_photo_tag
        photo = self._create()
        add_photo_tag(self.request, photo_id=photo.pk,
                      token=self._operation_token(photo, "tag_add"), facility_user_id=self.user_a.pk)
        photo.refresh_from_db()
        edit_photo_comment(self.request, photo_id=photo.pk,
                           token=self._operation_token(photo, "comment"), comment="確認済み")
        photo.refresh_from_db()
        relation = PhotoFacilityUserRelation.objects.get(photo=photo)
        remove_photo_tag(self.request, photo_id=photo.pk, tag_id=relation.pk,
                         token=self._operation_token(photo, "tag_remove", relation.pk))
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.24", operation_type="登録",
                                                        actor=self.staff).exists())
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.24", operation_type="変更",
                                                        actor=self.staff).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.25", actor=self.staff).count(), 2)

    def test_a1_photo_shortcut_requires_create_permission(self):
        self.client.force_login(self.staff)
        response = self.client.get("/staff/today/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<a href="/staff/photos/">写真</a>', html=True)
        FunctionPermission.objects.filter(pk=self.photo_permission.pk).update(create_permission="DENY")
        response = self.client.get("/staff/today/")
        self.assertNotContains(response, '<a href="/staff/photos/">写真</a>', html=True)


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL advisory locks are required")
class PhotoConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        import tempfile
        from django.test import RequestFactory
        from core.photo_storage import private_photo_storage

        self._temp = tempfile.TemporaryDirectory(prefix="project-a-photo-concurrency-")
        self._old_storage_location = private_photo_storage.location
        private_photo_storage.location = self._temp.name
        self.addCleanup(self._temp.cleanup)
        self.addCleanup(setattr, private_photo_storage, "location", self._old_storage_location)
        self.role = PermissionRole.objects.create(
            role_name="写真並行テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-PHOTOCONCUR1", full_name="並行写真職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="PHOTO_MANAGE",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        self.request_factory = RequestFactory()

    def test_same_photo_registration_token_racing_on_independent_connections_commits_once(self):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from core.services.photos import PhotoOperationError, create_photo, issue_photo_create_token

        image = Image.new("RGB", (2, 2), "blue")
        stream = BytesIO()
        image.save(stream, format="PNG")
        image_bytes = stream.getvalue()
        token = issue_photo_create_token(actor_id=self.staff.pk)
        barrier = threading.Barrier(2)
        outcomes = []
        lock = threading.Lock()

        def submit():
            close_old_connections()
            request = self.request_factory.post("/staff/photos/")
            request.user = SystemUser.objects.get(pk=self.staff.pk)
            try:
                barrier.wait(timeout=10)
                photo = create_photo(
                    request, token=token,
                    uploaded=SimpleUploadedFile("race.png", image_bytes, content_type="image/png"),
                    facility_users=(),
                )
                result = ("created", photo.pk)
            except PhotoOperationError:
                result = ("rejected", None)
            except Exception as exc:
                result = (f"unexpected:{type(exc).__name__}:{exc}", None)
            finally:
                close_old_connections()
            with lock:
                outcomes.append(result)

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(sorted(result for result, _ in outcomes), ["created", "rejected"])
        self.assertEqual(Photo.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.24", operation_type="登録").count(), 1)


class BathPlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = django_timezone.localdate()
        cls.role = PermissionRole.objects.create(
            role_name="日別入浴予定テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-BATHPLAN0001", password="Bath-Plan-Password-1",
            permission_role=cls.role, full_name="入浴担当職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for code in ("BATH_PLAN", "VISIT_CHANGE", "CALENDAR_EXCEPTION", "BATH_RECORD"):
            FunctionPermission.objects.create(
                permission_role=cls.role, business_function=code,
                view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
                delete_permission="ALLOW", confirm_permission="ALLOW" if code == "BATH_RECORD" else "NOT_APPLICABLE",
                publish_permission="ALLOW" if code == "BATH_RECORD" else "NOT_APPLICABLE", manage_permission="ALLOW",
            )
        cls.facility_user = FacilityUser.objects.create(
            full_name="入浴予定利用者", name_kana="ニュウヨクヨテイ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=cls.today - timedelta(days=30),
        )
        FacilityOperationVersion.objects.create(
            effective_date=cls.today - timedelta(days=30),
            sunday="営業", monday="営業", tuesday="営業", wednesday="営業",
            thursday="営業", friday="営業", saturday="営業", holiday_policy="原則営業",
        )
        weekly = {field: WeeklyPlanVersion.DayValue.YES for field in (
            "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
            "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun",
            "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri",
            "bathing_sat",
        )}
        WeeklyPlanVersion.objects.create(
            facility_user=cls.facility_user, effective_date=cls.today - timedelta(days=30), **weekly,
        )
        cls.version = uuid4()
        cls.slots = [
            BathSlot.objects.create(setting_version_id=cls.version, slot_number=i,
                                    start_time=datetime.strptime(f"{8+i:02}:00", "%H:%M").time(),
                                    end_time=datetime.strptime(f"{9+i:02}:00", "%H:%M").time(),
                                    slot_type="区分なし", is_active=True)
            for i in range(1, 4)
        ]

    def setUp(self):
        from types import SimpleNamespace
        self.request = SimpleNamespace(user=self.staff)
        self.client.force_login(self.staff)

    def payload(self, *, assignments=None, slots=None):
        assignments = assignments or {}
        slots = slots or self.slots
        return json.dumps([
            {"slot_id": slot.pk,
             "facility_user_id": assignments.get(slot.pk, (None, None))[0],
             "assigned_staff_id": assignments.get(slot.pk, (None, None))[1]}
            for slot in slots
        ])

    def token(self):
        from core.services.bath_plans import day_display, issue_day_token
        version, _slots, by_slot, _candidates = day_display(self.today)
        return issue_day_token(self.request, self.today, version, list(by_slot.values()))

    def save(self, assignments, *, confirm_deletions=False, state_token=None):
        from core.services.bath_plans import save_day_plan
        return save_day_plan(
            self.request, target_date=self.today,
            posted_rows=self.payload(assignments=assignments),
            state_token=state_token or self.token(), confirm_deletions=confirm_deletions,
        )

    def _r16_staff(self, identifier):
        return SystemUser.objects.create_user(
            login_identifier=identifier, password="Bath-Plan-Test-Password-1",
            permission_role=self.role, full_name=identifier,
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )

    def _r16_move_scenario(self, initial_staff, final_staff, *, confirm_deletions=False):
        destination_staff = self._r16_staff("PA-R16DEST00001")
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                         facility_user=self.facility_user, assigned_staff=initial_staff)
        destination = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1],
                                              assigned_staff=destination_staff)
        self.save({self.slots[0].pk: (None, final_staff.pk if final_staff else None),
                   self.slots[1].pk: (self.facility_user.pk, destination_staff.pk)},
                  confirm_deletions=confirm_deletions)
        return source, destination, destination_staff

    def test_a34_r16_t01_move_with_new_source_staff(self):
        new_staff = self._r16_staff("PA-R16NEW000001")
        source, destination, destination_staff = self._r16_move_scenario(None, new_staff)
        source.refresh_from_db()
        destination.refresh_from_db()
        self.assertIsNone(source.facility_user_id)
        self.assertEqual(source.assigned_staff_id, new_staff.pk)
        self.assertEqual(destination.facility_user_id, self.facility_user.pk)
        self.assertEqual(destination.assigned_staff_id, destination_staff.pk)

    def test_a34_r16_t02_move_with_changed_source_staff(self):
        old_staff = self._r16_staff("PA-R16OLD000001")
        new_staff = self._r16_staff("PA-R16NEW000001")
        source, destination, destination_staff = self._r16_move_scenario(old_staff, new_staff)
        source.refresh_from_db()
        destination.refresh_from_db()
        self.assertIsNone(source.facility_user_id)
        self.assertEqual(source.assigned_staff_id, new_staff.pk)
        self.assertEqual(destination.facility_user_id, self.facility_user.pk)
        self.assertEqual(destination.assigned_staff_id, destination_staff.pk)

    def test_a34_r16_t03_move_with_removed_source_staff(self):
        old_staff = self._r16_staff("PA-R16OLD000001")
        source, destination, destination_staff = self._r16_move_scenario(old_staff, None, confirm_deletions=True)
        self.assertFalse(BathPlan.objects.filter(pk=source.pk).exists())
        destination.refresh_from_db()
        self.assertEqual(destination.facility_user_id, self.facility_user.pk)
        self.assertEqual(destination.assigned_staff_id, destination_staff.pk)

    def test_a34_r16_t05_move_with_bulk_staff_final_values(self):
        staff = self._r16_staff("PA-R16NEW000001")
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        destination = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], assigned_staff=self.staff)
        self.save({self.slots[0].pk: (None, staff.pk), self.slots[1].pk: (self.facility_user.pk, staff.pk)})
        source.refresh_from_db()
        destination.refresh_from_db()
        self.assertEqual(source.assigned_staff_id, staff.pk)
        self.assertEqual(destination.facility_user_id, self.facility_user.pk)
        self.assertEqual(destination.assigned_staff_id, staff.pk)

    def test_a34_r16_t06_multiple_moves_to_empty_slots(self):
        second_user = FacilityUser.objects.create(full_name="移動利用者2", name_kana="イドウ2",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=1))
        values = {f.name: getattr(WeeklyPlanVersion.objects.get(facility_user=self.facility_user), f.name)
                  for f in WeeklyPlanVersion._meta.fields if f.name.startswith(('attendance_', 'bathing_'))}
        WeeklyPlanVersion.objects.create(facility_user=second_user, effective_date=self.today, **values)
        slot4 = BathSlot.objects.create(setting_version_id=self.version, slot_number=4,
            start_time="13:00", end_time="14:00", slot_type="区分なし", is_active=True)
        first = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        second = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], facility_user=second_user, assigned_staff=self.staff)
        new_staff = self._r16_staff("PA-R16NEW000001")
        from core.services.bath_plans import save_day_plan
        assignments = {self.slots[0].pk: (None, new_staff.pk), self.slots[1].pk: (None, self.staff.pk),
                       self.slots[2].pk: (self.facility_user.pk, None), slot4.pk: (second_user.pk, None)}
        save_day_plan(self.request, target_date=self.today, posted_rows=self.payload(assignments=assignments, slots=[*self.slots, slot4]), state_token=self.token())
        first.refresh_from_db(); second.refresh_from_db()
        self.assertEqual((first.facility_user_id, first.assigned_staff_id), (None, new_staff.pk))
        self.assertEqual((second.facility_user_id, second.assigned_staff_id), (None, self.staff.pk))
        self.assertEqual(BathPlan.objects.get(bath_slot=self.slots[2]).facility_user_id, self.facility_user.pk)
        self.assertEqual(BathPlan.objects.get(bath_slot=slot4).facility_user_id, second_user.pk)

    def test_a34_r16_t07_delete_confirmation_uses_final_values(self):
        from core.services.bath_plans import BathPlanError
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        payload = {self.slots[0].pk: (None, None), self.slots[1].pk: (self.facility_user.pk, None)}
        with self.assertRaisesRegex(BathPlanError, "削除を確認"):
            self.save(payload)
        self.assertTrue(BathPlan.objects.filter(pk=source.pk).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())
        self.save(payload, confirm_deletions=True)
        self.assertFalse(BathPlan.objects.filter(pk=source.pk).exists())
        self.assertEqual(BathPlan.objects.get(bath_slot=self.slots[1]).facility_user_id, self.facility_user.pk)

    def test_a34_r16_t08_record_after_screen_blocks_move_and_staff_changes(self):
        from core.services.bath_plans import BathPlanError
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        token = self.token()
        BathRecord.objects.create(bath_plan=source, recorded_by=self.staff, implementation_status="未実施",
                                  not_performed_reason="本人都合", special_note_publish_status="非公開")
        for pair in [(None, self.staff.pk), (self.facility_user.pk, None)]:
            with self.subTest(pair=pair), self.assertRaises(BathPlanError):
                self.save({self.slots[0].pk: pair, self.slots[1].pk: (self.facility_user.pk if pair[0] is None else None, None)}, state_token=token)
        source.refresh_from_db()
        self.assertEqual((source.facility_user_id, source.assigned_staff_id), (self.facility_user.pk, self.staff.pk))
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())

    def test_a34_r16_t08_recorded_destination_and_staff_change_are_rejected(self):
        from core.services.bath_plans import BathPlanError
        other = FacilityUser.objects.create(full_name="記録済利用者", name_kana="キロクズミ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=1))
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        destination = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], facility_user=other, assigned_staff=self.staff)
        BathRecord.objects.create(bath_plan=destination, recorded_by=self.staff, implementation_status="未実施",
                                  not_performed_reason="本人都合", special_note_publish_status="非公開")
        new_staff = self._r16_staff("PA-R16NEW000001")
        for dest_values in [(self.facility_user.pk, self.staff.pk), (other.pk, new_staff.pk), (other.pk, None)]:
            with self.subTest(dest_values=dest_values), self.assertRaises(BathPlanError):
                self.save({self.slots[0].pk: (None, self.staff.pk), self.slots[1].pk: dest_values})
        source.refresh_from_db(); destination.refresh_from_db()
        self.assertEqual(source.facility_user_id, self.facility_user.pk)
        self.assertEqual((destination.facility_user_id, destination.assigned_staff_id), (other.pk, self.staff.pk))
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())

    def test_a34_r16_t09_move_rolls_back_on_second_audit_failure(self):
        from core.services.bath_plans import BathPlanError, _write_history
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        destination = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], assigned_staff=self.staff)
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("test audit failure")
            return _write_history(*args, **kwargs)
        with patch("core.services.bath_plans._write_history", side_effect=fail_second), self.assertRaises(BathPlanError):
            self.save({self.slots[0].pk: (None, self.staff.pk), self.slots[1].pk: (self.facility_user.pk, self.staff.pk)})
        source.refresh_from_db(); destination.refresh_from_db()
        self.assertEqual(source.facility_user_id, self.facility_user.pk)
        self.assertIsNone(destination.facility_user_id)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())

    def test_a34_r16_t10_audit_records_original_and_final_once_per_plan(self):
        staff = self._r16_staff("PA-R16NEW000001")
        old_staff = self._r16_staff("PA-R16OLD000001")
        unchanged = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[2], assigned_staff=self.staff)
        source = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=old_staff)
        destination = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], assigned_staff=self.staff)
        self.save({self.slots[0].pk: (None, staff.pk), self.slots[1].pk: (self.facility_user.pk, self.staff.pk), self.slots[2].pk: (None, self.staff.pk)})
        events = list(OperationHistory.objects.filter(target_entity="No.10").order_by("pk"))
        self.assertEqual(len(events), 2)
        by_id = {event.target_record_id: event for event in events}
        self.assertNotIn(str(unchanged.pk), by_id)
        self.assertEqual(set(by_id), {str(source.pk), str(destination.pk)})
        event = by_id[str(source.pk)]
        self.assertEqual(event.operation_type, OperationHistory.OperationType.UPDATE)
        self.assertEqual(event.change_details["before"]["assigned_staff_id"], old_staff.pk)
        self.assertEqual(event.change_details["before"]["facility_user_id"], self.facility_user.pk)
        self.assertEqual(event.change_details["after"]["assigned_staff_id"], staff.pk)
        self.assertIsNone(event.change_details["after"]["facility_user_id"])
        dest_event = by_id[str(destination.pk)]
        self.assertEqual(dest_event.operation_type, OperationHistory.OperationType.UPDATE)
        self.assertIsNone(dest_event.change_details["before"]["facility_user_id"])
        self.assertEqual(dest_event.change_details["after"]["facility_user_id"], self.facility_user.pk)
        self.assertEqual(dest_event.change_details["before"]["assigned_staff_id"], self.staff.pk)
        self.assertEqual(dest_event.change_details["after"]["assigned_staff_id"], self.staff.pk)

    def _r17_setup(self):
        user = FacilityUser.objects.create(full_name="連続移動対象", name_kana="レンゾク",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=1))
        weekly = WeeklyPlanVersion.objects.get(facility_user=self.facility_user)
        values = {f.name: getattr(weekly, f.name) for f in WeeklyPlanVersion._meta.fields
                  if f.name.startswith(("attendance_", "bathing_"))}
        WeeklyPlanVersion.objects.create(facility_user=user, effective_date=self.today, **values)
        a = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user)
        b = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], facility_user=user)
        return user, a, b

    def _r17_save(self, assignments, operations, *, token=None, confirm=False):
        from core.services.bath_plans import save_day_plan
        return save_day_plan(self.request, target_date=self.today, posted_rows=self.payload(assignments=assignments),
                             state_token=token or self.token(), confirm_deletions=confirm,
                             operation_sequence=json.dumps(operations) if operations is not None else None)

    def test_a34_r17_t06_b_e_sequential_vacated_slot_and_swap(self):
        user, a, b = self._r17_setup()
        s1, s2, s3 = [s.pk for s in self.slots]
        ops = [{"type":"move", "user_id":self.facility_user.pk, "from":s1, "to":s3},
               {"type":"move", "user_id":user.pk, "from":s2, "to":s1},
               {"type":"move", "user_id":self.facility_user.pk, "from":s3, "to":s2}]
        self._r17_save({s1:(user.pk,None), s2:(self.facility_user.pk,None)}, ops)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.facility_user_id, b.facility_user_id), (user.pk, self.facility_user.pk))
        self.assertFalse(BathPlan.objects.filter(bath_slot_id=s3).exists())
        history = list(OperationHistory.objects.filter(target_entity="No.10"))
        self.assertEqual(len(history), 2)
        self.assertEqual({h.target_record_id for h in history}, {str(a.pk), str(b.pk)})
        self.assertEqual({h.change_details['before']['facility_user_id'] for h in history}, {user.pk, self.facility_user.pk})

    def test_a34_r17_t06_c_d_f_release_assign_and_staff(self):
        user, a, b = self._r17_setup()
        s1, s2, s3 = [s.pk for s in self.slots]
        ops = [{"type":"release", "user_id":user.pk, "from":s2},
               {"type":"move", "user_id":self.facility_user.pk, "from":s1, "to":s2},
               {"type":"move", "user_id":self.facility_user.pk, "from":s2, "to":s3},
               {"type":"assign", "user_id":user.pk, "to":s1}]
        self._r17_save({s1:(user.pk,self.staff.pk), s2:(None,self.staff.pk), s3:(self.facility_user.pk,self.staff.pk)}, ops)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.facility_user_id, a.assigned_staff_id), (user.pk, self.staff.pk))
        self.assertEqual((b.facility_user_id, b.assigned_staff_id), (None, self.staff.pk))
        self.assertEqual(BathPlan.objects.get(bath_slot_id=s3).facility_user_id, self.facility_user.pk)

    def test_a34_r17_t06_g_h_i_j_k_invalid_operations_leave_no_writes(self):
        from core.services.bath_plans import BathPlanError
        user, a, b = self._r17_setup()
        s1, s2, s3 = [s.pk for s in self.slots]
        desired = {s1:(user.pk,None),s2:(self.facility_user.pk,None)}
        cases = [None, [{"type":"move","user_id":self.facility_user.pk,"from":s1,"to":s2}],
                 [{"type":"unknown","user_id":1}], [{"type":"move","user_id":user.pk,"from":s1,"to":s3}],
                 [{"type":"move","user_id":self.facility_user.pk,"from":s1,"to":999999}],
                 [{"type":"assign","user_id":user.pk,"to":s3}], [],
                 [{"type":"move","user_id":self.facility_user.pk,"from":s1,"to":s3}]]
        for operations in cases:
            with self.subTest(operations=operations), self.assertRaises(BathPlanError):
                self._r17_save(desired, operations)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.facility_user_id,b.facility_user_id),(self.facility_user.pk,user.pk))
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())

    def test_a34_r17_t06_l_m_recorded_intermediate_slot_rejected(self):
        from core.services.bath_plans import BathPlanError
        user, a, b = self._r17_setup()
        token = self.token()
        BathRecord.objects.create(bath_plan=b, recorded_by=self.staff, implementation_status="未実施", not_performed_reason="本人都合", special_note_publish_status="非公開")
        s1,s2,s3 = [s.pk for s in self.slots]
        ops = [{"type":"move","user_id":user.pk,"from":s2,"to":s3}, {"type":"move","user_id":user.pk,"from":s3,"to":s2}]
        with self.assertRaises(BathPlanError):
            self._r17_save({s1:(self.facility_user.pk,None),s2:(user.pk,None)},ops,token=token)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())

    def test_a34_r17_t06_n_o_p_conflict_noop_and_rollback(self):
        from core.services.bath_plans import BathPlanError, _write_history
        user, a, b = self._r17_setup()
        s1,s2,s3 = [s.pk for s in self.slots]
        ops = [{"type":"move","user_id":self.facility_user.pk,"from":s1,"to":s3}, {"type":"move","user_id":self.facility_user.pk,"from":s3,"to":s1}]
        token = self.token()
        self._r17_save({s1:(self.facility_user.pk,None),s2:(user.pk,None)},ops,token=token)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())
        stale = self.token()
        a.assigned_staff = self.staff; a.save(update_fields=['assigned_staff','updated_at'])
        with self.assertRaises(BathPlanError):
            self._r17_save({s1:(self.facility_user.pk,None),s2:(user.pk,None)},ops,token=stale)
        count = []
        def fail(*args, **kwargs):
            count.append(1)
            if len(count)==2: raise RuntimeError('audit failure')
            return _write_history(*args, **kwargs)
        seq = [{"type":"move","user_id":self.facility_user.pk,"from":s1,"to":s3}, {"type":"move","user_id":user.pk,"from":s2,"to":s1}]
        with patch('core.services.bath_plans._write_history',side_effect=fail), self.assertRaises(BathPlanError):
            self._r17_save({s1:(user.pk,self.staff.pk),s2:(None,None),s3:(self.facility_user.pk,None)},seq,confirm=True)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.facility_user_id,b.facility_user_id),(self.facility_user.pk,user.pk))
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())

    def test_a34_calendar_past_records_are_not_current_candidates_and_are_read_only(self):
        past = self.today - timedelta(days=1)
        plan = BathPlan.objects.create(target_date=past, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        BathRecord.objects.create(bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
                                  not_performed_reason="本人都合", special_note_publish_status="非公開")
        before = (BathPlan.objects.count(), BathRecord.objects.count(), OperationHistory.objects.count())
        response = self.client.get("/staff/bath-plans/", {"date":past.isoformat()})
        self.assertEqual(response.status_code, 200)
        cells = {cell['date']: cell for week in response.context['weeks'] for cell in week}
        self.assertEqual(cells[past]['count'], 0)
        self.assertTrue(cells[past]['has_records'])
        self.assertFalse(cells[past - timedelta(days=1)]['has_records'])
        self.assertContains(response, "入浴実施 0名")
        self.assertContains(response, "記録なし")
        self.assertEqual((BathPlan.objects.count(), BathRecord.objects.count(), OperationHistory.objects.count()), before)
        day = self.client.get("/staff/bath-plans/day/", {"date":past.isoformat()})
        self.assertEqual(day.context['past_summary']['assigned'], 1)
        self.assertEqual(day.context['past_summary']['performed'], cells[past]['count'])
        self.assertEqual(day.context['past_summary']['not_performed'], 1)

    def test_a34_recorded_slot_is_locked_and_retains_existing_form_values(self):
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        BathRecord.objects.create(bath_plan=plan, recorded_by=self.staff, implementation_status="未実施", not_performed_reason="本人都合", special_note_publish_status="非公開")
        response = self.client.get("/staff/bath-plans/day/", {"date":self.today.isoformat()})
        row = next(row for row in response.context['rows'] if row['slot'].pk == self.slots[0].pk)
        self.assertTrue(row['locked'])
        self.assertEqual(row['plan'].facility_user_id, self.facility_user.pk)
        self.assertEqual(row['plan'].assigned_staff_id, self.staff.pk)
        self.assertContains(response, 'data-locked="1"')
        self.assertContains(response, '入浴記録登録済み・変更不可')
        self.assertContains(response, 'operation_sequence')

    def test_a34_v11_mobile_controls_share_existing_single_submission(self):
        response = self.client.get('/staff/bath-plans/day/', {'date':self.today.isoformat()})
        self.assertEqual(response.status_code, 200)
        for marker in ('id="mobile-slot-cards"', 'id="mobile-unassigned-open"',
                       'id="mobile-bulk-open"', 'id="bath-mobile-dialog"',
                       'id="planned-rows"', 'id="operation-sequence"'):
            self.assertContains(response, marker, count=1)
        self.assertContains(response, 'bath-plan-experience.js?v=1.1')
        self.assertFalse(BathPlan.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity='No.10').exists())

    def test_a34_v11_read_only_days_have_no_editing_controls(self):
        for target in (self.today - timedelta(days=1), self.today + timedelta(days=1)):
            with self.subTest(target=target):
                response = self.client.get('/staff/bath-plans/day/', {'date':target.isoformat()})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'id="mobile-slot-cards"')
                self.assertNotContains(response, 'id="mobile-bulk-open"')
                self.assertNotContains(response, 'class="bath-panel bath-footer"')
        self.assertFalse(BathPlan.objects.exists())

    def test_t19_2_01_model_has_only_seven_attributes_and_protected_foreign_keys(self):
        names = {field.name for field in BathPlan._meta.fields}
        self.assertEqual(names, {"id", "target_date", "bath_slot", "facility_user", "assigned_staff", "created_at", "updated_at"})
        self.assertEqual(BathPlan._meta.get_field("bath_slot").remote_field.on_delete.__name__, "PROTECT")
        self.assertEqual(BathPlan._meta.get_field("facility_user").remote_field.on_delete.__name__, "PROTECT")
        self.assertEqual(BathPlan._meta.get_field("assigned_staff").remote_field.on_delete.__name__, "PROTECT")
        self.assertEqual(len(BathPlan._meta.constraints), 3)

    def test_t19_3_01_bath_record_fields_and_one_to_one_protection(self):
        from core.models import BathRecord
        names = {field.name for field in BathRecord._meta.fields}
        self.assertEqual(names, {
            "id", "bath_plan", "recorded_by", "implementation_status", "started_at", "ended_at",
            "not_performed_reason", "skin_status", "special_note", "special_note_publish_status",
            "confirmation_status", "confirmed_by", "confirmed_at", "confirmation_comment",
            "confirmation_comment_publish_status", "recorded_at", "created_at", "updated_at",
        })
        self.assertEqual(BathRecord._meta.get_field("bath_plan").remote_field.on_delete.__name__, "PROTECT")
        self.assertTrue(BathRecord._meta.get_field("bath_plan").unique)
        photo_field = Photo._meta.get_field("bathing_record")
        self.assertTrue(photo_field.null)
        self.assertEqual(photo_field.remote_field.on_delete.__name__, "PROTECT")

    def test_t19_3_01_duplicate_no18_for_no10_is_rejected_by_database(self):
        from core.models import BathRecord
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        values = dict(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="利用者都合", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        BathRecord.objects.create(**values)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BathRecord.objects.create(**values)

    def test_t19_3_16_photo_fk_protects_referenced_bath_record(self):
        from core.models import BathRecord
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        photo = Photo.objects.create(
            recorder=self.staff, bathing_record=record, photo_category=Photo.Category.BATHING_SKIN,
            file_reference="", comment="", captured_at=None,
        )
        with self.assertRaises(ProtectedError):
            record.delete()
        self.assertTrue(Photo.objects.filter(pk=photo.pk, bathing_record=record).exists())

    def test_t19_3_14_no9_same_day_absence_is_blocked_by_no18(self):
        from core.models import BathRecord
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        with self.assertRaises(VisitScheduleOperationError):
            create_visit_change(self.request, facility_user_id=self.facility_user.pk, target_date=self.today,
                                category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                                applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                                applicant_name="申請者", reason="欠席")
        self.assertFalse(VisitPlanChange.objects.filter(target_date=self.today).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.9").exists())

    def test_t19_3_12_and_13_no10_cannot_change_after_no18_or_its_deletion_history(self):
        from core.models import BathRecord
        from core.services.bath_plans import BathPlanError
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合", special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        with self.assertRaises(BathPlanError):
            self.save({self.slots[0].pk: (None, self.staff.pk)})
        before = {"bath_plan_id": plan.pk, "facility_user_id": self.facility_user.pk}
        record.delete()
        OperationHistory.objects.create(
            target_entity="No.18", target_record_id=str(record.pk), operation_type="削除",
            actor_type="システム利用者", actor=self.staff, operated_at=django_timezone.now(),
            change_details={"before": before, "after": None, "reason": "誤記録"},
        )
        with self.assertRaises(BathPlanError):
            self.save({self.slots[0].pk: (None, self.staff.pk)})
        plan.refresh_from_db()
        self.assertEqual(plan.facility_user_id, self.facility_user.pk)

    def test_t19_2_02_target_day_and_slot_are_unique(self):
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], assigned_staff=self.staff)

    def test_t19_2_03_target_day_and_non_null_user_are_unique(self):
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], facility_user=self.facility_user)

    def test_t19_2_04_both_assignments_null_are_rejected_by_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0])

    def test_t19_2_05_staff_only_user_only_and_both_assignments_are_allowed(self):
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], assigned_staff=self.staff)
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1], facility_user=self.facility_user)
        other = FacilityUser.objects.create(full_name="別利用者", name_kana="ベツ", care_level="要介護1", start_date=self.today)
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[2], facility_user=other, assigned_staff=self.staff)
        self.assertEqual(BathPlan.objects.filter(target_date=self.today).count(), 3)

    def test_t19_2_06_existing_old_version_is_kept_and_mixed_versions_are_rejected(self):
        old_slot = self.slots[0]
        old_slot.is_active = False
        old_slot.save(update_fields=("is_active",))
        new_version = uuid4()
        new_slot = BathSlot.objects.create(setting_version_id=new_version, slot_number=1, start_time="08:00", end_time="09:00", slot_type="区分なし", is_active=True)
        BathPlan.objects.create(target_date=self.today, bath_slot=old_slot, assigned_staff=self.staff)
        from core.services.bath_plans import BathPlanError, day_display
        version, slots, _by_slot, _candidates = day_display(self.today)
        self.assertEqual(version, old_slot.setting_version_id)
        self.assertEqual({slot.setting_version_id for slot in slots}, {old_slot.setting_version_id})
        BathPlan.objects.create(target_date=self.today, bath_slot=new_slot, facility_user=self.facility_user)
        with self.assertRaises(BathPlanError):
            day_display(self.today)

    def test_t19_2_07_calendar_exposes_past_today_and_future_modes_without_writes(self):
        from core.services.bath_plans import BathPlanError
        self.assertEqual(self.client.get("/staff/bath-plans/day/", {"date": (self.today-timedelta(days=1)).isoformat()}).status_code, 200)
        self.assertContains(self.client.get("/staff/bath-plans/day/", {"date": self.today.isoformat()}), "確定")
        future = self.client.get("/staff/bath-plans/day/", {"date": (self.today+timedelta(days=1)).isoformat()})
        self.assertNotContains(future, 'name="planned_rows"')
        self.assertFalse(BathPlan.objects.exists())

    def test_t19_2_08_candidate_derivation_uses_visit_and_bathing_preference(self):
        from core.services.bath_plans import candidates_for_day
        self.assertEqual([c["id"] for c in candidates_for_day(self.today)], [self.facility_user.pk])
        self.assertEqual(candidates_for_day(self.today + timedelta(days=1))[0]["kind"], "基本利用")

    def test_t19_2_09_and_10_assignment_clear_and_move_preserve_slot_staff(self):
        from core.services.bath_plans import day_display, issue_day_token, save_day_plan
        first, second = self.slots[:2]
        BathPlan.objects.create(target_date=self.today, bath_slot=first, facility_user=self.facility_user, assigned_staff=self.staff)
        BathPlan.objects.create(target_date=self.today, bath_slot=second, assigned_staff=self.staff)
        version, _slots, by_slot, _candidates = day_display(self.today)
        token = issue_day_token(self.request, self.today, version, list(by_slot.values()))
        save_day_plan(self.request, target_date=self.today,
                      posted_rows=self.payload(assignments={first.pk: (None, self.staff.pk), second.pk: (self.facility_user.pk, self.staff.pk)}),
                      state_token=token)
        moved = BathPlan.objects.get(target_date=self.today, facility_user=self.facility_user)
        self.assertEqual(moved.bath_slot_id, second.pk)
        self.assertEqual(moved.assigned_staff_id, self.staff.pk)
        self.assertTrue(BathPlan.objects.filter(target_date=self.today, bath_slot=first, assigned_staff=self.staff, facility_user__isnull=True).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), 2)

    def test_t19_2_11_bulk_staff_values_are_saved_only_at_confirm(self):
        from core.services.bath_plans import BathPlanError
        self.assertFalse(BathPlan.objects.exists())
        self.save({self.slots[0].pk: (None, self.staff.pk)})
        self.assertEqual(BathPlan.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10", operation_type="登録").count(), 1)
        with self.assertRaises(BathPlanError):
            self.save({self.slots[0].pk: (None, None)})

    def test_t19_2_11_and_12_bulk_controls_are_staged_and_leave_warning_is_present(self):
        response = self.client.get("/staff/bath-plans/day/", {"date": self.today.isoformat()})
        self.assertContains(response, 'id="bulk-all"')
        self.assertContains(response, 'id="apply-staff"')
        self.assertContains(response, 'type="reset"')
        from pathlib import Path
        script = (Path(__file__).parent / "static/core/bath-plan-experience.js").read_text(encoding="utf-8")
        self.assertIn("beforeunload", script)
        self.assertFalse(BathPlan.objects.exists())

    def test_t19_2_13_permission_operations_are_independent(self):
        from core.services.bath_plans import BathPlanError, save_day_plan
        FunctionPermission.objects.filter(permission_role=self.role, business_function="BATH_PLAN").update(
            create_permission="ALLOW", edit_permission="DENY", delete_permission="DENY")
        self.save({self.slots[0].pk: (None, self.staff.pk)})
        state_token = self.token()
        with self.assertRaises(BathPlanError):
            save_day_plan(self.request, target_date=self.today,
                          posted_rows=self.payload(assignments={self.slots[0].pk: (None, None)}), state_token=state_token)

    def test_t19_2_14_and_17_stale_screen_and_closed_day_are_rejected(self):
        from core.services.bath_plans import BathPlanError, save_day_plan
        token = self.token()
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], assigned_staff=self.staff)
        with self.assertRaises(BathPlanError):
            save_day_plan(self.request, target_date=self.today, posted_rows=self.payload(), state_token=token)
        BathPlan.objects.all().delete()
        FacilityCalendar.objects.create(target_date=self.today, day_type="休業日", name_reason="休業")
        with self.assertRaises(BathPlanError):
            self.save({self.slots[0].pk: (self.facility_user.pk, None)})

    def test_t19_2_15_and_16_save_is_atomic_and_unchanged_rows_have_no_history(self):
        from core.services.bath_plans import BathPlanError
        from unittest.mock import patch
        with patch("core.services.bath_plans.OperationHistory.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(BathPlanError):
                self.save({self.slots[0].pk: (self.facility_user.pk, self.staff.pk)})
        self.assertFalse(BathPlan.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.10").exists())
        self.save({self.slots[0].pk: (self.facility_user.pk, self.staff.pk)})
        history_count = OperationHistory.objects.filter(target_entity="No.10").count()
        self.save({self.slots[0].pk: (self.facility_user.pk, self.staff.pk)})
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), history_count)

    def test_t19_2_18_same_day_absence_releases_user_and_keeps_staff(self):
        from core.services.visit_schedule import create_visit_change
        row = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], facility_user=self.facility_user, assigned_staff=self.staff)
        create_visit_change(self.request, facility_user_id=self.facility_user.pk, target_date=self.today,
                            category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                            applicant_name="申請者", reason="当日欠席")
        row.refresh_from_db()
        self.assertIsNone(row.facility_user_id)
        self.assertEqual(row.assigned_staff_id, self.staff.pk)
        self.assertEqual(OperationHistory.objects.filter(target_entity__in=("No.9", "No.10")).count(), 2)

    def test_t19_2_18_content_change_to_no_bathing_releases_only_current_day_assignment(self):
        from core.services.visit_schedule import create_visit_change
        row = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                      facility_user=self.facility_user, assigned_staff=self.staff)
        create_visit_change(self.request, facility_user_id=self.facility_user.pk, target_date=self.today,
                            category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
                            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                            applicant_name="申請者", reason="入浴希望なし",
                            bathing_preference=VisitPlanChange.BathingPreference.NO)
        row.refresh_from_db()
        self.assertIsNone(row.facility_user_id)
        self.assertEqual(row.assigned_staff_id, self.staff.pk)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), 1)

    def _assert_no9_no_bathing_is_blocked_by_no18(self, implementation_status):
        from core.models import BathRecord
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        plan = BathPlan.objects.create(
            target_date=self.today, bath_slot=self.slots[0],
            facility_user=self.facility_user, assigned_staff=self.staff,
        )
        record_values = {
            "bath_plan": plan, "recorded_by": self.staff,
            "implementation_status": implementation_status,
            "special_note_publish_status": BathRecord.PublishStatus.PRIVATE,
        }
        if implementation_status == BathRecord.ImplementationStatus.PERFORMED:
            record_values.update(started_at="09:00", ended_at="09:30")
        else:
            record_values["not_performed_reason"] = "本人都合"
        record = BathRecord.objects.create(**record_values)
        before_counts = {
            "no9": VisitPlanChange.objects.count(),
            "no10_history": OperationHistory.objects.filter(target_entity="No.10").count(),
            "no18_history": OperationHistory.objects.filter(target_entity="No.18").count(),
            "no29": OperationHistory.objects.count(),
        }

        with self.assertRaisesRegex(VisitScheduleOperationError, "入浴記録があるため"):
            create_visit_change(
                self.request, facility_user_id=self.facility_user.pk, target_date=self.today,
                category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
                applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                applicant_name="申請者", reason="入浴希望なし",
                bathing_preference=VisitPlanChange.BathingPreference.NO,
            )

        plan.refresh_from_db()
        record.refresh_from_db()
        self.assertEqual(plan.facility_user_id, self.facility_user.pk)
        self.assertEqual(plan.assigned_staff_id, self.staff.pk)
        self.assertEqual(record.bath_plan_id, plan.pk)
        self.assertEqual(VisitPlanChange.objects.count(), before_counts["no9"])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), before_counts["no10_history"])
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.18").count(), before_counts["no18_history"])
        self.assertEqual(OperationHistory.objects.count(), before_counts["no29"])

    def test_t19_3_24_no9_no_bathing_is_blocked_by_performed_no18_without_writes(self):
        from core.models import BathRecord
        self._assert_no9_no_bathing_is_blocked_by_no18(BathRecord.ImplementationStatus.PERFORMED)

    def test_t19_3_25_no9_no_bathing_is_blocked_by_unperformed_no18_without_writes(self):
        from core.models import BathRecord
        self._assert_no9_no_bathing_is_blocked_by_no18(BathRecord.ImplementationStatus.NOT_PERFORMED)

    def test_t19_3_26_shared_release_blocks_live_no18_and_deleted_no18_history(self):
        from core.models import BathRecord
        from core.services.bath_plans import BathPlanError, release_user_assignment
        live_plan = BathPlan.objects.create(
            target_date=self.today, bath_slot=self.slots[0],
            facility_user=self.facility_user, assigned_staff=self.staff,
        )
        live_record = BathRecord.objects.create(
            bath_plan=live_plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合",
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        before_no10 = OperationHistory.objects.filter(target_entity="No.10").count()
        with self.assertRaisesRegex(BathPlanError, "入浴記録がある"):
            release_user_assignment(self.today, self.facility_user, actor=self.staff, reason="テスト")
        live_plan.refresh_from_db()
        self.assertEqual(live_plan.facility_user_id, self.facility_user.pk)
        self.assertTrue(BathRecord.objects.filter(pk=live_record.pk, bath_plan=live_plan).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), before_no10)

        other_user = FacilityUser.objects.create(
            full_name="削除履歴利用者", name_kana="サクジョリレキ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=30),
        )
        deleted_plan = BathPlan.objects.create(
            target_date=self.today, bath_slot=self.slots[1],
            facility_user=other_user, assigned_staff=self.staff,
        )
        deleted_record = BathRecord.objects.create(
            bath_plan=deleted_plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="本人都合",
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        deleted_record_id = deleted_record.pk
        deleted_record.delete()
        OperationHistory.objects.create(
            target_entity="No.18", target_record_id=str(deleted_record_id),
            operation_type=OperationHistory.OperationType.DELETE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=self.staff,
            operated_at=django_timezone.now(),
            change_details={"before": {"bath_plan_id": deleted_plan.pk}, "after": None},
        )
        before_no10 = OperationHistory.objects.filter(target_entity="No.10").count()
        before_no29 = OperationHistory.objects.count()
        with self.assertRaisesRegex(BathPlanError, "削除された枠"):
            release_user_assignment(self.today, other_user, actor=self.staff, reason="テスト")
        deleted_plan.refresh_from_db()
        self.assertEqual(deleted_plan.facility_user_id, other_user.pk)
        self.assertEqual(deleted_plan.assigned_staff_id, self.staff.pk)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), before_no10)
        self.assertEqual(OperationHistory.objects.count(), before_no29)
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        with self.assertRaises(VisitScheduleOperationError):
            create_visit_change(
                self.request, facility_user_id=other_user.pk, target_date=self.today,
                category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
                applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                applicant_name="申請者", reason="入浴希望なし",
                bathing_preference=VisitPlanChange.BathingPreference.NO,
            )
        self.assertFalse(VisitPlanChange.objects.filter(facility_user=other_user).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), before_no10)
        self.assertEqual(OperationHistory.objects.count(), before_no29)

    def test_t19_2_18_no9_and_no10_histories_roll_back_together(self):
        from unittest.mock import patch
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                facility_user=self.facility_user, assigned_staff=self.staff)
        original = OperationHistory.objects.create

        def fail_no10(**kwargs):
            if kwargs.get("target_entity") == "No.10":
                raise RuntimeError("No.10 audit failure")
            return original(**kwargs)

        with patch("core.services.bath_plans.OperationHistory.objects.create", side_effect=fail_no10):
            with self.assertRaises(VisitScheduleOperationError):
                create_visit_change(self.request, facility_user_id=self.facility_user.pk, target_date=self.today,
                                    category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                                    applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                                    applicant_name="申請者", reason="当日欠席")
        self.assertFalse(VisitPlanChange.objects.filter(target_date=self.today).exists())
        self.assertEqual(BathPlan.objects.get(target_date=self.today).facility_user_id, self.facility_user.pk)
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.9", "No.10")).exists())

    def test_t19_2_19_emergency_closure_deletes_only_day_plan_and_audits(self):
        from core.services.facility_calendar import change_calendar_exception
        row = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], assigned_staff=self.staff)
        change_calendar_exception(self.request, action="emergency_close", target_date=self.today,
                                  nonce=uuid4().hex, reason="緊急休業", confirm_change=True, before_open=True,
                                  expected=_calendar_closure_expected(self.today))
        self.assertFalse(BathPlan.objects.filter(pk=row.pk).exists())
        self.assertTrue(BathSlot.objects.filter(pk=self.slots[0].pk).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10", operation_type="削除").count(), 1)

    def test_t19_2_19_no31_and_no10_delete_roll_back_together_on_audit_failure(self):
        from unittest.mock import patch
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0], assigned_staff=self.staff)
        with patch("core.services.bath_plans.OperationHistory.objects.create", side_effect=RuntimeError("No.10 audit failure")):
            with self.assertRaises(FacilityCalendarError):
                change_calendar_exception(self.request, action="emergency_close", target_date=self.today,
                                         nonce=uuid4().hex, reason="緊急休業", confirm_change=True, before_open=True,
                                         expected=_calendar_closure_expected(self.today))
        self.assertFalse(FacilityCalendar.objects.filter(target_date=self.today).exists())
        self.assertTrue(BathPlan.objects.filter(target_date=self.today).exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.31", "No.10")).exists())

    def _past_plan(self, *, user=None, slot=None, assigned_staff=None):
        target = self.today - timedelta(days=1)
        return BathPlan.objects.create(
            target_date=target, bath_slot=slot or self.slots[0],
            facility_user=user if user is not None else self.facility_user,
            assigned_staff=assigned_staff if assigned_staff is not None else self.staff,
        )

    def _past_user(self, number):
        user = FacilityUser.objects.create(
            full_name=f"過去入浴利用者{number}", name_kana=f"カコニュウヨク{number}",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=30),
        )
        weekly = {field: WeeklyPlanVersion.DayValue.YES for field in (
            "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
            "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun",
            "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri",
            "bathing_sat",
        )}
        WeeklyPlanVersion.objects.create(
            facility_user=user, effective_date=self.today - timedelta(days=30), **weekly,
        )
        return user

    def _grant_notebook_view(self, value="ALLOW"):
        FunctionPermission.objects.create(
            permission_role=self.role, business_function="NOTEBOOK_MANAGE",
            view_permission=value, create_permission="NOT_APPLICABLE",
            edit_permission="NOT_APPLICABLE", delete_permission="NOT_APPLICABLE",
            confirm_permission="NOT_APPLICABLE", publish_permission="NOT_APPLICABLE",
            manage_permission="NOT_APPLICABLE",
        )

    def test_t19_2_22_past_screen_shows_no18_performed_unperformed_and_missing_without_staff_only_rows(self):
        from core.models import BathRecord
        target = self.today - timedelta(days=1)
        base_weekly = WeeklyPlanVersion.objects.get(facility_user=self.facility_user)
        for field in (
            "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
            "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun",
            "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri",
            "bathing_sat",
        ):
            setattr(base_weekly, field, WeeklyPlanVersion.DayValue.NO)
        base_weekly.save()
        performed_user = self._past_user(1)
        unperformed_user = self._past_user(2)
        missing_user = self._past_user(3)
        performed_plan = self._past_plan(user=performed_user, slot=self.slots[0])
        unperformed_plan = self._past_plan(user=unperformed_user, slot=self.slots[1])
        self._past_plan(user=missing_user, slot=self.slots[2])
        staff_only_slot = BathSlot.objects.create(
            setting_version_id=self.version, slot_number=4, start_time="12:00", end_time="13:00",
            slot_type="区分なし", is_active=True,
        )
        BathPlan.objects.create(target_date=target, bath_slot=staff_only_slot, assigned_staff=self.staff)
        BathRecord.objects.create(
            bath_plan=performed_plan, recorded_by=self.staff, implementation_status="実施",
            started_at="09:05", ended_at="09:35", special_note_publish_status="非公開",
            confirmation_status="確認済み", confirmed_by=self.staff,
            confirmed_at=django_timezone.now(),
        )
        BathRecord.objects.create(
            bath_plan=unperformed_plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note_publish_status="非公開",
        )

        history_before = OperationHistory.objects.count()
        response = self.client.get("/staff/bath-plans/day/", {"date": target.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "過去日は参照専用です。")
        self.assertEqual(response.context["past_summary"], {"assigned": 3, "performed": 1, "not_performed": 1, "no_record": 1})
        self.assertContains(response, "割当済み")
        self.assertNotContains(response, "入浴希望あり")
        self.assertContains(response, "過去入浴利用者1")
        self.assertContains(response, "過去入浴利用者2")
        self.assertContains(response, "過去入浴利用者3")
        self.assertContains(response, "09:05〜09:35")
        self.assertContains(response, "確認済み")
        self.assertContains(response, "記録なし")
        self.assertEqual(len(response.context["rows"]), 3)
        self.assertNotContains(response, "No.18未実装")
        self.assertNotContains(response, 'name="planned_rows"')
        self.assertNotContains(response, "type=\"submit\"")
        self.assertEqual(OperationHistory.objects.count(), history_before)

    def test_t19_2_23_past_screen_shows_no_plan_message_and_has_no_edit_or_delete_controls(self):
        target = self.today - timedelta(days=1)
        history_before = OperationHistory.objects.count()
        response = self.client.get("/staff/bath-plans/day/", {"date": target.isoformat()})
        self.assertContains(response, "保存済みの入浴予定はありません")
        self.assertNotContains(response, 'name="planned_rows"')
        self.assertNotContains(response, "割当解除")
        post = self.client.post("/staff/bath-plans/day/", {"target_date": target.isoformat()})
        self.assertEqual(post.status_code, 403)
        self.assertEqual(OperationHistory.objects.count(), history_before)

    def test_t19_2_24_past_screen_shows_notebook_link_or_absence_only_with_view_permission(self):
        from django.urls import reverse
        target = self.today - timedelta(days=1)
        with_notebook = self._past_user(4)
        without_notebook = self._past_user(5)
        self._past_plan(user=with_notebook, slot=self.slots[0])
        self._past_plan(user=without_notebook, slot=self.slots[1])
        Notebook.objects.create(facility_user=with_notebook, target_date=target, body="過去日の連絡帳")
        self._grant_notebook_view()

        response = self.client.get("/staff/bath-plans/day/", {"date": target.isoformat()})
        self.assertContains(response, "連絡帳を開く")
        self.assertContains(response, f"{reverse('notebook-detail', args=(with_notebook.pk,))}?history=1&amp;date={target.isoformat()}")
        self.assertContains(response, "連絡帳なし")
        history_response = self.client.get(
            reverse("notebook-detail", args=(with_notebook.pk,)),
            {"history": "1", "date": target.isoformat()},
        )
        self.assertEqual(history_response.status_code, 200)

    def test_t19_2_25_past_screen_hides_no18_and_no26_existence_without_permissions(self):
        from core.models import BathRecord
        target = self.today - timedelta(days=1)
        plan = self._past_plan()
        BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="実施",
            started_at="09:05", ended_at="09:35", special_note_publish_status="非公開",
        )
        Notebook.objects.create(facility_user=self.facility_user, target_date=target, body="権限非表示の連絡帳")
        FunctionPermission.objects.filter(
            permission_role=self.role, business_function="BATH_RECORD",
        ).update(view_permission="DENY")
        response = self.client.get("/staff/bath-plans/day/", {"date": target.isoformat()})
        self.assertNotContains(response, "実施 1人")
        self.assertNotContains(response, "09:05〜09:35")
        self.assertNotContains(response, "No.18実績")
        self.assertNotContains(response, "連絡帳なし")
        self.assertNotContains(response, "連絡帳を開く")

    def test_t19_2_26_today_and_future_modes_keep_existing_controls_and_no_stale_no18_warning(self):
        today_response = self.client.get("/staff/bath-plans/day/", {"date": self.today.isoformat()})
        future_response = self.client.get(
            "/staff/bath-plans/day/", {"date": (self.today + timedelta(days=1)).isoformat()},
        )
        self.assertContains(today_response, 'name="planned_rows"')
        self.assertNotContains(today_response, "No.18未実装")
        self.assertNotContains(future_response, 'name="planned_rows"')
        self.assertContains(future_response, "未来日は候補の参照のみです")

    def _no18_plan_and_default(self):
        from core.models import SystemSetting
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        SystemSetting.objects.create(
            setting_code="BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS", setting_name="入浴特記事項公開初期値",
            setting_category="公開初期値", setting_value="非公開", value_type="選択", is_active=True,
        )
        return plan

    def test_t19_3_create_uses_approved_setting_and_writes_atomic_history(self):
        from core.models import BathRecord
        from core.services.bath_records import create_record
        plan = self._no18_plan_and_default()
        record = create_record(self.request, plan_id=plan.pk, implementation_status="実施",
                               started_at=datetime.strptime("10:00", "%H:%M").time(),
                               ended_at=datetime.strptime("10:00", "%H:%M").time(), skin_status="異常なし")
        self.assertEqual(record.special_note_publish_status, "非公開")
        self.assertEqual(record.confirmation_status, "未確認")
        self.assertEqual(record.confirmation_comment_publish_status, "非公開")
        self.assertFalse(record.requires_review)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.18", operation_type="登録").count(), 1)
        self.assertEqual(BathRecord.objects.count(), 1)

    def test_t19_3_create_requires_both_no10_assignments_and_assigned_staff_actor(self):
        from core.services.bath_records import BathRecordError, create_record
        from types import SimpleNamespace
        self._no18_plan_and_default()
        other_user = FacilityUser.objects.create(
            full_name="入浴担当別利用者", name_kana="ベツリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=1),
        )
        user_only = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[1],
                                            facility_user=other_user)
        with self.assertRaises(BathRecordError):
            create_record(self.request, plan_id=user_only.pk, implementation_status="未実施",
                          not_performed_reason="本人都合")
        other = SystemUser.objects.create_user(
            login_identifier="PA-BATHOTHER001", password="Bath-Plan-Other-Password-1",
            permission_role=self.role, full_name="別担当者", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED, credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        other_request = SimpleNamespace(user=other)
        plan = BathPlan.objects.get(target_date=self.today, bath_slot=self.slots[0])
        with self.assertRaises(BathRecordError):
            create_record(other_request, plan_id=plan.pk, implementation_status="未実施",
                          not_performed_reason="本人都合")
        self.assertFalse(BathRecord.objects.exists())

    def test_t19_3_result_fields_and_no_unapproved_time_order_rule(self):
        from core.services.bath_records import BathRecordError, create_record
        plan = self._no18_plan_and_default()
        with self.assertRaises(BathRecordError):
            create_record(self.request, plan_id=plan.pk, implementation_status="実施")
        with self.assertRaises(BathRecordError):
            create_record(self.request, plan_id=plan.pk, implementation_status="未実施")
        record = create_record(self.request, plan_id=plan.pk, implementation_status="実施",
                               started_at=datetime.strptime("11:00", "%H:%M").time(),
                               ended_at=datetime.strptime("10:00", "%H:%M").time(), skin_status=None)
        self.assertEqual(record.started_at, datetime.strptime("11:00", "%H:%M").time())
        self.assertEqual(record.ended_at, datetime.strptime("10:00", "%H:%M").time())

    def test_t19_3_abnormal_skin_requires_special_note_at_service_boundary(self):
        from core.services.bath_records import BathRecordError, create_record
        plan = self._no18_plan_and_default()
        with self.assertRaises(BathRecordError):
            create_record(self.request, plan_id=plan.pk, implementation_status="未実施",
                          not_performed_reason="本人都合", skin_status="異常あり")
        self.assertFalse(BathRecord.objects.exists())

    def test_t19_3_create_rejects_missing_or_invalid_publish_default(self):
        from core.models import BathRecord
        from core.services.bath_records import BathRecordError, create_record
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        with self.assertRaises(BathRecordError):
            create_record(self.request, plan_id=plan.pk, implementation_status="未実施",
                          not_performed_reason="本人都合")
        from core.models import SystemSetting
        SystemSetting.objects.create(setting_code="BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS",
                                     setting_name="設定", setting_category="公開初期値",
                                     setting_value="不正", value_type="選択", is_active=True)
        with self.assertRaises(BathRecordError):
            create_record(self.request, plan_id=plan.pk, implementation_status="未実施",
                          not_performed_reason="本人都合")
        self.assertFalse(BathRecord.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.18").exists())

    def test_t19_3_review_formula_matches_dec038_and_no18_absence_is_not_unperformed(self):
        from core.models import BathRecord
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note_publish_status="非公開",
        )
        self.assertFalse(record.requires_review)
        record.skin_status = "異常あり"
        record.special_note = "発赤"
        self.assertTrue(record.requires_review)
        record.confirmation_status = "確認済み"
        record.confirmed_by = self.staff
        record.confirmed_at = django_timezone.now()
        self.assertFalse(record.requires_review)
        self.assertFalse(BathRecord.objects.filter(bath_plan__target_date=self.today).exclude(pk=record.pk).exists())

    def test_t19_3_confirmed_note_edit_resets_confirmation_and_keeps_comment(self):
        from core.models import BathRecord
        from core.services.bath_records import edit_record
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note="前の特記事項",
            special_note_publish_status="公開", confirmation_status="確認済み",
            confirmed_by=self.staff, confirmed_at=django_timezone.now(), confirmation_comment="確認記録",
        )
        edit_record(self.request, record_id=record.pk, implementation_status="未実施",
                    not_performed_reason="本人都合", special_note="新しい特記事項",
                    confirmation_comment="確認記録")
        record.refresh_from_db()
        history = OperationHistory.objects.get(target_entity="No.18", target_record_id=str(record.pk))
        self.assertEqual(record.confirmation_status, "未確認")
        self.assertIsNone(record.confirmed_by_id)
        self.assertIsNone(record.confirmed_at)
        self.assertEqual(record.confirmation_comment, "確認記録")
        self.assertEqual(record.special_note_publish_status, "非公開")
        self.assertEqual(history.change_details["previous_confirmed_by_id"], self.staff.pk)

    def test_t19_3_confirm_and_publication_are_separate_audited_permissions(self):
        from core.models import BathRecord
        from core.services.bath_records import change_publication, confirm_record
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note_publish_status="非公開",
        )
        confirm_record(self.request, record_id=record.pk, confirmation_comment="確認")
        change_publication(self.request, record_id=record.pk, special_note_publish_status="公開")
        record.refresh_from_db()
        self.assertEqual(record.confirmation_status, "確認済み")
        self.assertEqual(record.special_note_publish_status, "公開")
        self.assertEqual(record.confirmation_comment_publish_status, "非公開")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.18").count(), 2)

    def test_t19_3_edit_and_publish_permissions_are_independent(self):
        from core.models import BathRecord
        from core.services.bath_records import BathRecordError, change_publication, edit_record
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note_publish_status="非公開",
        )
        permission = FunctionPermission.objects.get(permission_role=self.role, business_function="BATH_RECORD")
        permission.edit_permission = "NOT_APPLICABLE"
        permission.confirm_permission = "NOT_APPLICABLE"
        permission.publish_permission = "ALLOW"
        permission.save(update_fields=("edit_permission", "confirm_permission", "publish_permission"))
        with self.assertRaises(BathRecordError):
            edit_record(self.request, record_id=record.pk, implementation_status="未実施",
                        not_performed_reason="訂正")
        change_publication(self.request, record_id=record.pk, special_note_publish_status="公開")
        permission.edit_permission = "ALLOW"
        permission.publish_permission = "NOT_APPLICABLE"
        permission.save(update_fields=("edit_permission", "publish_permission"))
        with self.assertRaises(BathRecordError):
            change_publication(self.request, record_id=record.pk, special_note_publish_status="非公開")

    def test_t19_3_no18_create_does_not_change_no32_or_no35_audit_version(self):
        from core.models import BathRecord
        from core.services.bath_records import create_record
        plan = self._no18_plan_and_default()
        version_id = plan.bath_slot.setting_version_id
        prior_no32 = OperationHistory.objects.filter(target_entity="No.32").count()
        prior_no35 = OperationHistory.objects.filter(target_entity="No.35").count()
        record = create_record(self.request, plan_id=plan.pk, implementation_status="未実施",
                               not_performed_reason="本人都合")
        record.refresh_from_db()
        self.assertEqual(record.bath_plan.bath_slot.setting_version_id, version_id)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), prior_no32)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.35").count(), prior_no35)

    def test_t19_3_confirmation_comment_may_be_manually_published_only_by_publish_operation(self):
        from core.models import BathRecord
        from core.services.bath_records import change_publication
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note_publish_status="非公開",
            confirmation_comment="確認しました。",
        )
        change_publication(self.request, record_id=record.pk, special_note_publish_status="非公開",
                           confirmation_comment_publish_status="公開")
        record.refresh_from_db()
        self.assertEqual(record.confirmation_comment_publish_status, "公開")

    def test_t19_3_confirmed_note_deletion_uses_staff_name_and_records_original(self):
        from core.models import BathRecord
        from core.services.bath_records import edit_record
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", skin_status="異常あり", special_note="発赤",
            special_note_publish_status="公開", confirmation_status="確認済み",
            confirmed_by=self.staff, confirmed_at=django_timezone.now(),
        )
        edit_record(self.request, record_id=record.pk, implementation_status="未実施",
                    not_performed_reason="本人都合", skin_status="異常あり", special_note="")
        record.refresh_from_db()
        history = OperationHistory.objects.get(target_entity="No.18", target_record_id=str(record.pk))
        self.assertEqual(record.special_note, f"{self.staff.full_name}により特記事項が削除されました。")
        self.assertEqual(history.change_details["before"]["special_note"], "発赤")
        self.assertEqual(record.special_note_publish_status, "非公開")
        self.assertEqual(record.confirmation_status, "未確認")

    def test_t19_3_history_failure_rolls_back_bath_record_create(self):
        from unittest.mock import patch
        from core.models import BathRecord
        from core.services.bath_records import create_record
        plan = self._no18_plan_and_default()
        with patch("core.services.bath_records.OperationHistory.objects.create", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                create_record(self.request, plan_id=plan.pk, implementation_status="未実施",
                              not_performed_reason="本人都合")
        self.assertFalse(BathRecord.objects.exists())

    def test_t19_3_delete_writes_before_snapshot_and_reason(self):
        from core.models import BathRecord
        from core.services.bath_records import delete_record
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", special_note_publish_status="非公開",
        )
        record_id = record.pk
        delete_record(self.request, record_id=record_id, reason="誤記録でした")
        history = OperationHistory.objects.get(target_entity="No.18", target_record_id=str(record_id))
        self.assertEqual(history.operation_type, "削除")
        self.assertEqual(history.change_details["reason"], "誤記録でした")
        self.assertEqual(history.change_details["before"]["bath_plan_id"], plan.pk)
        self.assertFalse(BathRecord.objects.filter(pk=record_id).exists())

    def test_t19_3_a1_screen_lists_assigned_users_and_displays_derived_attention(self):
        from core.models import BathRecord
        plan = self._no18_plan_and_default()
        BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", skin_status="異常あり", special_note="発赤",
            special_note_publish_status="非公開",
        )
        self.client.force_login(self.staff)
        response = self.client.get("/staff/bath-records/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "要確認")
        self.assertContains(response, self.facility_user.full_name)
        self.assertContains(response, "詳細を見る")
        self.assertContains(response, f"/staff/bath-records/{BathRecord.objects.get().pk}/")

    def test_t19_4_bath_list_uses_compact_cards_and_keeps_existing_create_route(self):
        plan = self._no18_plan_and_default()
        response = self.client.get("/staff/bath-records/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="bath-plan-card"')
        self.assertContains(response, self.facility_user.full_name)
        self.assertContains(response, self.staff.full_name)
        self.assertContains(response, "実施待ち")
        self.assertContains(response, "記録する")
        self.assertContains(response, 'src="/static/core/staff-bath/icons/bath.svg"')
        self.assertNotContains(response, 'src="/static/core/staff-bath/icons/steam.svg"')
        self.assertContains(response, f"/staff/bath-records/plan/{plan.pk}/")
        self.assertContains(response, "staff-bath-theme.css")

    def test_t19_4_bath_create_form_keeps_status_and_skin_unselected_and_uses_existing_values(self):
        plan = self._no18_plan_and_default()
        response = self.client.get(f"/staff/bath-records/plan/{plan.pk}/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('name="implementation_status" value="実施"', content)
        self.assertIn('name="implementation_status" value="未実施"', content)
        self.assertNotIn('name="implementation_status" value="実施" checked', content)
        self.assertNotIn('name="implementation_status" value="未実施" checked', content)
        self.assertIn('name="skin_status" value="" checked', content)
        self.assertIn('name="skin_status" value="異常なし"', content)
        self.assertIn('name="skin_status" value="異常あり"', content)
        self.assertIn('name="action" value="create"', content)
        self.assertIn('id="id_started_at" name="started_at" type="time" value="09:00"', content)
        self.assertIn('id="id_ended_at" name="ended_at" type="time" value="10:00"', content)
        self.assertIn('data-bath-new-entry', content)
        self.assertIn('data-bath-voice-slot="not-performed"', content)
        self.assertIn('data-bath-voice-slot="special-note"', content)
        self.assertIn('data-bath-note-requirement>任意</strong>', content)
        self.assertIn("入浴記録を保存する", content)
        self.assertNotIn('name="action" value="confirm"', content)
        self.assertNotIn('name="action" value="publish"', content)

        plan.bath_slot = self.slots[1]
        plan.save(update_fields=["bath_slot"])
        other_slot_response = self.client.get(f"/staff/bath-records/plan/{plan.pk}/")
        self.assertContains(other_slot_response, 'id="id_started_at" name="started_at" type="time" value="10:00"')
        self.assertContains(other_slot_response, 'id="id_ended_at" name="ended_at" type="time" value="11:00"')

    def test_t19_4_bath_create_validation_renders_bound_values_and_field_errors(self):
        from core.models import BathRecord
        plan = self._no18_plan_and_default()
        response = self.client.post(f"/staff/bath-records/plan/{plan.pk}/", {
            "action": "create", "implementation_status": "実施", "started_at": "09:12",
            "ended_at": "09:37", "not_performed_reason": "", "skin_status": "異常あり",
            "special_note": "", "csrfmiddlewaretoken": "test",
        })
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("皮膚状態が異常ありの場合は特記事項を入力してください。", content)
        self.assertNotIn("実施の場合は開始時刻を入力してください。", content)
        self.assertNotIn("実施の場合は終了時刻を入力してください。", content)
        self.assertIn('value="実施" checked', content)
        self.assertIn('id="id_started_at" name="started_at" type="time" value="09:12"', content)
        self.assertIn('id="id_ended_at" name="ended_at" type="time" value="09:37"', content)
        self.assertIn('data-bath-note-requirement', content)
        self.assertIn('bath-note-required is-required', content)
        self.assertIn('data-bath-note-requirement>必須</strong>', content)
        self.assertIn('required aria-required="true"', content)
        self.assertIn('name="special_note" rows="2" placeholder=', content)
        self.assertEqual(BathRecord.objects.count(), 0)

    def test_t19_5_bath_create_saves_staff_edited_times_without_using_plan_values(self):
        from core.models import BathRecord
        plan = self._no18_plan_and_default()
        response = self.client.post(f"/staff/bath-records/plan/{plan.pk}/", {
            "action": "create", "implementation_status": "実施", "started_at": "09:12",
            "ended_at": "09:37", "not_performed_reason": "", "skin_status": "異常なし",
            "special_note": "", "csrfmiddlewaretoken": "test",
        })
        self.assertEqual(response.status_code, 302)
        record = BathRecord.objects.get(bath_plan=plan)
        self.assertEqual(record.started_at.strftime("%H:%M"), "09:12")
        self.assertEqual(record.ended_at.strftime("%H:%M"), "09:37")

    def test_t19_5_bath_correction_form_keeps_saved_times_instead_of_plan_times(self):
        from core.models import BathRecord
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="実施",
            started_at=datetime.strptime("09:12", "%H:%M").time(),
            ended_at=datetime.strptime("09:37", "%H:%M").time(),
            skin_status="異常なし", special_note_publish_status="非公開",
        )
        response = self.client.get(f"/staff/bath-records/{record.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="edit_started_at" name="started_at" type="time" value="09:12"')
        self.assertContains(response, 'id="edit_ended_at" name="ended_at" type="time" value="09:37"')

    def test_t19_4_bath_record_detail_keeps_separate_existing_operations_and_facts(self):
        from core.models import BathRecord
        plan = self._no18_plan_and_default()
        record = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff, implementation_status="未実施",
            not_performed_reason="本人都合", skin_status="異常なし", special_note="体調に配慮",
            special_note_publish_status="非公開",
        )
        response = self.client.get(f"/staff/bath-records/{record.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "本人都合")
        self.assertContains(response, "体調に配慮")
        self.assertContains(response, 'name="action" value="edit"')
        self.assertContains(response, 'name="action" value="confirm"')
        self.assertContains(response, 'name="action" value="publish"')
        self.assertContains(response, 'name="action" value="delete"')
        self.assertContains(response, "確認コメント（非公開）")


class BathPlanConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.today = django_timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="日別入浴予定競合テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-BATHCONCUR01", password="Bath-Plan-Concurrency-Password-1",
            permission_role=self.role, full_name="入浴予定競合職員",
            account_type=SystemUser.AccountType.STAFF, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        for code in ("BATH_PLAN", "BATH_RECORD", "CALENDAR_EXCEPTION", "BATH_SLOT_SETTING", "VISIT_CHANGE"):
            FunctionPermission.objects.create(
                permission_role=self.role, business_function=code,
                view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
                delete_permission="ALLOW", confirm_permission="ALLOW" if code == "BATH_RECORD" else "NOT_APPLICABLE",
                publish_permission="ALLOW" if code == "BATH_RECORD" else "NOT_APPLICABLE", manage_permission="ALLOW",
            )
        self.facility_user = FacilityUser.objects.create(
            full_name="競合入浴利用者", name_kana="キョウゴウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.today - timedelta(days=20),
        )
        operation_values = {field: WeeklyPlanVersion.DayValue.YES for field in (
            "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed",
            "attendance_thu", "attendance_fri", "attendance_sat", "bathing_sun",
            "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri", "bathing_sat",
        )}
        WeeklyPlanVersion.objects.create(facility_user=self.facility_user,
                                         effective_date=self.today-timedelta(days=20), **operation_values)
        FacilityOperationVersion.objects.create(
            effective_date=self.today-timedelta(days=20), sunday="営業", monday="営業", tuesday="営業",
            wednesday="営業", thursday="営業", friday="営業", saturday="営業", holiday_policy="原則営業",
        )
        self.version = uuid4()
        self.slots = [
            BathSlot.objects.create(setting_version_id=self.version, slot_number=i,
                                    start_time=datetime.strptime(f"{8+i:02}:00", "%H:%M").time(),
                                    end_time=datetime.strptime(f"{9+i:02}:00", "%H:%M").time(),
                                    slot_type="区分なし", is_active=True)
            for i in range(1, 3)
        ]

    def _token_and_payload(self, slot_id):
        from types import SimpleNamespace
        from core.services.bath_plans import day_display, issue_day_token
        request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
        version, slots, by_slot, _ = day_display(self.today)
        token = issue_day_token(request, self.today, version, list(by_slot.values()))
        data = [{"slot_id": slot.pk,
                 "facility_user_id": self.facility_user.pk if slot.pk == slot_id else None,
                 "assigned_staff_id": self.staff.pk if slot.pk == slot_id else None}
                for slot in slots]
        return token, json.dumps(data)

    def test_t19_3_19_concurrent_no9_absence_and_no10_assignment_leave_no_user_assignment(self):
        from types import SimpleNamespace
        from core.services.bath_plans import BathPlanError, save_day_plan
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        token, payload = self._token_and_payload(self.slots[0].pk)
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def save_plan():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                save_day_plan(request, target_date=self.today, posted_rows=payload, state_token=token)
                outcome = "no10_saved"
            except BathPlanError:
                outcome = "no10_rejected"
            except Exception as exc:
                outcome = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock:
                outcomes.append(outcome)

        def create_absence():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                create_visit_change(
                    request, facility_user_id=self.facility_user.pk, target_date=self.today,
                    category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                    applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                    applicant_name="申請者", reason="当日欠席",
                )
                outcome = "no9_saved"
            except VisitScheduleOperationError:
                outcome = "no9_rejected"
            except Exception as exc:
                outcome = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=save_plan), threading.Thread(target=create_absence)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(any(outcome.startswith("unexpected:") for outcome in outcomes), outcomes)
        self.assertIn("no9_saved", outcomes)
        self.assertTrue(set(outcomes).issubset({"no9_saved", "no10_saved", "no10_rejected"}), outcomes)
        self.assertFalse(BathPlan.objects.filter(target_date=self.today, facility_user=self.facility_user).exists())
        self.assertTrue(VisitPlanChange.objects.filter(
            facility_user=self.facility_user, target_date=self.today,
            change_category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE, is_active=True,
        ).exists())

    def test_t19_2_17_two_initial_confirms_from_same_state_commit_once(self):
        from types import SimpleNamespace
        from core.services.bath_plans import BathPlanError, save_day_plan
        token, payload_a = self._token_and_payload(self.slots[0].pk)
        _token, payload_b = self._token_and_payload(self.slots[1].pk)
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def submit(payload):
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                save_day_plan(request, target_date=self.today, posted_rows=payload, state_token=token)
                result = "saved"
            except BathPlanError:
                result = "rejected"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock:
                outcomes.append(result)

        threads = [threading.Thread(target=submit, args=(payload,)) for payload in (payload_a, payload_b)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(sorted(outcomes), ["rejected", "saved"], outcomes)
        self.assertEqual(BathPlan.objects.filter(target_date=self.today).count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.10").count(), 1)

    def test_t19_2_20_concurrent_plan_save_and_emergency_close_preserve_consistent_state(self):
        from types import SimpleNamespace
        from core.services.bath_plans import BathPlanError, save_day_plan
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        token, payload = self._token_and_payload(self.slots[0].pk)
        closure_expected = _calendar_closure_expected(self.today)
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def save_plan():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                save_day_plan(request, target_date=self.today, posted_rows=payload, state_token=token)
                result = "saved"
            except BathPlanError:
                result = "plan_rejected"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(result)

        def close_day():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                change_calendar_exception(request, action="emergency_close", target_date=self.today,
                                          nonce=uuid4().hex, reason="競合検証", confirm_change=True, before_open=True,
                                          expected=closure_expected)
                result = "closed"
            except FacilityCalendarError as exc:
                result = f"closure_rejected:{exc}"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(result)

        threads = [threading.Thread(target=save_plan), threading.Thread(target=close_day)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(any(result.startswith("unexpected:") for result in outcomes), outcomes)
        if "closed" in outcomes:
            self.assertEqual(FacilityCalendar.objects.get(target_date=self.today).day_type, "休業日")
            self.assertFalse(BathPlan.objects.filter(target_date=self.today).exists())
            self.assertEqual(OperationHistory.objects.filter(target_entity="No.10", operation_type="削除").count(),
                             OperationHistory.objects.filter(target_entity="No.10", operation_type="登録").count())
        else:
            self.assertTrue(any(result.startswith("closure_rejected:") for result in outcomes), outcomes)
            self.assertFalse(FacilityCalendar.objects.filter(target_date=self.today).exists())
            self.assertEqual(BathPlan.objects.filter(target_date=self.today).count(), 1)
            self.assertEqual(OperationHistory.objects.filter(target_entity="No.10", operation_type="登録").count(), 1)
            self.assertFalse(OperationHistory.objects.filter(target_entity="No.10", operation_type="削除").exists())

    def test_t19_2_21_slot_version_change_and_initial_plan_use_one_version_or_reject_stale_view(self):
        from types import SimpleNamespace
        from core.services.bath_plans import BathPlanError, save_day_plan
        from core.services.bath_slots import create_preview_token, confirm_settings
        token, payload = self._token_and_payload(self.slots[0].pk)
        values = {"overall_start": "09:00", "overall_end": "12:00", "break_enabled": False,
                  "break_start": "", "break_end": "", "standard_minutes": 30}
        normalized, _new_slots, preview = create_preview_token(actor_id=self.staff.pk, values=values)
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def save_plan():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                save_day_plan(request, target_date=self.today, posted_rows=payload, state_token=token)
                result = "plan_saved"
            except BathPlanError:
                result = "plan_stale_rejected"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(result)

        def change_version():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                confirm_settings(request, normalized, preview)
                result = "settings_saved"
            except Exception as exc:
                result = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(result)

        threads = [threading.Thread(target=save_plan), threading.Thread(target=change_version)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=25)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertIn("settings_saved", outcomes)
        self.assertFalse(any(result.startswith("unexpected:") for result in outcomes), outcomes)
        plan = BathPlan.objects.filter(target_date=self.today).first()
        if plan:
            self.assertEqual(plan.bath_slot.setting_version_id, self.version)
            self.assertEqual(BathPlan.objects.filter(target_date=self.today).values("bath_slot__setting_version_id").distinct().count(), 1)
        else:
            self.assertIn("plan_stale_rejected", outcomes)

    def _prepare_no18_create(self):
        from core.models import SystemSetting
        plan = BathPlan.objects.create(target_date=self.today, bath_slot=self.slots[0],
                                       facility_user=self.facility_user, assigned_staff=self.staff)
        SystemSetting.objects.create(
            setting_code="BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS", setting_name="入浴特記事項公開初期値",
            setting_category="公開初期値", setting_value="非公開", value_type="選択", is_active=True,
        )
        return plan

    def _run_competing_no18(self, outcomes, result_lock, barrier, label, plan_id):
        from types import SimpleNamespace
        from core.services.bath_records import BathRecordError, create_record
        close_old_connections()
        try:
            request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
            barrier.wait(timeout=10)
            plan = BathPlan.objects.get(pk=plan_id)
            create_record(request, plan_id=plan.pk, implementation_status="未実施",
                          not_performed_reason="本人都合")
            outcome = "no18_saved"
        except BathRecordError:
            outcome = "no18_rejected"
        except Exception as exc:
            outcome = f"unexpected:{type(exc).__name__}:{exc}"
        finally:
            close_old_connections()
        with result_lock:
            outcomes.append((label, outcome))

    def test_t19_3_20_no9_and_no18_race_has_one_consistent_winner(self):
        from types import SimpleNamespace
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        from core.services.bath_records import BathRecordError
        plan = self._prepare_no18_create()
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def no9():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                create_visit_change(request, facility_user_id=self.facility_user.pk, target_date=self.today,
                    category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                    applicant_type=VisitPlanChange.ApplicantType.FAMILY, applicant_name="家族", reason="欠席")
                value = "no9_saved"
            except VisitScheduleOperationError:
                value = "no9_rejected"
            except Exception as exc:
                value = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(("no9", value))

        def no18():
            self._run_competing_no18(outcomes, result_lock, barrier, "no18", plan.pk)

        threads = [threading.Thread(target=no9), threading.Thread(target=no18)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=25)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(any(result.startswith("unexpected:") for _, result in outcomes), outcomes)
        self.assertEqual(sum(result.endswith("saved") for _, result in outcomes), 1, outcomes)
        self.assertFalse(VisitPlanChange.objects.filter(target_date=self.today, is_active=True).exists()
                         and __import__("core.models", fromlist=["BathRecord"]).BathRecord.objects.exists())

    def test_t19_3_23_no9_no_bathing_and_no18_race_leave_consistent_state(self):
        from types import SimpleNamespace
        from core.models import BathRecord
        from core.services.visit_schedule import VisitScheduleOperationError, create_visit_change
        plan = self._prepare_no18_create()
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def no9():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                create_visit_change(
                    request, facility_user_id=self.facility_user.pk, target_date=self.today,
                    category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
                    applicant_type=VisitPlanChange.ApplicantType.FAMILY,
                    applicant_name="家族", reason="入浴希望なし",
                    bathing_preference=VisitPlanChange.BathingPreference.NO,
                )
                value = "no9_saved"
            except VisitScheduleOperationError:
                value = "no9_rejected"
            except Exception as exc:
                value = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock:
                outcomes.append(("no9", value))

        def no18():
            self._run_competing_no18(outcomes, result_lock, barrier, "no18", plan.pk)

        threads = [threading.Thread(target=no9), threading.Thread(target=no18)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=25)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(any(result.startswith("unexpected:") for _, result in outcomes), outcomes)
        self.assertEqual(sum(result.endswith("saved") for _, result in outcomes), 1, outcomes)

        plan.refresh_from_db()
        record = BathRecord.objects.filter(bath_plan=plan).first()
        visit_change = VisitPlanChange.objects.filter(
            facility_user=self.facility_user, target_date=self.today,
            change_category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE, is_active=True,
        ).first()
        if record:
            self.assertEqual(plan.facility_user_id, self.facility_user.pk)
            self.assertIsNone(visit_change)
        else:
            self.assertIsNone(plan.facility_user_id)
            self.assertIsNotNone(visit_change)
            self.assertEqual(visit_change.bathing_preference, VisitPlanChange.BathingPreference.NO)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.9").count(), 1 if visit_change else 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.18").count(), 1 if record else 0)

    def test_t19_3_21_no10_assignment_clear_and_no18_race_leave_consistent_state(self):
        from types import SimpleNamespace
        from core.services.bath_plans import BathPlanError, day_display, issue_day_token, save_day_plan
        plan = self._prepare_no18_create()
        version_id, slots, current, _ = day_display(self.today)
        token = issue_day_token(SimpleNamespace(user=self.staff), self.today, version_id, list(current.values()))
        payload = json.dumps([{"slot_id": slot.pk,
                               "facility_user_id": None,
                               "assigned_staff_id": self.staff.pk if slot.pk == self.slots[0].pk else None}
                              for slot in slots])
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def no10():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                save_day_plan(request, target_date=self.today, posted_rows=payload, state_token=token)
                value = "no10_saved"
            except BathPlanError:
                value = "no10_rejected"
            except Exception as exc:
                value = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(("no10", value))

        threads = [threading.Thread(target=no10), threading.Thread(
            target=self._run_competing_no18, args=(outcomes, result_lock, barrier, "no18", plan.pk))]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=25)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(any(result.startswith("unexpected:") for _, result in outcomes), outcomes)
        self.assertEqual(sum(result.endswith("saved") for _, result in outcomes), 1, outcomes)
        plan.refresh_from_db()
        record = __import__("core.models", fromlist=["BathRecord"]).BathRecord.objects.filter(bath_plan=plan).first()
        self.assertTrue((record and plan.facility_user_id == self.facility_user.pk)
                        or (record is None and plan.facility_user_id is None))

    def test_t19_3_22_no31_emergency_close_and_no18_race_have_one_consistent_winner(self):
        from types import SimpleNamespace
        from core.services.facility_calendar import FacilityCalendarError, change_calendar_exception
        plan = self._prepare_no18_create()
        barrier = threading.Barrier(2)
        outcomes, result_lock = [], threading.Lock()

        def close_day():
            close_old_connections()
            try:
                request = SimpleNamespace(user=SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=10)
                change_calendar_exception(request, action="emergency_close", target_date=self.today,
                    nonce=uuid4().hex, reason="緊急休業", confirm_change=True, before_open=True,
                    expected=_calendar_closure_expected(self.today))
                value = "no31_saved"
            except FacilityCalendarError:
                value = "no31_rejected"
            except Exception as exc:
                value = f"unexpected:{type(exc).__name__}:{exc}"
            finally:
                close_old_connections()
            with result_lock: outcomes.append(("no31", value))

        threads = [threading.Thread(target=close_day), threading.Thread(
            target=self._run_competing_no18, args=(outcomes, result_lock, barrier, "no18", plan.pk))]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=25)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(any(result.startswith("unexpected:") for _, result in outcomes), outcomes)
        self.assertEqual(sum(result.endswith("saved") for _, result in outcomes), 1, outcomes)
        closed = FacilityCalendar.objects.filter(target_date=self.today, day_type="休業日").exists()
        record_exists = __import__("core.models", fromlist=["BathRecord"]).BathRecord.objects.exists()
        self.assertFalse(closed and record_exists)


class HolidayDataModelTests(TestCase):
    """21-1 checks for the No.39/40 physical storage model."""

    def test_t01_schema_has_two_tables_and_nine_approved_fields(self):
        self.assertEqual(HolidayYear._meta.db_table, "core_holidayyear")
        self.assertEqual(HolidayDetail._meta.db_table, "core_holidaydetail")
        self.assertEqual(len(HolidayYear._meta.local_fields), 5)
        self.assertEqual(len(HolidayDetail._meta.local_fields), 4)
        self.assertEqual(HolidayDetail._meta.get_field("holiday_year").remote_field.on_delete, models.PROTECT)
        self.assertTrue(HolidayDetail._meta.get_field("holiday_year").null is False)

    def test_t02_year_defaults_to_unconfirmed_with_optional_metadata_empty(self):
        record = HolidayYear.objects.create(target_year=2026)
        self.assertEqual(record.confirmation_status, HolidayYear.ConfirmationStatus.UNCONFIRMED)
        self.assertIsNone(record.last_confirmed_at)
        self.assertIsNone(record.import_source)

    def test_t03_database_rejects_duplicate_year(self):
        HolidayYear.objects.create(target_year=2026)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HolidayYear.objects.bulk_create([HolidayYear(target_year=2026)])

    def test_t04_state_source_and_year_range_are_validated_in_model_and_database(self):
        from django.core.exceptions import ValidationError

        for values in (
            {"confirmation_status": "失敗"},
            {"import_source": "手入力"},
            {"target_year": 0},
            {"target_year": 10000},
        ):
            with self.subTest(values=values):
                data = {"target_year": 2026, **values}
                with self.assertRaises(ValidationError):
                    HolidayYear(**data).save()

        invalid_rows = (
            HolidayYear(target_year=2026, confirmation_status="失敗"),
            HolidayYear(target_year=2027, import_source="手入力"),
            HolidayYear(target_year=0),
            HolidayYear(target_year=10000),
        )
        for row in invalid_rows:
            with self.subTest(database_row=row.target_year, state=row.confirmation_status, source=row.import_source):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        HolidayYear.objects.bulk_create([row])

    def test_t05_valid_parent_and_detail_are_retrievable_through_read_service(self):
        from core.services.holiday_data import get_holiday_for_date, get_holiday_year_data

        missing = get_holiday_year_data(2026)
        self.assertIsNone(missing.year_record)
        self.assertEqual(missing.confirmation_status, HolidayYear.ConfirmationStatus.UNCONFIRMED)
        self.assertEqual(missing.details, ())
        self.assertFalse(HolidayYear.objects.exists(), "lookup must not create a year record")

        year = HolidayYear.objects.create(target_year=2026)
        detail = HolidayDetail.objects.create(
            holiday_year=year,
            target_date=date(2026, 1, 1),
            holiday_name="元日",
        )
        result = get_holiday_year_data(2026)
        self.assertEqual(result.year_record, year)
        self.assertEqual(result.details, (detail,))
        self.assertEqual(get_holiday_for_date(date(2026, 1, 1)), detail)
        self.assertIsNone(get_holiday_for_date(date(2026, 1, 2)))

    def test_t06_database_rejects_duplicate_target_date_across_years(self):
        from django.core.exceptions import ValidationError

        first_year = HolidayYear.objects.create(target_year=2026)
        second_year = HolidayYear.objects.create(target_year=2027)
        HolidayDetail.objects.create(
            holiday_year=first_year,
            target_date=date(2026, 1, 1),
            holiday_name="元日",
        )
        with self.assertRaises(ValidationError):
            HolidayDetail(
                holiday_year=first_year,
                target_date=date(2026, 1, 1),
                holiday_name="重複",
            ).save()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HolidayDetail.objects.bulk_create([
                    HolidayDetail(
                        holiday_year=second_year,
                        target_date=date(2026, 1, 1),
                        holiday_name="重複",
                    )
                ])

    def test_t07_model_save_rejects_date_outside_parent_year(self):
        from django.core.exceptions import ValidationError

        year = HolidayYear.objects.create(target_year=2026)
        with self.assertRaises(ValidationError):
            HolidayDetail(
                holiday_year=year,
                target_date=date(2027, 1, 1),
                holiday_name="年不一致",
            ).save()

    def test_t08_required_values_name_length_and_database_whitespace_check(self):
        from django.core.exceptions import ValidationError

        year = HolidayYear.objects.create(target_year=2026)
        for values in (
            {"target_date": date(2026, 1, 1), "holiday_name": "元日"},
            {"holiday_year": year, "holiday_name": "元日"},
            {"holiday_year": year, "target_date": date(2026, 1, 1)},
            {"holiday_year": year, "target_date": date(2026, 1, 1), "holiday_name": ""},
            {"holiday_year": year, "target_date": date(2026, 1, 1), "holiday_name": " \t　 "},
            {"holiday_year": year, "target_date": date(2026, 1, 1), "holiday_name": "祝" * 101},
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValidationError):
                    HolidayDetail(**values).save()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HolidayDetail.objects.bulk_create([
                    HolidayDetail(
                        holiday_year=year,
                        target_date=date(2026, 1, 1),
                        holiday_name="  \t　 ",
                    )
                ])

    def test_t09_parent_delete_is_protected_while_detail_exists(self):
        year = HolidayYear.objects.create(target_year=2026)
        HolidayDetail.objects.create(
            holiday_year=year,
            target_date=date(2026, 1, 1),
            holiday_name="元日",
        )
        with self.assertRaises(ProtectedError):
            year.delete()
        self.assertTrue(HolidayYear.objects.filter(pk=year.pk).exists())

    def test_t10_registered_target_year_cannot_be_changed(self):
        from django.core.exceptions import ValidationError

        year = HolidayYear.objects.create(target_year=2026)
        year.target_year = 2027
        with self.assertRaises(ValidationError):
            year.save()
        year.refresh_from_db()
        self.assertEqual(year.target_year, 2026)


class HolidayImportParserTests(SimpleTestCase):
    @staticmethod
    def csv_bytes(*rows):
        output = StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(("国民の祝日・休日月日", "国民の祝日・休日名称"))
        writer.writerows(rows)
        return output.getvalue().encode("cp932")

    def test_official_cp932_csv_is_parsed_without_normalizing_values(self):
        from core.services.holiday_import import parse_official_csv
        parsed = parse_official_csv(self.csv_bytes(("2026/11/23", "勤労感謝の日"), ("2027/1/1", "元日")))
        self.assertEqual([(row.target_date, row.holiday_name) for row in parsed], [
            (date(2026, 11, 23), "勤労感謝の日"), (date(2027, 1, 1), "元日"),
        ])

    def test_invalid_dates_names_duplicates_and_headers_are_rejected(self):
        from core.services.holiday_import import HolidayImportError, parse_official_csv
        bad = (
            self.csv_bytes(("2026/2/30", "休日")),
            self.csv_bytes(("2026/11/23", "  \t　 ")),
            self.csv_bytes(("2026/11/23", "祝" * 101)),
            self.csv_bytes(("2026/11/23", "休日"), ("2026/11/23", "別の休日")),
            "日付,名称\r\n2026/11/23,休日\r\n".encode("cp932"),
            self.csv_bytes(("2026-11-23", "休日")),
        )
        for payload in bad:
            with self.subTest(payload=payload[:32]), self.assertRaises(HolidayImportError):
                parse_official_csv(payload)


class HolidayImportServiceTests(TestCase):
    as_of = date(2026, 11, 12)

    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="祝日取込管理テスト",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.admin = SystemUser.objects.create_user(
            login_identifier="PA-HOLIDAY00001",
            password="Holiday-Import-Test-Password-1",
            permission_role=cls.role,
            full_name="祝日取込管理者",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=cls.role,
            business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )

    def setUp(self):
        self.request = SimpleNamespace(user=self.admin)

    @staticmethod
    def csv_bytes(*rows):
        output = StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(("国民の祝日・休日月日", "国民の祝日・休日名称"))
        writer.writerows(rows)
        return output.getvalue().encode("cp932")

    def create_no38(self):
        return FacilityOperationVersion.objects.create(
            effective_date=self.as_of,
            sunday=FacilityOperationVersion.DayValue.OPEN,
            monday=FacilityOperationVersion.DayValue.OPEN,
            tuesday=FacilityOperationVersion.DayValue.OPEN,
            wednesday=FacilityOperationVersion.DayValue.OPEN,
            thursday=FacilityOperationVersion.DayValue.OPEN,
            friday=FacilityOperationVersion.DayValue.OPEN,
            saturday=FacilityOperationVersion.DayValue.OPEN,
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
        )

    def create_year(self, year, *, status=HolidayYear.ConfirmationStatus.UNCONFIRMED, source=None):
        return HolidayYear.objects.create(target_year=year, confirmation_status=status, import_source=source)

    def create_detail(self, year, day, name):
        return HolidayDetail.objects.create(holiday_year=year, target_date=day, holiday_name=name)

    def test_initial_import_saves_only_today_forward_for_public_years(self):
        from core.services.holiday_import import run_initial_official_import
        self.create_no38()
        payload = self.csv_bytes(
            ("2026/11/11", "過去日"), ("2026/11/12", "当日"),
            ("2026/11/23", "勤労感謝の日"), ("2027/1/1", "元日"),
        )
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", return_value=payload),
        ):
            result = run_initial_official_import(self.request)
        self.assertEqual(result["years"], 2)
        self.assertEqual(
            list(HolidayDetail.objects.order_by("target_date").values_list("target_date", "holiday_name")),
            [(date(2026, 11, 12), "当日"), (date(2026, 11, 23), "勤労感謝の日"), (date(2027, 1, 1), "元日")],
        )
        self.assertEqual(set(HolidayYear.objects.values_list("target_year", flat=True)), {2026, 2027})
        self.assertEqual(HolidayYear.objects.filter(confirmation_status="確認済み", import_source="内閣府公式祝日CSV").count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.39").count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.40").count(), 3)
        self.assertTrue(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).exists())

    def test_initial_registration_page_keeps_no38_when_automatic_download_fails(self):
        from core.services.holiday_import import HolidayImportError
        manual_year = self.create_year(2026, source=HolidayYear.ImportSource.MANUAL_SUPPLEMENT)
        manual_detail = self.create_detail(manual_year, date(2026, 11, 23), "手動補完")
        self.client.force_login(self.admin)
        payload = {
            "effective_date": self.as_of.isoformat(),
            "sunday": "営業", "monday": "営業", "tuesday": "営業", "wednesday": "営業",
            "thursday": "営業", "friday": "営業", "saturday": "営業",
            "holiday_policy": "原則休業", "confirm": "on",
        }
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", side_effect=HolidayImportError("通信失敗")),
        ):
            response = self.client.post("/staff/settings/facility-operation/", payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FacilityOperationVersion.objects.count(), 1)
        self.assertEqual(HolidayYear.objects.count(), 1)
        self.assertEqual(HolidayDetail.objects.get(pk=manual_detail.pk).holiday_name, "手動補完")
        self.assertTrue(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).exists())
        self.assertContains(self.client.get("/staff/settings/facility-operation/"), "No.38登録は維持")

    def test_existing_settings_url_handles_preview_and_explicit_confirm(self):
        self.create_no38()
        self.create_year(2026)
        payload = self.csv_bytes(("2026/11/13", "祝日"))
        self.client.force_login(self.admin)
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", return_value=payload),
        ):
            preview = self.client.post(
                "/staff/settings/facility-operation/", {"holiday_action": "preview"}
            )
            self.assertEqual(preview.status_code, 200)
            self.assertContains(preview, "公式データとの差分")
            self.assertContains(preview, "2026-11-13")
            self.assertContains(preview, "name=\"confirm_import\"")
            token = self.client.session["holiday_import_preview_token"]
            response = self.client.post("/staff/settings/facility-operation/", {
                "holiday_action": "confirm", "preview_token": token, "confirm_import": "yes",
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(HolidayDetail.objects.get().holiday_name, "祝日")
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.40").exists())

    def test_reimport_preview_and_confirm_apply_future_diff_only_and_warn_for_no31_and_plans(self):
        from core.services.holiday_import import confirm_reimport, prepare_reimport_preview
        self.create_no38()
        year_2026 = self.create_year(2026, status=HolidayYear.ConfirmationStatus.CONFIRMED,
                                     source=HolidayYear.ImportSource.OFFICIAL_CSV)
        year_2027 = self.create_year(2027, status=HolidayYear.ConfirmationStatus.CONFIRMED,
                                     source=HolidayYear.ImportSource.OFFICIAL_CSV)
        self.create_detail(year_2026, date(2026, 11, 11), "昨日旧名称")
        self.create_detail(year_2026, date(2026, 11, 12), "当日旧名称")
        self.create_detail(year_2026, date(2026, 11, 13), "明日旧名称")
        self.create_detail(year_2026, date(2026, 11, 15), "削除予定")
        self.create_detail(year_2027, date(2027, 1, 1), "元日")
        self.create_detail(year_2027, date(2027, 1, 2), "削除予定2")
        FacilityCalendar.objects.create(
            target_date=date(2026, 11, 13), day_type=FacilityCalendar.DayType.CLOSED,
            name_reason="既存の休業例外",
        )
        facility_user = FacilityUser.objects.create(
            full_name="祝日影響確認対象", name_kana="シュクジツエイキョウカクニンタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=self.as_of,
        )
        VisitPlanChange.objects.create(
            facility_user=facility_user, target_date=date(2026, 11, 13),
            change_category=VisitPlanChange.ChangeCategory.CONTENT_CHANGE,
            bathing_preference=VisitPlanChange.BathingPreference.YES,
            applicant_type=VisitPlanChange.ApplicantType.FACILITY_CORRECTION,
            reason="影響警告テスト",
        )
        payload = self.csv_bytes(
            ("2026/11/11", "過去CSV名称"), ("2026/11/12", "当日CSV名称"),
            ("2026/11/13", "明日新名称"), ("2026/11/14", "新規"), ("2027/1/1", "元日"),
        )
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", return_value=payload),
        ):
            plan, token = prepare_reimport_preview(self.request)
            self.assertEqual(plan.counts, {"追加": 1, "変更": 1, "削除": 2})
            self.assertEqual([item["date"] for item in plan.no31_warnings], ["2026-11-13"])
            self.assertEqual(plan.schedule_warnings, ({"date": "2026-11-13", "visit_plan": True, "bath_plan": False},))
            result = confirm_reimport(self.request, token)
        self.assertEqual(result["changes"], {"追加": 1, "変更": 1, "削除": 2})
        details = {row.target_date: row.holiday_name for row in HolidayDetail.objects.all()}
        self.assertEqual(details[date(2026, 11, 11)], "昨日旧名称")
        self.assertEqual(details[date(2026, 11, 12)], "当日旧名称")
        self.assertEqual(details[date(2026, 11, 13)], "明日新名称")
        self.assertEqual(details[date(2026, 11, 14)], "新規")
        self.assertNotIn(date(2026, 11, 15), details)
        self.assertNotIn(date(2027, 1, 2), details)
        self.assertTrue(FacilityCalendar.objects.filter(target_date=date(2026, 11, 13)).exists())
        self.assertTrue(VisitPlanChange.objects.filter(target_date=date(2026, 11, 13), is_active=True).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.40").count(), 4)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.39").count(), 2)
        self.assertEqual(SystemLog.objects.filter(log_level=SystemLog.LogLevel.INFO).count(), 2)

    def test_confirmation_rejects_changed_database_snapshot_without_applying_import(self):
        from core.services.holiday_import import HolidayImportError, confirm_reimport, prepare_reimport_preview
        self.create_no38()
        year = self.create_year(2026, status=HolidayYear.ConfirmationStatus.CONFIRMED)
        detail = self.create_detail(year, date(2026, 11, 13), "旧名称")
        payload = self.csv_bytes(("2026/11/13", "新名称"))
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", return_value=payload),
        ):
            _plan, token = prepare_reimport_preview(self.request)
            HolidayDetail.objects.filter(pk=detail.pk).update(holiday_name="同時変更")
            with self.assertRaises(HolidayImportError):
                confirm_reimport(self.request, token)
        self.assertEqual(HolidayDetail.objects.get(pk=detail.pk).holiday_name, "同時変更")
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.40").exists())
        self.assertTrue(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).exists())

    def test_confirmation_rejects_official_csv_changed_after_preview(self):
        from core.services.holiday_import import HolidayImportError, confirm_reimport, prepare_reimport_preview
        self.create_no38()
        self.create_year(2026)
        first = self.csv_bytes(("2026/11/13", "祝日A"))
        second = self.csv_bytes(("2026/11/13", "祝日B"))
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", side_effect=(first, second)),
        ):
            _plan, token = prepare_reimport_preview(self.request)
            with self.assertRaises(HolidayImportError):
                confirm_reimport(self.request, token)
        self.assertEqual(HolidayDetail.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.40").count(), 0)

    def test_non_admin_cannot_fetch_preview(self):
        from core.services.holiday_import import HolidayImportError, prepare_reimport_preview
        self.create_no38()
        role = PermissionRole.objects.create(
            role_name="祝日取込閲覧のみ", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        limited = SystemUser.objects.create_user(
            login_identifier="PA-HOLIDAY00002", password="Holiday-View-Test-Password-1",
            permission_role=role, full_name="閲覧職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=role, business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        with patch("core.services.holiday_import.fetch_official_csv") as fetch:
            with self.assertRaises(HolidayImportError):
                prepare_reimport_preview(SimpleNamespace(user=limited))
        fetch.assert_not_called()
        self.client.force_login(limited)
        self.assertEqual(self.client.post("/staff/settings/facility-operation/", {"holiday_action": "preview"}).status_code, 403)

    def test_audit_failure_rolls_back_every_holiday_change_and_logs_failure(self):
        from core.services.holiday_import import HolidayImportError, run_initial_official_import
        self.create_no38()
        payload = self.csv_bytes(("2026/11/13", "祝日A"), ("2027/1/1", "元日"))
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", return_value=payload),
            patch("core.services.holiday_import.OperationHistory.objects.create", side_effect=RuntimeError("audit unavailable")),
        ):
            with self.assertRaises(HolidayImportError):
                run_initial_official_import(self.request)
        self.assertEqual(HolidayYear.objects.count(), 0)
        self.assertEqual(HolidayDetail.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertTrue(SystemLog.objects.filter(log_level=SystemLog.LogLevel.ERROR).exists())

    def test_initial_import_rejects_malformed_csv_without_mutating_holiday_rows(self):
        from core.services.holiday_import import HolidayImportError, run_initial_official_import
        self.create_no38()
        payload = self.csv_bytes(("2026/2/30", "存在しない日"))
        with (
            patch("core.services.holiday_import.timezone.localdate", return_value=self.as_of),
            patch("core.services.holiday_import.fetch_official_csv", return_value=payload),
        ):
            with self.assertRaises(HolidayImportError):
                run_initial_official_import(self.request)
        self.assertEqual(HolidayYear.objects.count(), 0)
        self.assertEqual(HolidayDetail.objects.count(), 0)
        self.assertEqual(FacilityOperationVersion.objects.count(), 1)

    def test_tampered_confirmation_state_is_rejected(self):
        from core.services.holiday_import import HolidayImportError, confirm_reimport
        with self.assertRaises(HolidayImportError):
            confirm_reimport(self.request, "tampered")


class FacilityDayIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="21-3施設設定管理", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.admin = SystemUser.objects.create_user(
            login_identifier="PA-OP21THREE000", password="Operation-21-3-Test-Password-1",
            permission_role=cls.role, full_name="21-3管理者", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=cls.role, business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )
        for code in ("VISIT_CHANGE", "BATH_PLAN", "CALENDAR_EXCEPTION"):
            FunctionPermission.objects.create(
                permission_role=cls.role, business_function=code,
                view_permission=FunctionPermission.PermissionValue.ALLOW,
                create_permission=FunctionPermission.PermissionValue.ALLOW,
                edit_permission=FunctionPermission.PermissionValue.ALLOW,
                delete_permission=FunctionPermission.PermissionValue.ALLOW,
                confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
                manage_permission=FunctionPermission.PermissionValue.ALLOW,
            )

    def setUp(self):
        self.today = django_timezone.localdate()
        self.request = SimpleNamespace(user=self.admin)
        self.client.force_login(self.admin)
        self.initial = self.create_operation(self.today - timedelta(days=30))

    @staticmethod
    def create_operation(effective_date, *, weekday="営業", policy="原則営業"):
        return FacilityOperationVersion.objects.create(
            effective_date=effective_date,
            sunday=weekday, monday=weekday, tuesday=weekday, wednesday=weekday,
            thursday=weekday, friday=weekday, saturday=weekday, holiday_policy=policy,
        )

    def change_values(self, action, *, effective_date=None, version_id=None, weekday="休業", policy="原則休業"):
        from core.services.facility_operations import OPERATION_FIELDS
        return {
            "effective_date": effective_date,
            "version_id": version_id,
            "reason": "承認済み訂正理由" if action == "correct_today" else "",
            "holiday_policy": policy,
            **{field: weekday for field in OPERATION_FIELDS},
        }

    def preview_and_confirm(self, action, values):
        from core.services.facility_operations import confirm_operation_change, preview_operation_change
        plan, token = preview_operation_change(self.request, action, values)
        self.assertFalse(plan["blockers"])
        return plan, confirm_operation_change(self.request, token)

    def test_confirmed_holiday_policy_never_opens_basic_closed_weekday(self):
        from core.services.facility_operations import evaluate_facility_opening
        target = date(2026, 11, 23)  # Monday
        year = HolidayYear.objects.create(
            target_year=2026, confirmation_status=HolidayYear.ConfirmationStatus.CONFIRMED,
            import_source=HolidayYear.ImportSource.OFFICIAL_CSV,
        )
        HolidayDetail.objects.create(holiday_year=year, target_date=target, holiday_name="祝日テスト")
        version = self.create_operation(target - timedelta(days=30), weekday="休業", policy="原則営業")
        decision = evaluate_facility_opening(target, operation_version=version, include_calendar=False)
        self.assertFalse(decision.operating)
        self.assertEqual(decision.holiday_name, "祝日テスト")
        self.assertFalse(decision.holiday_unconfirmed)

    def test_unconfirmed_year_uses_provisional_weekday_and_marks_unconfirmed(self):
        from core.services.facility_operations import evaluate_facility_opening
        target = date(2026, 11, 23)
        year = HolidayYear.objects.create(target_year=2026, confirmation_status=HolidayYear.ConfirmationStatus.UNCONFIRMED)
        HolidayDetail.objects.create(holiday_year=year, target_date=target, holiday_name="未確認補完")
        version = self.create_operation(target - timedelta(days=30), weekday="営業", policy="原則休業")
        decision = evaluate_facility_opening(target, operation_version=version, include_calendar=False)
        self.assertTrue(decision.operating)
        self.assertTrue(decision.holiday_unconfirmed)
        self.assertEqual(decision.holiday_name, "")

    def test_no31_exception_overrides_holiday_and_policy(self):
        from core.services.facility_operations import evaluate_facility_opening
        target = date(2026, 11, 23)
        year = HolidayYear.objects.create(target_year=2026, confirmation_status=HolidayYear.ConfirmationStatus.CONFIRMED)
        HolidayDetail.objects.create(holiday_year=year, target_date=target, holiday_name="祝日テスト")
        self.create_operation(target - timedelta(days=30), weekday="休業", policy="原則休業")
        exception = FacilityCalendar.objects.create(target_date=target, day_type=FacilityCalendar.DayType.EXTRA_OPEN)
        decision = evaluate_facility_opening(target)
        self.assertTrue(decision.operating)
        self.assertEqual(decision.calendar_exception.pk, exception.pk)
        self.assertEqual(decision.reason, "施設カレンダー例外")

    def test_no38_effective_start_is_a_hard_boundary(self):
        from core.services.facility_operations import evaluate_facility_opening
        decision = evaluate_facility_opening(self.today - timedelta(days=31))
        self.assertFalse(decision.in_scope)
        self.assertIsNone(decision.operating)

    def test_no31_baseline_uses_confirmed_holiday_state(self):
        from core.services.facility_calendar import _baseline_open
        target = date(2026, 11, 23)
        year = HolidayYear.objects.create(target_year=2026, confirmation_status=HolidayYear.ConfirmationStatus.CONFIRMED)
        HolidayDetail.objects.create(holiday_year=year, target_date=target, holiday_name="祝日テスト")
        self.create_operation(target - timedelta(days=20), weekday="営業", policy="原則休業")
        self.assertFalse(_baseline_open(target))

    def test_operation_create_and_future_edit_preserve_audit_and_version_identity(self):
        from core.services.facility_operations import OPERATION_FIELDS
        first = self.today + timedelta(days=10)
        create_values = self.change_values("create", effective_date=first, weekday="営業", policy="原則休業")
        _plan, created = self.preview_and_confirm("create", create_values)
        future = FacilityOperationVersion.objects.get(pk=created["version_id"])
        self.assertEqual(future.effective_date, first)
        self.assertEqual(future.holiday_policy, "原則休業")
        edit_values = self.change_values("edit_future", version_id=future.pk, weekday="休業", policy="原則営業")
        _plan, edited = self.preview_and_confirm("edit_future", edit_values)
        future.refresh_from_db()
        self.assertEqual(edited["version_id"], future.pk)
        self.assertEqual(future.monday, "休業")
        self.assertEqual(future.holiday_policy, "原則営業")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.38").count(), 2)
        self.assertEqual(len(OPERATION_FIELDS), 7)

    def test_future_retract_and_effective_date_change_keep_history(self):
        from core.services.facility_operations import OPERATION_FIELDS
        future = self.create_operation(self.today + timedelta(days=10))
        move_values = self.change_values("change_future_date", version_id=future.pk,
                                         effective_date=self.today + timedelta(days=15))
        _plan, moved = self.preview_and_confirm("change_future_date", move_values)
        future.refresh_from_db()
        replacement = FacilityOperationVersion.objects.get(pk=moved["version_id"])
        self.assertEqual(future.version_status, FacilityOperationVersion.VersionStatus.RETRACTED)
        self.assertEqual(replacement.effective_date, self.today + timedelta(days=15))
        retract_values = self.change_values("retract_future", version_id=replacement.pk)
        self.preview_and_confirm("retract_future", retract_values)
        replacement.refresh_from_db()
        self.assertEqual(replacement.version_status, FacilityOperationVersion.VersionStatus.RETRACTED)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.38").count(), 3)

    def test_today_correction_blocked_by_closed_no31_and_keeps_old_version(self):
        from core.services.facility_operations import FacilityOperationError, OPERATION_FIELDS, preview_operation_change
        FacilityOperationVersion.objects.filter(pk=self.initial.pk).update(effective_date=self.today)
        self.initial.refresh_from_db()
        FacilityCalendar.objects.create(target_date=self.today, day_type=FacilityCalendar.DayType.CLOSED)
        values = self.change_values("correct_today", effective_date=self.today, weekday="営業", policy="原則営業")
        plan, _token = preview_operation_change(self.request, "correct_today", values)
        self.assertTrue(any("No.31" in reason for reason in plan["blockers"]))
        with self.assertRaises(FacilityOperationError):
            from core.services.facility_operations import confirm_operation_change
            confirm_operation_change(self.request, _token)
        self.initial.refresh_from_db()
        self.assertEqual(self.initial.version_status, FacilityOperationVersion.VersionStatus.REGISTERED)
        self.assertEqual(FacilityOperationVersion.objects.count(), 1)
        self.assertEqual(len(OPERATION_FIELDS), 7)

    def test_today_correction_does_not_treat_no9_alone_as_a_blocker(self):
        from core.services.facility_operations import preview_operation_change
        user = FacilityUser.objects.create(
            full_name="No9判定", name_kana="ナイン", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today,
        )
        VisitPlanChange.objects.create(
            facility_user=user, target_date=self.today, change_category=VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
            applicant_type="本人", applicant_name="本人", reason="テスト", is_active=True,
        )
        FacilityOperationVersion.objects.filter(pk=self.initial.pk).update(effective_date=self.today)
        values = self.change_values("correct_today", effective_date=self.today, weekday="営業", policy="原則営業")
        plan, _token = preview_operation_change(self.request, "correct_today", values)
        self.assertEqual(plan["blockers"], [])

    def test_today_correction_rejects_no16_record(self):
        from core.services.facility_operations import preview_operation_change
        user = FacilityUser.objects.create(
            full_name="健康記録利用者", name_kana="ケンコウ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=3),
        )
        HealthRecord.objects.create(facility_user=user, target_date=self.today)
        FacilityOperationVersion.objects.filter(pk=self.initial.pk).update(effective_date=self.today)
        values = self.change_values("correct_today", effective_date=self.today, weekday="営業", policy="原則営業")
        plan, _token = preview_operation_change(self.request, "correct_today", values)
        self.assertIn("当日のNo.16健康記録が存在します。", plan["blockers"])

    def test_today_correction_rejects_no10_and_tagged_same_day_photo(self):
        from datetime import time
        from core.services.facility_operations import preview_operation_change
        user = FacilityUser.objects.create(
            full_name="予定・写真利用者", name_kana="ヨテイシャシン", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=3),
        )
        slot = BathSlot.objects.create(slot_number=1, start_time=time(9, 0), end_time=time(9, 30), slot_type="午前")
        BathPlan.objects.create(target_date=self.today, bath_slot=slot, facility_user=user)
        photo = Photo.objects.create(
            recorder=self.admin, photo_category=Photo.Category.GENERAL, file_reference="photos/test.jpg",
            captured_at=django_timezone.now(),
        )
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=user)
        FacilityOperationVersion.objects.filter(pk=self.initial.pk).update(effective_date=self.today)
        values = self.change_values("correct_today", effective_date=self.today, weekday="営業", policy="原則営業")
        plan, _token = preview_operation_change(self.request, "correct_today", values)
        self.assertIn("当日のNo.10日別入浴予定が存在します。", plan["blockers"])
        self.assertIn("当日撮影のNo.24写真にNo.25利用者タグがあります。", plan["blockers"])

    def test_today_correction_checks_no17_through_no23_records(self):
        from unittest.mock import patch
        from core.services.facility_operations import _correct_today_blockers
        cases = (
            (HealthMeasurementRecord, "当日のNo.17健康測定記録が存在します。"),
            (BathRecord, "当日のNo.18入浴記録が存在します。"),
            (MealRecord, "当日のNo.19食事記録が存在します。"),
            (WaterRecord, "当日のNo.20水分記録が存在します。"),
            (ActivityRecord, "当日のNo.21活動記録が存在します。"),
            (ActivityObservationRecord, "当日のNo.22活動観察記録が存在します。"),
            (OtherRecord, "当日のNo.23その他記録が存在します。"),
        )
        values = self.change_values("correct_today", effective_date=self.today, weekday="営業", policy="原則営業")
        for model, expected in cases:
            with self.subTest(entity=model.__name__), patch.object(model.objects, "filter") as mocked_filter:
                mocked_filter.return_value.exists.return_value = True
                self.assertIn(expected, _correct_today_blockers(values))

    def test_a3_visit_and_bath_views_use_confirmed_holiday_decision(self):
        from core.services.facility_operations import WEEKLY_FIELDS
        target = date(2026, 11, 23)
        self.initial.holiday_policy = FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED
        self.initial.save(update_fields=("holiday_policy",))
        user = FacilityUser.objects.create(
            full_name="祝日判定利用者", name_kana="シュクジツ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=target - timedelta(days=30),
        )
        WeeklyPlanVersion.objects.create(
            facility_user=user, effective_date=target - timedelta(days=30),
            **{field: "○" for field in WEEKLY_FIELDS},
        )
        year = HolidayYear.objects.create(
            target_year=target.year, confirmation_status=HolidayYear.ConfirmationStatus.CONFIRMED,
        )
        HolidayDetail.objects.create(holiday_year=year, target_date=target, holiday_name="祝日連携確認")
        calendar_target = target + timedelta(days=1)
        HolidayDetail.objects.create(holiday_year=year, target_date=calendar_target, holiday_name="カレンダー祝日表示")
        FacilityCalendar.objects.create(target_date=calendar_target, day_type=FacilityCalendar.DayType.CLOSED)
        visit = self.client.get("/staff/visit-schedule/", {"date": target.isoformat()})
        bath = self.client.get("/staff/bath-plans/day/", {"date": target.isoformat()})
        calendar = self.client.get("/staff/calendar-exceptions/", {
            "from": calendar_target.isoformat(), "to": calendar_target.isoformat(),
        })
        self.assertEqual(visit.status_code, 200)
        self.assertEqual(bath.status_code, 200)
        self.assertEqual(calendar.status_code, 200)
        self.assertFalse(visit.context["holiday_unconfirmed"])
        self.assertContains(visit, "祝日連携確認")
        self.assertContains(bath, "祝日連携確認")
        self.assertContains(calendar, "カレンダー祝日表示")

    def test_no38_preview_reports_no31_and_schedule_impact_without_mutating_them(self):
        from core.services.facility_operations import preview_operation_change
        target = self.today + timedelta(days=10)
        user = FacilityUser.objects.create(
            full_name="影響確認利用者", name_kana="エイキョウ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=30),
        )
        VisitPlanChange.objects.create(
            facility_user=user, target_date=target, change_category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            bathing_preference=VisitPlanChange.BathingPreference.YES, applicant_type="本人",
            applicant_name="本人", reason="予定", is_active=True,
        )
        exception = FacilityCalendar.objects.create(target_date=target, day_type=FacilityCalendar.DayType.CLOSED)
        values = self.change_values("create", effective_date=target, weekday="休業", policy="原則休業")
        plan, _token = preview_operation_change(self.request, "create", values)
        self.assertEqual(plan["no31_warnings"][0]["date"], target.isoformat())
        self.assertEqual(plan["schedule_warnings"][0]["date"], target.isoformat())
        self.assertTrue(plan["schedule_warnings"][0]["visit"])
        self.assertTrue(FacilityCalendar.objects.filter(pk=exception.pk).exists())
        self.assertTrue(VisitPlanChange.objects.filter(target_date=target, is_active=True).exists())

    def test_stale_no38_preview_is_rejected_before_save(self):
        from core.services.facility_operations import FacilityOperationError, confirm_operation_change, preview_operation_change
        values = self.change_values("create", effective_date=self.today + timedelta(days=12))
        _plan, token = preview_operation_change(self.request, "create", values)
        self.initial.monday = FacilityOperationVersion.DayValue.CLOSED
        self.initial.save(update_fields=("monday",))
        with self.assertRaises(FacilityOperationError):
            confirm_operation_change(self.request, token)
        self.assertEqual(FacilityOperationVersion.objects.count(), 1)

    def test_settings_page_exposes_operation_preview_and_holiday_modal_on_existing_url(self):
        response = self.client.get("/staff/settings/facility-operation/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "祝日データ管理")
        self.assertContains(response, "変更内容と影響を確認")
        self.assertContains(response, "dialog")
        tomorrow = self.today + timedelta(days=1)
        post = {
            "operation_action": "preview", "action": "create", "effective_date": tomorrow.isoformat(),
            "version_id": "", "reason": "", "holiday_policy": "原則営業",
            **{field: "営業" for field in ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
        }
        preview = self.client.post("/staff/settings/facility-operation/", post)
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "変更前後と影響を確認し、この内容で確定します")
        self.assertContains(preview, "確認して確定")
        token = preview.context["operation_preview_token"]
        unconfirmed = self.client.post("/staff/settings/facility-operation/", {
            "operation_action": "confirm", "operation_preview_token": token,
        })
        self.assertEqual(unconfirmed.status_code, 200)
        self.assertContains(unconfirmed, "変更内容を確認し、確定に同意してください")
        self.assertContains(unconfirmed, "変更前後と影響を確認し、この内容で確定します")
        self.assertContains(unconfirmed, "確認して確定")
        token = unconfirmed.context["operation_preview_token"]
        confirmed = self.client.post("/staff/settings/facility-operation/", {
            "operation_action": "confirm", "operation_preview_token": token, "confirm_operation": "yes",
        })
        self.assertEqual(confirmed.status_code, 302)
        self.assertEqual(FacilityOperationVersion.objects.filter(version_status=FacilityOperationVersion.VersionStatus.REGISTERED,
                                                                  effective_date__gt=self.today).count(), 1)

    def test_read_only_settings_user_can_open_holiday_status_but_sees_no_change_controls(self):
        role = PermissionRole.objects.create(
            role_name="21-3設定参照のみ", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        viewer = SystemUser.objects.create_user(
            login_identifier="PA-OP21VIEW0000", password="Operation-21-3-Viewer-Password-1",
            permission_role=role, full_name="設定参照職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=role, business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        self.client.force_login(viewer)
        response = self.client.get("/staff/settings/facility-operation/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "祝日データ管理")
        self.assertContains(response, "変更操作は施設管理者またはシステム管理者に限られます")
        self.assertNotContains(response, "変更内容と影響を確認")
        self.assertNotContains(response, 'name="holiday_action"')
        self.assertNotContains(response, "公式データを取得して差分確認")


class FacilityOperationExperienceUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="A41画面改善管理者",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.admin = SystemUser.objects.create_user(
            login_identifier="PA-A41TEST00001",
            password="A41-Visual-Test-Password-1",
            permission_role=cls.role,
            full_name="A41画面改善テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=cls.role,
            business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.ALLOW,
        )
        FunctionPermission.objects.create(
            permission_role=cls.role,
            business_function="OPERATION_HISTORY_VIEW",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )

    def setUp(self):
        self.today = django_timezone.localdate()
        self.client.force_login(self.admin)

    @staticmethod
    def create_version(effective_date, *, weekdays=None, holiday_policy="原則休業", status="登録済み"):
        values = weekdays or {name: "営業" for name in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        )}
        return FacilityOperationVersion.objects.create(
            effective_date=effective_date,
            holiday_policy=holiday_policy,
            version_status=status,
            **values,
        )

    def get_page(self):
        return self.client.get("/staff/settings/facility-operation/")

    def test_a41_t01_current_and_future_versions_are_presented_in_separate_cards(self):
        self.create_version(self.today - timedelta(days=30))
        future = self.create_version(self.today + timedelta(days=10), weekdays={
            name: "休業" if name in {"saturday", "sunday"} else "営業"
            for name in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        }, holiday_policy="原則営業")

        response = self.get_page()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "基本営業曜日・定休日の設定")
        self.assertContains(response, "現在適用中の設定・参照のみ")
        self.assertContains(response, "変更予定の営業設定")
        self.assertNotContains(response, 'data-open-dialog="operation-dialog-correct_today"')
        self.assertEqual(response.context["current_version"].effective_date, self.today - timedelta(days=30))
        self.assertEqual(response.context["future_version"].pk, future.pk)
        self.assertEqual(response.context["future_version"].holiday_policy, "原則営業")

    def test_a41_t02_no_future_version_shows_registration_entry(self):
        self.create_version(self.today)

        response = self.get_page()

        self.assertContains(response, "変更予定はありません")
        self.assertContains(response, 'data-open-dialog="operation-dialog-create"')
        self.assertContains(response, "営業曜日・定休日を変更")
        self.assertContains(response, '<h2 id="operation-title-create">営業曜日・定休日を変更</h2>', html=True)
        self.assertNotContains(response, "変更予定を登録")
        self.assertEqual(response.context["future_version_count"], 0)

    def test_a41_t03_existing_future_version_has_direct_actions_and_suppresses_new_registration(self):
        self.create_version(self.today - timedelta(days=5))
        future = self.create_version(self.today + timedelta(days=12))

        response = self.get_page()

        self.assertContains(response, 'data-open-dialog="operation-dialog-edit_future"')
        self.assertContains(response, 'data-open-dialog="operation-dialog-change_future_date"')
        self.assertContains(response, 'data-open-dialog="operation-dialog-retract_future"')
        self.assertNotContains(response, 'data-open-dialog="operation-dialog-create"')
        self.assertContains(response, f'name="version_id" value="{future.pk}"')

    def test_a41_t04_unregistered_facility_shows_only_the_initial_registration_entry(self):
        response = self.get_page()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "初回登録")
        self.assertContains(response, 'id="initial-registration-dialog"')
        self.assertContains(response, "現在の営業設定が未登録です")
        self.assertFalse(response.context["has_registered_versions"])
        self.assertIsNone(response.context["current_version"])

    def test_a41_t05_weekday_order_and_submitted_values_match_named_weekdays(self):
        weekdays = {
            "monday": "休業", "tuesday": "営業", "wednesday": "休業", "thursday": "営業",
            "friday": "営業", "saturday": "休業", "sunday": "営業",
        }
        self.create_version(self.today, weekdays=weekdays)

        response = self.get_page()

        self.assertEqual(
            [(day["label"], day["value"]) for day in response.context["current_days"]],
            [("月曜日", "休業"), ("火曜日", "営業"), ("水曜日", "休業"), ("木曜日", "営業"),
             ("金曜日", "営業"), ("土曜日", "休業"), ("日曜日", "営業")],
        )
        self.assertContains(response, 'aria-label="月曜日:休業"')
        self.assertContains(response, 'name="monday" value="営業"')
        self.assertContains(response, 'name="sunday" value="休業"')

    def test_a41_t06_future_version_id_is_hidden_and_not_exposed_as_an_input_label(self):
        self.create_version(self.today - timedelta(days=1))
        future = self.create_version(self.today + timedelta(days=8))

        response = self.get_page()

        self.assertContains(response, f'<input type="hidden" name="version_id" value="{future.pk}" data-reset-value="{future.pk}">', html=True)
        self.assertNotContains(response, "将来版ID")
        self.assertNotContains(response, "版ID")

    def test_a41_t07_view_only_staff_sees_no_change_controls(self):
        self.create_version(self.today - timedelta(days=1))
        self.create_version(self.today + timedelta(days=8))
        role = PermissionRole.objects.create(
            role_name="A41画面改善参照者",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        viewer = SystemUser.objects.create_user(
            login_identifier="PA-A41VIEW00001",
            password="A41-View-Test-Password-1",
            permission_role=role,
            full_name="A41参照テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=role,
            business_function="FACILITY_OPERATION_SETTING",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.DENY,
        )
        self.client.force_login(viewer)

        response = self.get_page()

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-open-dialog="operation-dialog-edit_future"')
        self.assertNotContains(response, 'data-open-dialog="operation-dialog-create"')
        self.assertNotContains(response, 'name="holiday_action"')
        self.assertContains(response, "変更操作は施設管理者またはシステム管理者に限られます")

    def test_a41_t08_operations_use_separate_accessible_dialogs_and_existing_fields(self):
        self.create_version(self.today - timedelta(days=1))

        response = self.get_page()

        for key in ("create", "edit_future", "change_future_date", "retract_future", "correct_today"):
            self.assertContains(response, f'id="operation-dialog-{key}"')
        self.assertContains(response, 'aria-labelledby="operation-title-correct_today"')
        self.assertContains(response, 'name="holiday_policy"')
        self.assertContains(response, 'name="reason"')

    def test_a41_t09_preview_confirm_and_expired_input_flow_remains_explicit(self):
        self.create_version(self.today - timedelta(days=2))
        payload = {
            "operation_action": "preview", "action": "create",
            "effective_date": (self.today + timedelta(days=9)).isoformat(),
            "version_id": "", "reason": "", "holiday_policy": "原則休業",
            **{name: "営業" for name in (
                "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
            )},
        }

        preview = self.client.post("/staff/settings/facility-operation/", payload)

        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, 'id="operation-preview-dialog"')
        self.assertContains(preview, "変更前")
        self.assertContains(preview, "変更後")
        self.assertContains(preview, "変更前後と影響を確認し、この内容で確定します")
        token = preview.context["operation_preview_token"]
        unconfirmed = self.client.post("/staff/settings/facility-operation/", {
            "operation_action": "confirm", "operation_preview_token": token,
        })
        self.assertEqual(unconfirmed.status_code, 200)
        self.assertContains(unconfirmed, "変更内容を確認し、確定に同意してください")
        self.assertEqual(
            unconfirmed.context["operation_form"]["effective_date"].value(),
            (self.today + timedelta(days=9)).isoformat(),
        )

    def test_a41_t10_same_day_correction_has_fixed_date_required_reason_and_existing_blocker_flow(self):
        self.create_version(self.today)

        response = self.get_page()

        self.assertContains(response, f'name="effective_date" value="{self.today.isoformat()}" data-reset-value="{self.today.isoformat()}"')
        self.assertContains(response, 'name="reason" maxlength="300" data-reset-value="" required')
        self.assertContains(response, "当日の誤登録を訂正")
        self.assertTrue(any(
            name == "test_today_correction_blocked_by_closed_no31_and_keeps_old_version"
            for name in dir(FacilityDayIntegrationTests)
        ))

    def test_a41_t11_future_edit_date_change_and_retraction_use_the_same_target_version(self):
        self.create_version(self.today - timedelta(days=1))
        future = self.create_version(self.today + timedelta(days=20))

        response = self.get_page()

        for key in ("edit_future", "change_future_date", "retract_future"):
            self.assertContains(response, f'id="operation-dialog-{key}"')
            self.assertContains(response, f'name="version_id" value="{future.pk}"')
        self.assertEqual(response.context["future_version_count"], 1)

    def test_a41_t12_holiday_management_shows_real_status_values_without_fetch_on_page_load(self):
        year = HolidayYear.objects.create(
            target_year=self.today.year,
            confirmation_status=HolidayYear.ConfirmationStatus.UNCONFIRMED,
        )
        HolidayDetail.objects.create(holiday_year=year, target_date=date(self.today.year, 1, 1), holiday_name="元日")

        response = self.get_page()

        self.assertContains(response, 'id="holiday-dialog"')
        self.assertContains(response, "祝日データ管理")
        self.assertContains(response, "確認状況")
        self.assertContains(response, "登録件数")
        self.assertContains(response, "公式データを取得して差分確認")
        self.assertEqual(response.context["holiday_years"][0][0].pk, year.pk)
        self.assertEqual(response.context["holiday_years"][0][1], 1)

    def test_a41_t13_settings_history_is_collapsed_and_operation_history_link_keeps_permission_gate(self):
        self.create_version(self.today - timedelta(days=60))
        self.create_version(self.today - timedelta(days=1))

        response = self.get_page()

        self.assertContains(response, '<details class="fo-history">')
        self.assertContains(response, "設定履歴を見る")
        self.assertContains(response, "変更・操作履歴を見る")
        self.assertContains(response, "target_entity=No.38")

    def test_a41_t14_a41_styles_and_cancel_controls_are_scoped_to_this_page(self):
        response = self.get_page()
        stylesheet = Path(__file__).parent / "static" / "core" / "facility-operation-experience.css"

        self.assertContains(response, "core/facility-operation-experience.css?v=1.3")
        self.assertContains(response, "core/facility-operation-experience.js?v=1.3")
        self.assertTrue(stylesheet.is_file())
        css = stylesheet.read_text(encoding="utf-8")
        self.assertIn(".facility-operation", css)
        self.assertIn(".fo-dialog", css)
        self.assertIn(".fo-dialog:not([open]) { display: none; }", css)
        self.assertIn(".fo-dialog[open] { display: flex;", css)
        self.assertNotIn(".staff-home", css)
        self.assertContains(response, 'type="button" data-close-dialog')

    def test_a41_t15_modal_keyboard_and_minimum_target_styles_are_present(self):
        stylesheet = Path(__file__).parent / "static" / "core" / "facility-operation-experience.css"
        script = Path(__file__).parent / "static" / "core" / "facility-operation-experience.js"
        css = stylesheet.read_text(encoding="utf-8")
        js = script.read_text(encoding="utf-8")

        self.assertIn("min-height: 48px", css)
        self.assertIn("min-height: 50px", css)
        self.assertIn("flex: 0 1 auto", css)
        self.assertIn("@media (max-width: 720px)", css)
        self.assertIn("grid-template-columns: minmax(0, .95fr) minmax(0, 1.05fr)", css)
        self.assertIn("showModal()", js)
        self.assertIn('dialog.close("cancel")', js)
        self.assertIn("focus({ preventScroll: true })", js)
        self.assertIn("returnFocusTargets", js)

    def test_a41_v12_wave_header_and_latest_assets_use_shared_staff_theme(self):
        response = self.get_page()
        stylesheet = Path(__file__).parent / "static" / "core" / "facility-operation-experience.css"
        css = stylesheet.read_text(encoding="utf-8")

        self.assertContains(response, "facility-operation-experience.css?v=1.3")
        self.assertContains(response, "facility-operation-experience.js?v=1.3")
        self.assertIn('url("staff-notebook/decor/header-wave-green.svg")', css)
        self.assertIn("background: #426B57 url(", css)
        self.assertIn("sunlight-green-page.webp", css)

    def test_a41_v12_cancel_dialog_has_saved_baselines_and_preview_session_cleanup(self):
        weekdays = {name: "営業" for name in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        )}
        self.create_version(self.today - timedelta(days=5), weekdays=weekdays, holiday_policy="原則休業")
        response = self.get_page()

        self.assertContains(response, 'id="operation-preview-cancel-form"')
        self.assertContains(response, 'data-discard-on-close="true"')
        self.assertContains(response, 'name="saturday" value="営業" data-reset-checked="true"')
        self.assertContains(response, 'name="saturday" value="休業" data-reset-checked="false"')
        self.assertContains(response, 'data-reset-value=""')
        script = Path(__file__).parent / "static" / "core" / "facility-operation-experience.js"
        self.assertIn("clearPendingPreview", script.read_text(encoding="utf-8"))

    def test_a41_v12_preview_uses_two_full_comparison_cards_and_textual_differences(self):
        weekdays = {name: "営業" for name in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        )}
        self.create_version(self.today - timedelta(days=30), weekdays=weekdays, holiday_policy="原則休業")
        payload = {
            "operation_action": "preview", "action": "create",
            "effective_date": (self.today + timedelta(days=9)).isoformat(),
            "version_id": "", "reason": "", "holiday_policy": "原則営業",
            **{name: "営業" for name in weekdays},
            "saturday": "休業",
        }

        response = self.client.post("/staff/settings/facility-operation/", payload)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="fo-preview-comparison"')
        self.assertContains(response, 'class="fo-preview-card"')
        self.assertContains(response, 'class="fo-preview-weekdays"')
        self.assertContains(response, "土曜日：営業 → 休業")
        self.assertContains(response, "祝日営業区分：原則休業 → 原則営業")
        self.assertContains(response, 'data-return-dialog="operation-dialog-create"')
        self.assertContains(response, 'name="confirm_operation" value="yes" data-confirm-enable required')
        self.assertContains(response, 'data-confirm-button data-confirm-allowed="true" disabled')
        display = response.context["operation_preview_display"]
        self.assertEqual(len(display["before"]), 1)
        self.assertEqual(len(display["after"]), 1)
        self.assertEqual(display["before"][0]["effective_date"], (self.today - timedelta(days=30)).isoformat())
        self.assertEqual(display["after"][0]["effective_date"], (self.today + timedelta(days=9)).isoformat())
        self.assertEqual(display["before"][0]["open_count"], 7)
        self.assertEqual(display["after"][0]["open_count"], 6)
        self.assertEqual([item["value"] for item in display["schedule"]], ["現在の設定", "新しい設定"])
        self.assertIn("まで", display["schedule"][0]["label"])
        self.assertIn("以降", display["schedule"][1]["label"])
        self.assertContains(response, "適用スケジュール")
        self.assertContains(response, "営業 7曜日・休業 0曜日")
        self.assertContains(response, "営業 6曜日・休業 1曜日")
        self.assertNotContains(response, 'class="fo-table-wrap"><table class="fo-table"><thead><tr><th>適用開始日</th>')

    def test_a41_v13_preview_footer_remains_present_and_disabled_when_blocked(self):
        self.create_version(self.today, weekdays={name: "営業" for name in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        )})
        payload = {
            "operation_action": "preview", "action": "correct_today",
            "effective_date": self.today.isoformat(), "version_id": "", "reason": "訂正確認",
            "holiday_policy": "原則休業",
            **{name: "営業" for name in (
                "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
            )},
        }
        with patch("core.services.facility_operations._correct_today_blockers", return_value=["既存の安全条件による確認"]):
            response = self.client.post("/staff/settings/facility-operation/", payload)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="fo-dialog fo-dialog--preview"')
        self.assertContains(response, 'data-confirm-button data-confirm-allowed="false" disabled')
        self.assertContains(response, "確認して確定")
        self.assertContains(response, "既存の安全条件による確認")

    def test_a41_v13_preview_layout_uses_fixed_three_row_dialog_and_confirm_gate(self):
        stylesheet = Path(__file__).parent / "static" / "core" / "facility-operation-experience.css"
        script = Path(__file__).parent / "static" / "core" / "facility-operation-experience.js"
        css = stylesheet.read_text(encoding="utf-8")
        js = script.read_text(encoding="utf-8")

        self.assertIn(".fo-dialog--preview[open] { display: grid; grid-template-rows: auto minmax(0, 1fr) auto;", css)
        self.assertIn(".fo-dialog--preview > .fo-dialog__form { display: contents; }", css)
        self.assertIn("min-height: 50px", css)
        self.assertIn("grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)", css)
        self.assertIn('button.dataset.confirmAllowed !== "false"', js)

    def test_a41_v12_cancelling_preview_clears_session_only_without_changing_saved_versions(self):
        saved = self.create_version(self.today - timedelta(days=2))
        before_count = FacilityOperationVersion.objects.count()
        session = self.client.session
        session["operation_change_token"] = "pending-token"
        session["operation_change_values"] = {"action": "create", "reason": "unsaved"}
        session.save()

        response = self.client.post("/staff/settings/facility-operation/", {
            "operation_action": "cancel_preview",
        })

        self.assertRedirects(response, "/staff/settings/facility-operation/")
        self.assertNotIn("operation_change_token", self.client.session)
        self.assertNotIn("operation_change_values", self.client.session)
        self.assertEqual(FacilityOperationVersion.objects.count(), before_count)
        self.assertTrue(FacilityOperationVersion.objects.filter(pk=saved.pk).exists())
