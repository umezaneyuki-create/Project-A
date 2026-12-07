from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import StringIO
import json
from threading import Barrier, Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import (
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
from core.services.facility_operations import WATER_CUP_ML_CODE
from core.services.record_publication_defaults import (
    HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
    HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    NEW_PUBLICATION_SETTING_SPECS,
    OTHER_RECORD_PUBLISH_CODE,
    PUBLICATION_DEFAULTS_FORM_FIELDS,
    WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
)


def _permission(role, business_function, *, view="DENY", create="DENY", manage="NOT_APPLICABLE"):
    return FunctionPermission.objects.create(
        permission_role=role,
        business_function=business_function,
        view_permission=view,
        create_permission=create,
        edit_permission="DENY",
        delete_permission="DENY",
        confirm_permission="DENY",
        publish_permission="DENY",
        manage_permission=manage,
    )


def _setting(code, value="非公開", *, category="公開初期値", value_type="区分", active=True):
    return SystemSetting.objects.create(
        setting_code=code,
        setting_name=f"{code}テスト設定",
        setting_category=category,
        setting_value=value,
        value_type=value_type,
        is_active=active,
    )


@skipUnless(connection.vendor == "postgresql", "No.32 initial registration is PostgreSQL-only")
class InitializePublicationDefaultsCommandTests(TestCase):
    def test_confirm_is_required_and_command_creates_only_the_two_new_rows_with_system_history(self):
        with self.assertRaises(CommandError):
            call_command("initialize_publication_defaults")
        self.assertEqual(SystemSetting.objects.count(), 0)

        output = StringIO()
        call_command("initialize_publication_defaults", confirm=True, stdout=output)
        self.assertEqual(SystemSetting.objects.count(), 2)
        self.assertEqual(
            set(SystemSetting.objects.values_list("setting_code", flat=True)),
            {spec["setting_code"] for spec in NEW_PUBLICATION_SETTING_SPECS},
        )
        for setting in SystemSetting.objects.all():
            self.assertEqual(setting.setting_category, "公開初期値")
            self.assertEqual(setting.setting_value, "非公開")
            self.assertEqual(setting.value_type, "区分")
            self.assertTrue(setting.is_active)
            history = OperationHistory.objects.get(target_entity="No.32", target_record_id=str(setting.pk))
            self.assertEqual(history.operation_type, OperationHistory.OperationType.CREATE)
            self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM)
            self.assertIsNone(history.actor_id)
            self.assertEqual(history.change_details["after"]["setting_code"], setting.setting_code)

        history_count = OperationHistory.objects.count()
        call_command("initialize_publication_defaults", confirm=True, stdout=StringIO())
        self.assertEqual(SystemSetting.objects.count(), 2)
        self.assertEqual(OperationHistory.objects.count(), history_count)
        self.assertIn("新規登録=2件", output.getvalue())

    def test_existing_valid_value_is_never_overwritten(self):
        spec = NEW_PUBLICATION_SETTING_SPECS[0]
        existing = _setting(spec["setting_code"], value="公開", value_type="選択")
        call_command("initialize_publication_defaults", confirm=True, stdout=StringIO())
        existing.refresh_from_db()
        self.assertEqual(existing.setting_value, "公開")
        self.assertEqual(existing.value_type, "選択")
        self.assertEqual(SystemSetting.objects.count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 1)

    def test_invalid_existing_row_stops_before_creating_the_missing_row(self):
        spec = NEW_PUBLICATION_SETTING_SPECS[0]
        _setting(spec["setting_code"], active=False)
        with self.assertRaises(CommandError):
            call_command("initialize_publication_defaults", confirm=True, stdout=StringIO())
        self.assertEqual(SystemSetting.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_history_failure_rolls_back_both_new_rows(self):
        with patch.object(OperationHistory.objects, "create", side_effect=IntegrityError("history unavailable")):
            with self.assertRaises(CommandError):
                call_command("initialize_publication_defaults", confirm=True, stdout=StringIO())
        self.assertEqual(SystemSetting.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
@skipUnless(connection.vendor == "postgresql", "publication setting transaction tests require PostgreSQL")
class NotebookPublicDefaultsViewTests(TestCase):
    password = "No32-Publication-Settings-Test-Password-1!"

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="公開初期値テスト施設管理者",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-SETTINGS0001",
            password=self.password,
            permission_role=self.role,
            full_name="公開初期値テスト管理者",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.permission = _permission(self.role, "NOTEBOOK_SYSTEM_SETTING", view="ALLOW", manage="ALLOW")
        for code in PUBLICATION_DEFAULTS_FORM_FIELDS.values():
            _setting(code)
        self.client.force_login(self.staff)

    def _preview(self, **overrides):
        values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        values.update(overrides)
        return values, self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "preview",
            **values,
        })

    def _confirm(self, preview_response, *, confirm_ai=False):
        preview_id = self.client.session["notebook_public_defaults_preview"]["preview_id"]
        payload = {
            "public_defaults_action": "confirm",
            "public_defaults_preview_id": preview_id,
            "confirm_change": "on",
        }
        if confirm_ai:
            payload["confirm_ai_reference"] = "on"
        return self.client.post(reverse("notebook-public-settings"), payload)

    def test_get_displays_eight_rows_seven_controls_and_keeps_first_section(self):
        response = self.client.get(reverse("notebook-public-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "連絡帳の自動処理時刻")
        self.assertContains(response, "日中記録の公開初期値")
        self.assertContains(response, "入浴記録")
        self.assertNotContains(response, "No.18")
        self.assertContains(response, "非公開")
        self.assertContains(response, "（固定）")
        self.assertEqual(response.content.count(b'type="radio"'), 14)
        self.assertNotContains(response, 'name="bath_confirmation_comment"')
        self.assertContains(response, 'name="generate_time"')

    def test_preview_lists_only_changed_editable_rows_and_cancel_keeps_both_section_drafts(self):
        draft_values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        draft_values["health_special_note"] = "公開"
        preview = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "preview",
            **draft_values,
            "preserve_automation_generate_time": "07:15",
            "preserve_automation_publish_time": "16:45",
        })
        self.assertEqual(preview.status_code, 200)
        rows = preview.context["public_defaults_preview"]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["entity"], "健康記録")
        self.assertEqual(rows[0]["before"], "非公開")
        self.assertEqual(rows[0]["after"], "公開")
        self.assertEqual(preview.context["public_defaults_preview"]["changed_count"], 1)
        self.assertEqual(OperationHistory.objects.count(), 0)

        preview_id = self.client.session["notebook_public_defaults_preview"]["preview_id"]
        cancelled = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "cancel",
            "public_defaults_preview_id": preview_id,
            "preserve_automation_generate_time": "07:15",
            "preserve_automation_publish_time": "16:45",
        }, follow=True)
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.context["public_defaults_form"]["health_special_note"].value(), "公開")
        self.assertEqual(cancelled.context["form"]["generate_time"].value(), "07:15")
        self.assertEqual(cancelled.context["form"]["publish_time"].value(), "16:45")
        self.assertIsNone(self.client.session.get("notebook_public_defaults_preview"))
        self.assertEqual(SystemSetting.objects.get(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value,
                         "非公開")
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_public_defaults_confirmation_success_keeps_unsaved_automation_draft(self):
        values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        values["health_special_note"] = "公開"
        preview = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "preview", **values,
            "preserve_automation_generate_time": "07:20",
            "preserve_automation_publish_time": "16:40",
        })
        preview_id = self.client.session["notebook_public_defaults_preview"]["preview_id"]
        saved = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "confirm",
            "public_defaults_preview_id": preview_id,
            "confirm_change": "on",
            "confirm_ai_reference": "on",
            "preserve_automation_generate_time": "07:20",
            "preserve_automation_publish_time": "16:40",
        })
        self.assertEqual(saved.status_code, 302)
        page = self.client.get(reverse("notebook-public-settings"))
        self.assertEqual(page.context["form"]["generate_time"].value(), "07:20")
        self.assertEqual(page.context["form"]["publish_time"].value(), "16:40")
        self.assertEqual(SystemSetting.objects.get(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value,
                         "公開")
        self.assertEqual(preview.context["public_defaults_preview"]["changed_count"], 1)

    def test_automation_confirmation_success_keeps_unsaved_public_defaults_draft(self):
        public_values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        public_values["water_special_note"] = "公開"
        preview = self.client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview",
            "generate_time": "07:25", "publish_time": "16:35",
            **{f"preserve_public_{field}": value for field, value in public_values.items()},
        })
        preview_id = self.client.session["notebook_automation_preview"]["preview_id"]
        saved = self.client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "confirm",
            "notebook_automation_preview_id": preview_id,
            "confirm_change": "on",
            **{f"preserve_public_{field}": value for field, value in public_values.items()},
        })
        self.assertEqual(saved.status_code, 302)
        page = self.client.get(reverse("notebook-public-settings"))
        self.assertEqual(page.context["public_defaults_form"]["water_special_note"].value(), "公開")
        self.assertEqual(SystemSetting.objects.get(setting_code=WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value,
                         "非公開")
        self.assertEqual(json.loads(SystemSetting.objects.get(
            setting_code="NOTEBOOK_AUTOMATION_TIMES").setting_value)["pending"]["generate"], "07:25")

    def test_get_never_initializes_missing_settings_and_shows_actionable_error(self):
        SystemSetting.objects.filter(setting_code=WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE).delete()
        response = self.client.get(reverse("notebook-public-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No.32公開初期値が未登録")
        self.assertFalse(SystemSetting.objects.filter(setting_code=WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE).exists())

    def test_manage_permission_is_required_for_post_but_view_permission_can_read(self):
        self.permission.manage_permission = "DENY"
        self.permission.save(update_fields=("manage_permission",))
        values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        response = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "preview", **values,
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(reverse("notebook-public-settings")).status_code, 200)
        self.permission.view_permission = "DENY"
        self.permission.save(update_fields=("view_permission",))
        self.assertEqual(self.client.get(reverse("notebook-public-settings")).status_code, 403)

    def test_invalid_values_and_tampered_fixed_field_are_rejected(self):
        values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        values["health_special_note"] = "任意値"
        response = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "preview", **values,
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["public_defaults_form"].errors)
        self.assertEqual(OperationHistory.objects.count(), 0)

        values["health_special_note"] = "非公開"
        response = self.client.post(reverse("notebook-public-settings"), {
            "public_defaults_action": "preview",
            "bath_confirmation_comment": "公開",
            **values,
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["public_defaults_form"].non_field_errors())
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_public_transition_requires_ai_warning_confirmation_and_audits_only_changed_rows(self):
        values, response = self._preview(health_special_note="公開", meal_special_note="公開")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "AI連絡帳の参照対象となる可能性")
        rejected = self._confirm(response)
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(SystemSetting.objects.get(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value, "非公開")
        self.assertEqual(OperationHistory.objects.count(), 0)

        accepted = self._confirm(response, confirm_ai=True)
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(SystemSetting.objects.get(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value, "公開")
        self.assertEqual(SystemSetting.objects.get(setting_code=MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value, "公開")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), 2)
        self.assertEqual(
            set(OperationHistory.objects.filter(target_entity="No.32").values_list("target_record_id", flat=True)),
            {str(SystemSetting.objects.get(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).pk),
             str(SystemSetting.objects.get(setting_code=MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE).pk)},
        )
        self.assertEqual(values["bath_special_note"], "非公開")

    def test_unchanged_values_write_no_history_and_stale_preview_is_rejected(self):
        _values, response = self._preview()
        accepted = self._confirm(response)
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(OperationHistory.objects.count(), 0)

        _values, response = self._preview(water_special_note="公開")
        setting = SystemSetting.objects.get(setting_code=WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE)
        setting.setting_value = "公開"
        setting.save(update_fields=("setting_value",))
        stale = self._confirm(response, confirm_ai=True)
        self.assertEqual(stale.status_code, 200)
        self.assertTrue(stale.context["error"])
        self.assertEqual(setting.__class__.objects.get(pk=setting.pk).setting_value, "公開")
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_audit_failure_rolls_back_multiple_setting_changes(self):
        _values, response = self._preview(
            health_special_note="公開", water_special_note="公開",
        )
        manager = OperationHistory.objects
        original_create = manager.create
        call_count = 0

        def fail_second_history(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise IntegrityError("audit unavailable")
            return original_create(*args, **kwargs)

        with patch.object(manager, "create", side_effect=fail_second_history):
            failed = self._confirm(response, confirm_ai=True)
        self.assertEqual(failed.status_code, 200)
        self.assertContains(failed, "変更は取り消されました")
        self.assertEqual(SystemSetting.objects.get(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value, "非公開")
        self.assertEqual(SystemSetting.objects.get(setting_code=WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE).setting_value, "非公開")
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_confirmation_comment_code_is_independent_from_health_note_code(self):
        from core.services.health_records import issue_health_measurement_token, register_health_measurement

        _permission(self.role, "HEALTH_RECORD", view="ALLOW", create="ALLOW")
        facility_user = FacilityUser.objects.create(
            full_name="健康初期値対象者", name_kana="ケンコウショキチタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=timezone.localdate(),
        )
        SystemSetting.objects.filter(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).update(setting_value="公開")
        SystemSetting.objects.filter(setting_code=HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE).update(setting_value="非公開")
        request = SimpleNamespace(user=self.staff)

        def register():
            token = issue_health_measurement_token(
                actor_id=self.staff.pk, facility_user_id=facility_user.pk,
                target_date=timezone.localdate(),
            )
            return register_health_measurement(
                request, facility_user.pk, timezone.localdate(),
                {"measured_at": timezone.now(), "temperature": Decimal("36.5")}, token,
            )

        register()
        record = HealthRecord.objects.get(facility_user=facility_user)
        self.assertEqual(record.special_note_publish_status, "公開")
        self.assertEqual(record.confirmation_comment_publish_status, "非公開")

        SystemSetting.objects.filter(setting_code=HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE).update(setting_value="非公開")
        SystemSetting.objects.filter(setting_code=HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE).update(setting_value="公開")
        register()
        record.refresh_from_db()
        self.assertEqual(record.special_note_publish_status, "公開")
        self.assertEqual(record.confirmation_comment_publish_status, "非公開")
        self.assertEqual(HealthMeasurementRecord.objects.filter(health_record=record).count(), 2)

    def test_insight_classifications_keep_existing_code_mapping(self):
        from core.models import OtherRecord
        from core.services.insight_records import INSIGHT_PUBLISH_CODES

        self.assertEqual(INSIGHT_PUBLISH_CODES, {
            OtherRecord.RecordCategory.HEALTH: HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
            OtherRecord.RecordCategory.MEAL: MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
            OtherRecord.RecordCategory.OTHER: OTHER_RECORD_PUBLISH_CODE,
        })


@skipUnless(connection.vendor == "postgresql", "water publication setting tests require PostgreSQL")
class WaterRecordPublicationDefaultTests(TestCase):
    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="水分公開初期値テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-WATERTEST001",
            password="Water-Publication-Default-Test-1!",
            permission_role=self.role,
            full_name="水分公開初期値テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        _permission(self.role, "WATER_RECORD", view="ALLOW", create="ALLOW")
        today = timezone.localdate()
        self.facility_user = FacilityUser.objects.create(
            full_name="水分公開初期値対象者", name_kana="スイブンコウカイショキチタイショウ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=today,
        )
        _setting(WATER_CUP_ML_CODE, value="200", category="水分", value_type="整数")

    def _register(self, *, special_note=""):
        from core.services.water_records import issue_water_cup_token, register_water_cup

        token = issue_water_cup_token(actor_id=self.staff.pk, facility_user_id=self.facility_user.pk)
        return register_water_cup(
            SimpleNamespace(user=self.staff), self.facility_user.pk, token, special_note=special_note,
        )

    def test_note_bearing_record_uses_setting_but_cup_only_record_keeps_null_metadata(self):
        _setting(WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE, value="公開")
        with_note = self._register(special_note="  水分補給の特記事項  ").record
        self.assertEqual(with_note.special_note, "水分補給の特記事項")
        self.assertEqual(with_note.note_publish_status, "公開")
        self.assertEqual(with_note.note_confirmation_status, "未確認")
        self.assertIsNone(with_note.note_confirmed_by_id)
        self.assertIsNone(with_note.note_confirmed_at)
        audit = OperationHistory.objects.get(target_entity="No.20", target_record_id=str(with_note.pk))
        self.assertEqual(audit.change_details["after"]["note_publish_status"], "公開")

        cup_only = self._register().record
        self.assertEqual(cup_only.special_note, "")
        self.assertIsNone(cup_only.note_publish_status)
        self.assertIsNone(cup_only.note_confirmation_status)

    def test_note_bearing_record_fails_closed_when_setting_missing_but_cup_only_still_works(self):
        from core.services.water_records import WaterRecordOperationError

        with self.assertRaisesMessage(WaterRecordOperationError, "未登録"):
            self._register(special_note="特記事項")
        self.assertEqual(WaterRecord.objects.count(), 0)
        cup_only = self._register().record
        self.assertIsNone(cup_only.note_publish_status)


@skipUnless(connection.vendor == "postgresql", "publication lock-order concurrency tests require PostgreSQL")
class PublicationDefaultsLockOrderConcurrencyTests(TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="公開初期値ロック順テスト管理者",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-LOCKORDER001",
            password="Publication-Lock-Order-Test-1!",
            permission_role=self.role,
            full_name="公開初期値ロック順テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        _permission(self.role, "HEALTH_RECORD", view="ALLOW", create="ALLOW")
        _permission(self.role, "NOTEBOOK_SYSTEM_SETTING", view="ALLOW", manage="ALLOW")
        self.facility_user = FacilityUser.objects.create(
            full_name="ロック順テスト対象者", name_kana="ロックジュンテストタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=timezone.localdate(),
        )
        for code in PUBLICATION_DEFAULTS_FORM_FIELDS.values():
            _setting(code)

    def test_health_record_creation_and_admin_defaults_change_share_lock_order_without_deadlock(self):
        from core.services.health_records import (
            HEALTH_RECORD_ENTITY,
            HEALTH_MEASUREMENT_ENTITY,
            issue_health_measurement_token,
            register_health_measurement,
        )
        from core.services.record_publication_defaults import (
            HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
            HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
            PUBLICATION_DEFAULTS_FORM_FIELDS,
            read_publication_default,
            save_publication_defaults,
        )

        initial_values = {field: "非公開" for field in PUBLICATION_DEFAULTS_FORM_FIELDS}
        changed_values = dict(initial_values)
        changed_values["health_confirmation_comment"] = "公開"
        changed_values["health_special_note"] = "公開"
        target_date = timezone.localdate()
        request = SimpleNamespace(user=self.staff)
        start_barrier = Barrier(3)
        first_setting_locked = Event()
        release_health_reader = Event()
        admin_lock_query_started = Event()
        health_read_order = []
        order_lock = Lock()
        observed_admin_lock_sql = []
        application_prefix = f"pa26lock{uuid4().hex[:8]}"
        health_application_name = f"{application_prefix}_health"
        admin_application_name = f"{application_prefix}_admin"

        def configure_thread_connection(application_name):
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('application_name', %s, false)", [application_name])
                cursor.execute("SELECT pg_backend_pid()")
                backend_pid = cursor.fetchone()[0]
            return backend_pid

        def controlled_health_setting_read(setting_code, *, for_update=False):
            value = read_publication_default(setting_code, for_update=for_update)
            with order_lock:
                health_read_order.append(setting_code)
                is_first_setting = len(health_read_order) == 1
            if is_first_setting:
                first_setting_locked.set()
                if not release_health_reader.wait(timeout=10):
                    raise AssertionError("health-record setting lock was not released in time")
            return value

        def create_health_record():
            close_old_connections()
            try:
                backend_pid = configure_thread_connection(health_application_name)
                token = issue_health_measurement_token(
                    actor_id=self.staff.pk,
                    facility_user_id=self.facility_user.pk,
                    target_date=target_date,
                )
                start_barrier.wait(timeout=10)
                with patch(
                    "core.services.health_records.read_publication_default",
                    side_effect=controlled_health_setting_read,
                ):
                    result = register_health_measurement(
                        request,
                        self.facility_user.pk,
                        target_date,
                        {"measured_at": timezone.now(), "temperature": Decimal("36.5")},
                        token,
                    )
                return backend_pid, result.record.health_record_id, result.record.pk
            finally:
                close_old_connections()

        def change_publication_defaults():
            close_old_connections()
            try:
                backend_pid = configure_thread_connection(admin_application_name)
                start_barrier.wait(timeout=10)
                if not first_setting_locked.wait(timeout=10):
                    raise AssertionError("health-record creation did not acquire its first No.32 setting lock")

                def observe_admin_lock_query(execute, sql, params, many, context):
                    normalized_sql = sql.upper()
                    if "CORE_SYSTEMSETTING" in normalized_sql and "FOR UPDATE" in normalized_sql:
                        observed_admin_lock_sql.append(sql)
                        admin_lock_query_started.set()
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(observe_admin_lock_query):
                    result = save_publication_defaults(
                        request,
                        expected_values=initial_values,
                        values=changed_values,
                        confirm_ai_reference=True,
                    )
                return backend_pid, result
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as workers:
            health_future = workers.submit(create_health_record)
            admin_future = workers.submit(change_publication_defaults)
            start_barrier.wait(timeout=10)
            try:
                self.assertTrue(first_setting_locked.wait(timeout=10))
                self.assertTrue(admin_lock_query_started.wait(timeout=10))

                admin_is_blocked_by_health = False
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "SELECT wait_event_type, pg_blocking_pids(pid) "
                            "FROM pg_stat_activity WHERE application_name = %s AND state = 'active'",
                            [admin_application_name],
                        )
                        activity = cursor.fetchone()
                    if activity and activity[0] == "Lock" and activity[1]:
                        admin_is_blocked_by_health = True
                        break
                    if health_future.done() or admin_future.done():
                        break
                    sleep(0.02)
                self.assertTrue(
                    admin_is_blocked_by_health,
                    "admin setting update did not wait on the health transaction's No.32 row lock",
                )
            finally:
                release_health_reader.set()

            health_backend_pid, health_record_id, measurement_id = health_future.result(timeout=20)
            admin_backend_pid, admin_result = admin_future.result(timeout=20)

        self.assertNotEqual(health_backend_pid, admin_backend_pid)
        self.assertEqual(
            health_read_order,
            [HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE, HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE],
        )
        self.assertEqual(len(observed_admin_lock_sql), 1)
        normalized_lock_sql = observed_admin_lock_sql[0].upper()
        self.assertIn("ORDER BY", normalized_lock_sql)
        self.assertIn("SETTING_CODE", normalized_lock_sql)
        self.assertIn("FOR UPDATE", normalized_lock_sql)
        self.assertEqual(admin_result["changed"], 2)

        health_record = HealthRecord.objects.get(pk=health_record_id)
        self.assertIn(
            (health_record.confirmation_comment_publish_status, health_record.special_note_publish_status),
            (("非公開", "非公開"), ("公開", "公開")),
        )
        self.assertEqual(
            set(SystemSetting.objects.filter(
                setting_code__in=(
                    HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
                    HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
                ),
            ).values_list("setting_value", flat=True)),
            {"公開"},
        )
        measurement = HealthMeasurementRecord.objects.get(pk=measurement_id, health_record=health_record)
        self.assertEqual(measurement.temperature, Decimal("36.5"))
        self.assertEqual(HealthRecord.objects.count(), 1)
        self.assertEqual(HealthMeasurementRecord.objects.count(), 1)

        history16 = OperationHistory.objects.get(target_entity=HEALTH_RECORD_ENTITY)
        history17 = OperationHistory.objects.get(target_entity=HEALTH_MEASUREMENT_ENTITY)
        self.assertEqual(
            history16.change_details["after"]["confirmation_comment_publish_status"],
            health_record.confirmation_comment_publish_status,
        )
        self.assertEqual(
            history16.change_details["after"]["special_note_publish_status"],
            health_record.special_note_publish_status,
        )
        self.assertEqual(history17.change_details["after"]["health_record_id"], health_record.pk)
        settings16 = {
            str(row.pk): row.setting_code
            for row in SystemSetting.objects.filter(setting_code__in=(
                HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
                HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
            ))
        }
        history32 = list(OperationHistory.objects.filter(target_entity="No.32").order_by("target_record_id"))
        self.assertEqual(len(history32), 2)
        self.assertEqual({row.target_record_id for row in history32}, set(settings16))
        for history in history32:
            self.assertEqual(history.change_details["before"]["setting_value"], "非公開")
            self.assertEqual(history.change_details["after"]["setting_value"], "公開")
            self.assertEqual(history.change_details["after"]["setting_code"], settings16[history.target_record_id])
        self.assertEqual(
            OperationHistory.objects.filter(target_entity__in=(HEALTH_RECORD_ENTITY, HEALTH_MEASUREMENT_ENTITY, "No.32")).count(),
            4,
        )

