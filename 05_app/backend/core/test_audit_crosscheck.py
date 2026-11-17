"""26-4 focused cross checks for audit consistency and No.30 safety."""

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    FacilityOperationVersion,
    FacilityUser,
    FunctionPermission,
    HealthRecord,
    Notebook,
    OperationHistory,
    PermissionRole,
    SystemLog,
    SystemSetting,
    SystemUser,
)


JST = ZoneInfo("Asia/Tokyo")


class FacilityOperationLogFailureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="26-4施設運営監査確認",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-26FACILITY01",
            password="Audit-Crosscheck-Test-Password-1",
            permission_role=cls.role,
            full_name="26-4検証職員",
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
        from core.services.facility_operations import OPERATION_FIELDS

        today = timezone.localdate()
        self.request = SimpleNamespace(user=self.staff)
        self.base = FacilityOperationVersion.objects.create(
            effective_date=today - timedelta(days=30),
            sunday="営業", monday="営業", tuesday="営業", wednesday="営業",
            thursday="営業", friday="営業", saturday="営業", holiday_policy="原則営業",
        )
        self.change_values = {
            "effective_date": today + timedelta(days=10),
            "version_id": None,
            "reason": "",
            "holiday_policy": "原則休業",
            **{field: "休業" for field in OPERATION_FIELDS},
        }

    def test_no30_failure_does_not_roll_back_no38_or_its_no29_history(self):
        from core.services.facility_operations import confirm_operation_change, preview_operation_change

        plan, token = preview_operation_change(self.request, "create", self.change_values)
        self.assertFalse(plan["blockers"])
        with patch("core.services.facility_operations.SystemLog.objects.create",
                   side_effect=RuntimeError("mock No.30 unavailable")):
            result = confirm_operation_change(self.request, token)

        created = FacilityOperationVersion.objects.get(pk=result["version_id"])
        self.assertEqual(created.effective_date, self.change_values["effective_date"])
        self.assertEqual(created.holiday_policy, "原則休業")
        histories = OperationHistory.objects.filter(target_entity="No.38", target_record_id=str(created.pk))
        self.assertEqual(histories.count(), 1)
        self.assertEqual(histories.get().operation_type, OperationHistory.OperationType.CREATE)
        self.assertTrue(FacilityOperationVersion.objects.filter(pk=self.base.pk).exists())
        self.assertFalse(SystemLog.objects.exists())


class NotebookAutomationLogFailureTests(TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        self.today = timezone.localdate()
        self.user = FacilityUser.objects.create(
            full_name="模擬利用者", name_kana="モギリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=30),
        )
        role = PermissionRole.objects.create(
            role_name="26-4自動処理実行主体確認",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-26AUTOMATE01",
            password="Audit-Automation-Test-Password-1",
            permission_role=role,
            full_name="自動処理確認職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        SystemSetting.objects.create(
            setting_code="NOTEBOOK_AUTOMATION_TIMES",
            setting_name="連絡帳自動処理時刻",
            setting_category="連絡帳自動処理",
            setting_value=json.dumps({
                "version": 1,
                "current": None,
                "pending": {
                    "effective_date": self.today.isoformat(),
                    "generate": "08:00",
                    "publish": "16:00",
                },
            }),
            value_type="JSON",
            is_active=True,
        )
        self.due = datetime.combine(self.today, time(16, 0), tzinfo=JST)
        health = HealthRecord.objects.create(
            facility_user=self.user,
            target_date=self.today,
            confirmed_temperature=Decimal("36.5"),
            confirmed_systolic_blood_pressure=120,
            confirmed_diastolic_blood_pressure=70,
            confirmed_pulse=72,
            confirmed_oxygen_saturation=98,
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
        )
        self.notebook = Notebook.objects.create(
            facility_user=self.user,
            target_date=self.today,
            body="職員確認済み本文",
            notebook_status=Notebook.Status.CONFIRMED,
            confirmer=self.staff,
            confirmed_at=timezone.now(),
            confirmed_temperature=health.confirmed_temperature,
            confirmed_systolic_blood_pressure=health.confirmed_systolic_blood_pressure,
            confirmed_diastolic_blood_pressure=health.confirmed_diastolic_blood_pressure,
            confirmed_pulse=health.confirmed_pulse,
            confirmed_oxygen_saturation=health.confirmed_oxygen_saturation,
        )

    def test_start_log_failure_does_not_begin_generation_or_mark_success(self):
        from core.services.notebook_automation import execute_scheduled_kind

        self.notebook.delete()
        due = datetime.combine(self.today, time(8, 0), tzinfo=JST)
        with patch("core.services.notebook_automation.SystemLog.objects.create",
                   side_effect=RuntimeError("mock start log failure")), \
             patch("core.services.notebook_automation._attending_users",
                   return_value=iter((self.user,))), \
             patch("core.services.notebook_ai._generate_notebook_draft_for_system_automation") as generate:
            with self.assertRaisesRegex(RuntimeError, "mock start log failure"):
                execute_scheduled_kind("generate", now=due)

        generate.assert_not_called()
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(SystemLog.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(self.notebook.pk),
        ).exists())

    def test_end_log_failure_keeps_published_state_and_start_marker_blocks_repeat(self):
        from core.services.notebook_automation import execute_scheduled_kind

        create_log = SystemLog.objects.create
        calls = 0

        def fail_result_log(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("mock result log failure")
            return create_log(*args, **kwargs)

        with patch("core.services.notebook_automation.SystemLog.objects.create", side_effect=fail_result_log), \
             patch("core.services.notebook_automation._attending_users", return_value=iter((self.user,))):
            with self.assertRaisesRegex(RuntimeError, "mock result log failure"):
                execute_scheduled_kind("publish", now=self.due)

        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(self.notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        ).count(), 1)
        self.assertEqual(SystemLog.objects.filter(related_info__event="start").count(), 1)
        self.assertFalse(SystemLog.objects.filter(related_info__event="result").exists())
        from core.services.notebook_automation import latest_automation_results
        self.assertEqual(latest_automation_results(), [])

        with patch("core.services.notebook_automation._attending_users", return_value=iter((self.user,))), \
             patch("core.services.notebook_automation._publish_notebook_for_system_automation") as publish:
            repeated = execute_scheduled_kind("publish", now=self.due)

        self.assertEqual(repeated, {"started": False, "reason": "already_started"})
        publish.assert_not_called()
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(self.notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        ).count(), 1)


class No30InformationProtectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="26-4システムログ閲覧",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-264LOGVIEW01",
            password="Audit-Crosscheck-View-Password-1",
            permission_role=cls.role,
            full_name="ログ確認職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=cls.role,
            business_function="SYSTEM_LOG_VIEW",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            edit_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            delete_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )

    def test_authentication_exception_text_is_not_saved_or_rendered(self):
        from core.services.login_attempts import _best_effort_technical_log
        from core.services.temporary_password_change import _record_technical_failure

        sentinel = "mock-private-secret-token-sentinel-26-4"
        error = RuntimeError(sentinel)
        _best_effort_technical_log(error)
        _record_technical_failure(error)

        self.assertEqual(SystemLog.objects.count(), 2)
        fields = list(SystemLog.objects.values_list(
            "source", "event_details", "related_info", "error_info",
        ))
        serialized = json.dumps(fields, ensure_ascii=False, sort_keys=True)
        self.assertNotIn(sentinel, serialized)

        client = Client()
        client.force_login(self.staff)
        response = client.get(reverse("system-log-list"), {"start_date": "", "end_date": ""})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, sentinel)
