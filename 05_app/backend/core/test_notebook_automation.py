"""23-2 PostgreSQL isolation and system-actor boundary tests."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import close_old_connections
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import (
    FacilityUser, FunctionPermission, HealthRecord, Notebook, OperationHistory,
    PermissionRole, SystemLog, SystemSetting, SystemUser,
)
from core.services.notebook_automation import (
    NotebookAutomationConflict, NotebookAutomationError, _claim_run, execute_scheduled_kind, run_due_automation,
    save_schedule, schedule_display, schedule_for_day,
)
from core.services.notebook_ai import _generate_notebook_draft_for_system_automation
from core.services.notebooks import (
    NotebookOperationError, _publish_notebook_for_system_automation,
    publish_notebook,
)


JST = ZoneInfo("Asia/Tokyo")


@override_settings(TIME_ZONE="Asia/Tokyo", USE_TZ=True, OPENAI_API_KEY="mock", NOTEBOOK_AI_MODEL="gpt-6-luna")
class NotebookAutomationTests(TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="23-2自動処理テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-NBAUTO000001", password="Automation-Test-Password-1",
            full_name="自動処理管理職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        self.permission_rows = {}
        for code in ("NOTEBOOK_SYSTEM_SETTING", "FACILITY_OPERATION_SETTING", "NOTEBOOK_MANAGE"):
            self.permission_rows[code] = FunctionPermission.objects.create(
                permission_role=self.role, business_function=code,
                view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
                delete_permission="NOT_APPLICABLE", confirm_permission="ALLOW",
                publish_permission="ALLOW", manage_permission="ALLOW",
            )
        self.user = FacilityUser.objects.create(
            full_name="模擬利用者", name_kana="モギリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        self.today = timezone.now().astimezone(JST).date()
        self.request = RequestFactory().post("/staff/settings/facility-operation/")
        self.request.user = self.staff

    def _save(self, generate="08:00", publish="16:00"):
        return save_schedule(self.request, generate=generate, publish=publish)

    def _activate_today(self, generate="08:00", publish="16:00"):
        SystemSetting.objects.create(
            setting_code="NOTEBOOK_AUTOMATION_TIMES", setting_name="自動処理時刻",
            setting_category="連絡帳自動処理",
            setting_value=json.dumps({"version": 1, "current": None,
                "pending": {"effective_date": self.today.isoformat(), "generate": generate,
                            "publish": publish}}), value_type="JSON",
        )

    def _health(self, *, temperature="36.5", note="", note_status=HealthRecord.PublishStatus.PRIVATE,
                confirmed=True):
        return HealthRecord.objects.create(
            facility_user=self.user, target_date=self.today,
            confirmed_temperature=Decimal(temperature), confirmed_systolic_blood_pressure=120,
            confirmed_diastolic_blood_pressure=70, confirmed_pulse=72, confirmed_oxygen_saturation=98,
            special_note=note, special_note_publish_status=note_status,
            confirmation_status=(HealthRecord.ConfirmationStatus.CONFIRMED if confirmed
                                 else HealthRecord.ConfirmationStatus.UNCONFIRMED),
        )

    def _confirmed_notebook(self, *, temperature="36.5"):
        health = self._health(temperature=temperature)
        return Notebook.objects.create(
            facility_user=self.user, target_date=self.today, body="職員確認済み本文",
            notebook_status=Notebook.Status.CONFIRMED, confirmer=self.staff,
            confirmed_at=timezone.now(), confirmed_temperature=health.confirmed_temperature,
            confirmed_systolic_blood_pressure=120, confirmed_diastolic_blood_pressure=70,
            confirmed_pulse=72, confirmed_oxygen_saturation=98,
        )

    def test_t01_no_setting_means_no_automation(self):
        self.assertIsNone(schedule_for_day(self.today))
        result = run_due_automation(now=timezone.now().astimezone(JST))
        self.assertEqual(result["generate"]["reason"], "not_due")
        self.assertFalse(SystemLog.objects.exists())

    def test_t02_setting_and_no29_are_saved_together(self):
        setting, value = self._save()
        history = OperationHistory.objects.get(target_entity="No.32", target_record_id=str(setting.pk))
        self.assertEqual(value["pending"]["generate"], "08:00")
        self.assertEqual(history.actor_id, self.staff.pk)
        self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM_USER)

    def test_t03_invalid_times_and_json_are_rejected(self):
        for values in (("8:00", "16:00"), ("17:00", "16:00"), ("08:00", "08:00")):
            with self.assertRaises(NotebookAutomationError):
                save_schedule(self.request, generate=values[0], publish=values[1])
        SystemSetting.objects.create(setting_code="NOTEBOOK_AUTOMATION_TIMES", setting_name="設定",
            setting_category="連絡帳", setting_value="{broken", value_type="JSON")
        with self.assertRaises(NotebookAutomationError):
            schedule_for_day(self.today)

    def test_t04_initial_configuration_takes_effect_tomorrow(self):
        self._save()
        self.assertIsNone(schedule_for_day(self.today))
        self.assertEqual(schedule_for_day(self.today + timedelta(days=1))["generate"], "08:00")
        shown = schedule_display(self.today + timedelta(days=1))
        self.assertEqual(shown["today"]["generate"], "08:00")
        self.assertIsNone(shown["pending"])

    def test_t05_same_day_changes_replace_only_latest_pending_values(self):
        self._save("08:00", "16:00")
        self._save("09:00", "17:00")
        value = json.loads(SystemSetting.objects.get(setting_code="NOTEBOOK_AUTOMATION_TIMES").setting_value)
        self.assertEqual(value["pending"]["generate"], "09:00")
        self.assertIsNone(value["current"])

    def test_t06_non_manager_cannot_change_settings(self):
        self.permission_rows["NOTEBOOK_SYSTEM_SETTING"].manage_permission = "DENY"
        self.permission_rows["NOTEBOOK_SYSTEM_SETTING"].save(update_fields=("manage_permission",))
        with self.assertRaises(NotebookAutomationError):
            self._save()
        self.assertFalse(SystemSetting.objects.filter(setting_code="NOTEBOOK_AUTOMATION_TIMES").exists())

    def test_t07_only_exact_scheduled_minute_claims_a_run(self):
        self._save("08:00", "16:00")
        now = datetime.combine(self.today + timedelta(days=1), time(8, 0), tzinfo=JST)
        with patch("core.services.notebook_automation._attending_users", return_value=iter(())):
            result = execute_scheduled_kind("generate", now=now)
        self.assertTrue(result["started"])
        self.assertEqual(SystemLog.objects.filter(related_info__event="start").count(), 1)

    def test_t08_passed_time_is_not_caught_up(self):
        self._save("08:00", "16:00")
        now = datetime.combine(self.today + timedelta(days=1), time(8, 1), tzinfo=JST)
        self.assertEqual(execute_scheduled_kind("generate", now=now)["reason"], "not_due")

    def test_t09_same_day_and_kind_cannot_start_twice(self):
        now = timezone.now().astimezone(JST)
        self.assertTrue(_claim_run(self.today, "generate", now))
        self.assertIsNone(_claim_run(self.today, "generate", now))

    def test_t10_parallel_start_claim_is_atomic_in_postgresql(self):
        now = timezone.now().astimezone(JST)
        barrier = Barrier(2)
        def claim():
            close_old_connections()
            try:
                barrier.wait()
                return _claim_run(self.today, "publish", now)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: claim(), range(2)))
        self.assertEqual(sum(value is not None for value in results), 1)
        self.assertEqual(SystemLog.objects.filter(related_info__automation_key=f"{self.today}:publish",
                                                   related_info__event="start").count(), 1)

    def test_t11_existing_notebook_is_never_overwritten_or_sent_to_api(self):
        target = self.today + timedelta(days=1)
        Notebook.objects.create(facility_user=self.user, target_date=target, body="既存")
        self._save()
        due = datetime.combine(self.today + timedelta(days=1), time(8, 0), tzinfo=JST)
        with patch("core.services.notebook_automation._attending_users", return_value=iter((self.user,))), \
             patch("core.services.notebook_ai._call_openai") as api:
            result = execute_scheduled_kind("generate", now=due)
        api.assert_not_called()
        self.assertEqual(result["counts"]["excluded"], 1)

    def test_t12_ai_failure_is_recorded_without_partial_notebook(self):
        self._save()
        due = datetime.combine(self.today + timedelta(days=1), time(8, 0), tzinfo=JST)
        with patch("core.services.notebook_automation._attending_users", return_value=iter((self.user,))), \
             patch("core.services.notebook_ai._generate_notebook_draft_for_system_automation", side_effect=RuntimeError):
            result = execute_scheduled_kind("generate", now=due)
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertFalse(Notebook.objects.exists())
        self.assertEqual(SystemLog.objects.filter(related_info__event="result").get().log_level,
                         SystemLog.LogLevel.ERROR)

    def test_t13_unconfirmed_notebook_is_not_an_auto_publish_candidate(self):
        self._activate_today()
        Notebook.objects.create(facility_user=self.user, target_date=self.today, body="下書き")
        with patch("core.services.notebook_automation._attending_users", return_value=iter((self.user,))), \
             patch("core.services.notebooks._publish_notebook_for_system_automation") as publish:
            due = datetime.combine(self.today, time(16, 0), tzinfo=JST)
            result = execute_scheduled_kind("publish", now=due)
        publish.assert_not_called()
        self.assertEqual(result["counts"]["success"], 0)

    def test_t14_vital_mismatch_is_excluded(self):
        self._activate_today()
        notebook = self._confirmed_notebook()
        HealthRecord.objects.filter(facility_user=self.user, target_date=self.today).update(confirmed_temperature=Decimal("37.0"))
        with patch("core.services.notebook_automation._attending_users", return_value=iter((self.user,))):
            due = datetime.combine(self.today, time(16, 0), tzinfo=JST)
            result = execute_scheduled_kind("publish", now=due)
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertEqual(result["counts"]["excluded"], 1)

    def test_t15_system_publish_keeps_snapshot_and_audits_system_actor(self):
        notebook = self._confirmed_notebook()
        result = _publish_notebook_for_system_automation(notebook_id=notebook.pk,
                                                          expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(notebook.confirmer_id, self.staff.pk)
        history = OperationHistory.objects.get(target_entity="No.26", target_record_id=str(notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE)
        self.assertEqual(history.actor_type, OperationHistory.ActorType.SYSTEM)
        self.assertIsNone(history.actor_id)
        self.assertEqual(history.change_details["public_display"]["format"], "project-a-notebook-public-display")

    def test_t16_publication_audit_failure_rolls_back_status(self):
        notebook = self._confirmed_notebook()
        with patch("core.services.notebooks._history", side_effect=RuntimeError("audit")):
            with self.assertRaises(RuntimeError):
                _publish_notebook_for_system_automation(notebook_id=notebook.pk,
                                                          expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)

    def test_t17_started_run_is_not_retried_and_manual_service_remains_available(self):
        notebook = Notebook.objects.create(facility_user=self.user, target_date=self.today, body="職員本文")
        now = timezone.now().astimezone(JST)
        _claim_run(self.today, "generate", now)
        self.assertIsNone(_claim_run(self.today, "generate", now))
        self.assertEqual(Notebook.objects.get(pk=notebook.pk).body, "職員本文")

    def test_t18_a4_displays_schedule_and_latest_result_for_authorized_staff(self):
        self._save()
        self.client = Client()
        self.client.force_login(self.staff)
        response = self.client.get(reverse("notebook-public-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "連絡帳の自動処理時刻")
        self.assertContains(response, "翌日から適用予定")

    def test_t19_system_entry_writes_no_staff_actor(self):
        notebook = _generate_notebook_draft_for_system_automation
        self._health(note="公開特記事項", note_status=HealthRecord.PublishStatus.PUBLISHED)
        with patch("core.services.notebook_ai._call_openai", return_value="模擬下書き"):
            created = notebook(facility_user_id=self.user.pk, target_date=self.today)
        self.assertEqual(created.notebook_status, Notebook.Status.DRAFT)
        self.assertIsNone(created.confirmer_id)
        histories = OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(created.pk))
        self.assertEqual(histories.get().actor_type, OperationHistory.ActorType.SYSTEM)
        self.assertIsNone(histories.get().actor_id)

    def test_t20_manual_staff_publication_still_requires_permission(self):
        notebook = self._confirmed_notebook()
        self.permission_rows["NOTEBOOK_MANAGE"].publish_permission = "DENY"
        self.permission_rows["NOTEBOOK_MANAGE"].save(update_fields=("publish_permission",))
        with self.assertRaises(NotebookOperationError):
            publish_notebook(self.request, notebook_id=notebook.pk,
                             expected_updated_at=notebook.updated_at.isoformat())

    def test_t21_staff_create_entry_keeps_permission_guard(self):
        self.permission_rows["NOTEBOOK_MANAGE"].create_permission = "DENY"
        self.permission_rows["NOTEBOOK_MANAGE"].save(update_fields=("create_permission",))
        from core.services.notebooks import create_notebook
        with self.assertRaises(NotebookOperationError):
            create_notebook(self.request, facility_user_id=self.user.pk, target_date=self.today, body="本文")

    def test_t22_system_entry_is_not_an_http_route(self):
        response = Client().post("/staff/notebook-automation/run/")
        self.assertEqual(response.status_code, 404)

    def test_t23_system_draft_saves_no26_and_system_audit(self):
        self._health()
        with patch("core.services.notebook_ai._call_openai", return_value="AI下書き"):
            notebook = _generate_notebook_draft_for_system_automation(
                facility_user_id=self.user.pk, target_date=self.today,
            )
        history = OperationHistory.objects.get(target_entity="No.26", target_record_id=str(notebook.pk))
        self.assertEqual((history.actor_type, history.actor_id), (OperationHistory.ActorType.SYSTEM, None))

    def test_t24_auto_publish_rejects_unresolved_review(self):
        notebook = self._confirmed_notebook()
        HealthRecord.objects.filter(facility_user=self.user, target_date=self.today).update(
            confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED)
        with self.assertRaises(NotebookOperationError):
            _publish_notebook_for_system_automation(notebook_id=notebook.pk,
                                                      expected_updated_at=notebook.updated_at.isoformat())

    def test_t25_system_publish_uses_common_atomic_transition(self):
        notebook = self._confirmed_notebook()
        with patch("core.services.notebooks._history", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                _publish_notebook_for_system_automation(notebook_id=notebook.pk,
                                                          expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)

    def test_t26_confirming_staff_is_not_replaced(self):
        notebook = self._confirmed_notebook()
        confirmer_id = notebook.confirmer_id
        _publish_notebook_for_system_automation(notebook_id=notebook.pk,
                                                  expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.confirmer_id, confirmer_id)

    def test_t27_no_system_execution_actor_can_be_submitted_to_staff_view(self):
        notebook = self._confirmed_notebook()
        self.permission_rows["NOTEBOOK_MANAGE"].publish_permission = "DENY"
        self.permission_rows["NOTEBOOK_MANAGE"].save(update_fields=("publish_permission",))
        client = Client()
        client.force_login(self.staff)
        response = client.post(
            f"/staff/notebooks/{self.user.pk}/?date={self.today.isoformat()}",
            {"action": "publish", "notebook_id": notebook.pk, "actor_type": "システム",
             "updated_at": notebook.updated_at.isoformat()},
        )
        notebook.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertFalse(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(notebook.pk),
            actor_type=OperationHistory.ActorType.SYSTEM,
        ).exists())

    def test_t28_system_ai_source_keeps_public_data_allowlist(self):
        self._health(note="公開内容", note_status=HealthRecord.PublishStatus.PUBLISHED)
        health = HealthRecord.objects.get(facility_user=self.user, target_date=self.today)
        health.confirmation_comment = "非公開コメント"
        health.confirmation_comment_publish_status = HealthRecord.PublishStatus.PRIVATE
        health.save(update_fields=("confirmation_comment", "confirmation_comment_publish_status"))
        captured = {}
        def fake_call(source):
            captured.update(source)
            return "模擬下書き"
        with patch("core.services.notebook_ai._call_openai", side_effect=fake_call):
            _generate_notebook_draft_for_system_automation(facility_user_id=self.user.pk, target_date=self.today)
        self.assertIn("公開内容", json.dumps(captured, ensure_ascii=False))
        self.assertNotIn("非公開コメント", json.dumps(captured, ensure_ascii=False))

    def _staff_client(self):
        client = Client()
        client.force_login(self.staff)
        return client

    def test_u01_notebook_public_settings_has_independent_url_and_heading(self):
        response = self._staff_client().get(reverse("notebook-public-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1>連絡帳・公開設定</h1>", html=True)
        self.assertEqual(reverse("notebook-public-settings"), "/staff/settings/notebook-public/")

    def test_u02_facility_operation_page_contains_no_notebook_schedule_controls(self):
        response = self._staff_client().get(reverse("facility-operation-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "施設運営設定")
        self.assertContains(response, 'name="sunday"')
        self.assertNotContains(response, "連絡帳の自動処理時刻")
        self.assertNotContains(response, "notebook_automation_action")

    def test_u03_notebook_view_permission_controls_get(self):
        client = self._staff_client()
        self.assertEqual(client.get(reverse("notebook-public-settings")).status_code, 200)
        permission = self.permission_rows["NOTEBOOK_SYSTEM_SETTING"]
        permission.view_permission = "DENY"
        permission.save(update_fields=("view_permission",))
        self.assertEqual(client.get(reverse("notebook-public-settings")).status_code, 403)

    def test_u04_notebook_manage_permission_controls_post(self):
        permission = self.permission_rows["NOTEBOOK_SYSTEM_SETTING"]
        permission.manage_permission = "DENY"
        permission.save(update_fields=("manage_permission",))
        response = self._staff_client().post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "08:00", "publish_time": "16:00",
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SystemSetting.objects.filter(setting_code="NOTEBOOK_AUTOMATION_TIMES").exists())

    def test_u05_facility_operation_only_permission_does_not_grant_notebook_settings(self):
        permission = self.permission_rows["NOTEBOOK_SYSTEM_SETTING"]
        permission.view_permission = "DENY"
        permission.manage_permission = "DENY"
        permission.save(update_fields=("view_permission", "manage_permission"))
        client = self._staff_client()
        self.assertEqual(client.get(reverse("facility-operation-settings")).status_code, 200)
        self.assertEqual(client.get(reverse("notebook-public-settings")).status_code, 403)
        self.assertEqual(client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "08:00", "publish_time": "16:00",
        }).status_code, 403)

    def test_u06_notebook_permission_does_not_grant_facility_operation_settings(self):
        permission = self.permission_rows["FACILITY_OPERATION_SETTING"]
        permission.view_permission = "DENY"
        permission.manage_permission = "DENY"
        permission.save(update_fields=("view_permission", "manage_permission"))
        client = self._staff_client()
        self.assertEqual(client.get(reverse("notebook-public-settings")).status_code, 200)
        self.assertEqual(client.get(reverse("facility-operation-settings")).status_code, 403)

    def test_u07_home_navigation_matches_each_function_view_permission(self):
        client = self._staff_client()
        response = client.get(reverse("staff-home"))
        self.assertContains(response, reverse("facility-operation-settings"))
        self.assertContains(response, reverse("notebook-public-settings"))
        permission = self.permission_rows["NOTEBOOK_SYSTEM_SETTING"]
        permission.view_permission = "DENY"
        permission.save(update_fields=("view_permission",))
        response = client.get(reverse("staff-home"))
        self.assertContains(response, reverse("facility-operation-settings"))
        self.assertNotContains(response, reverse("notebook-public-settings"))
        self.assertEqual(client.get(reverse("notebook-public-settings")).status_code, 403)
        facility_permission = self.permission_rows["FACILITY_OPERATION_SETTING"]
        facility_permission.view_permission = "DENY"
        facility_permission.save(update_fields=("view_permission",))
        response = client.get(reverse("staff-home"))
        self.assertNotContains(response, reverse("facility-operation-settings"))
        self.assertEqual(client.get(reverse("facility-operation-settings")).status_code, 403)

    def test_u08_moved_schedule_confirmation_saves_next_day_value_and_no29(self):
        client = self._staff_client()
        preview = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "07:45", "publish_time": "16:15",
        })
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "自動処理時刻の変更確認")
        preview_id = client.session["notebook_automation_preview"]["preview_id"]
        saved = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "confirm", "confirm_change": "on",
            "notebook_automation_preview_id": preview_id,
        })
        self.assertRedirects(saved, reverse("notebook-public-settings"))
        setting = SystemSetting.objects.get(setting_code="NOTEBOOK_AUTOMATION_TIMES")
        value = json.loads(setting.setting_value)
        self.assertEqual(value["pending"]["generate"], "07:45")
        self.assertEqual(value["pending"]["publish"], "16:15")
        history = OperationHistory.objects.get(target_entity="No.32", target_record_id=str(setting.pk))
        self.assertEqual(history.actor_id, self.staff.pk)

    def test_u13_schedule_preview_conflict_preserves_input_and_requires_fresh_confirmation(self):
        client = self._staff_client()
        first_preview = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "07:30", "publish_time": "16:30",
        })
        preview_id = client.session["notebook_automation_preview"]["preview_id"]
        self._save("08:15", "17:15")
        histories_before_stale_submit = OperationHistory.objects.filter(target_entity="No.32").count()

        stale = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "confirm", "confirm_change": "on",
            "notebook_automation_preview_id": preview_id,
        })
        self.assertEqual(stale.status_code, 200)
        self.assertContains(stale, "確認後に自動処理時刻の設定が変更されています")
        self.assertIsNone(client.session.get("notebook_automation_preview"))
        self.assertContains(stale, 'value="07:30"')
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), histories_before_stale_submit)
        self.assertEqual(json.loads(SystemSetting.objects.get(setting_code="NOTEBOOK_AUTOMATION_TIMES").setting_value)
                         ["pending"]["generate"], "08:15")

        refreshed = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "07:30", "publish_time": "16:30",
        })
        fresh_id = client.session["notebook_automation_preview"]["preview_id"]
        saved = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "confirm", "confirm_change": "on",
            "notebook_automation_preview_id": fresh_id,
        })
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(json.loads(SystemSetting.objects.get(setting_code="NOTEBOOK_AUTOMATION_TIMES").setting_value)
                         ["pending"]["generate"], "07:30")
        self.assertGreater(len(first_preview.content), 0)
        self.assertGreater(len(refreshed.content), 0)

    def test_u14_invalid_time_confirmation_keeps_both_time_inputs(self):
        response = self._staff_client().post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "17:00", "publish_time": "16:00",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "自動公開時刻はAI下書き生成時刻より後にしてください")
        self.assertContains(response, 'value="17:00"')
        self.assertContains(response, 'value="16:00"')

    def test_u15_automation_preview_cancel_keeps_values_and_creates_no_history(self):
        client = self._staff_client()
        client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "07:15", "publish_time": "16:45",
        })
        preview_id = client.session["notebook_automation_preview"]["preview_id"]
        cancelled = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "cancel", "notebook_automation_preview_id": preview_id,
        }, follow=True)
        self.assertEqual(cancelled.status_code, 200)
        self.assertContains(cancelled, 'value="07:15"')
        self.assertContains(cancelled, 'value="16:45"')
        self.assertIsNone(client.session.get("notebook_automation_preview"))
        self.assertFalse(SystemSetting.objects.filter(setting_code="NOTEBOOK_AUTOMATION_TIMES").exists())
        self.assertEqual(OperationHistory.objects.count(), 0)

    def test_u16_schedule_confirmation_requires_matching_session_actor_and_id(self):
        client = self._staff_client()
        client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "07:15", "publish_time": "16:45",
        })
        rejected = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "confirm", "notebook_automation_preview_id": "wrong",
            "confirm_change": "on",
        })
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "確認情報が失効しました")
        self.assertIsNone(client.session.get("notebook_automation_preview"))
        self.assertFalse(SystemSetting.objects.filter(setting_code="NOTEBOOK_AUTOMATION_TIMES").exists())

    def test_u17_save_schedule_rejects_changed_effective_date_before_audit_or_write(self):
        before = schedule_display()
        history_before = OperationHistory.objects.filter(target_entity="No.32").count()
        with self.assertRaises(NotebookAutomationConflict):
            save_schedule(
                self.request, generate="07:15", publish="16:45",
                expected_state=before,
                expected_effective_date=self.today.isoformat(),
            )
        self.assertFalse(SystemSetting.objects.filter(setting_code="NOTEBOOK_AUTOMATION_TIMES").exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.32").count(), history_before)

    def test_u18_schedule_state_change_including_active_flag_is_a_conflict(self):
        client = self._staff_client()
        client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "preview", "generate_time": "07:15", "publish_time": "16:45",
        })
        preview_id = client.session["notebook_automation_preview"]["preview_id"]
        setting = SystemSetting.objects.create(
            setting_code="NOTEBOOK_AUTOMATION_TIMES", setting_name="自動処理時刻",
            setting_category="連絡帳自動処理",
            setting_value=json.dumps({"version": 1, "current": None, "pending": None}),
            value_type="JSON", is_active=False,
        )
        stale = client.post(reverse("notebook-public-settings"), {
            "notebook_automation_action": "confirm", "confirm_change": "on",
            "notebook_automation_preview_id": preview_id,
        })
        self.assertEqual(stale.status_code, 200)
        self.assertContains(stale, "確認後に自動処理時刻の設定が変更されています")
        self.assertFalse(OperationHistory.objects.filter(
            target_entity="No.32", target_record_id=str(setting.pk),
        ).exists())
        setting.refresh_from_db()
        self.assertFalse(setting.is_active)

    def test_u09_public_defaults_section_fails_closed_when_settings_are_missing(self):
        response = self._staff_client().get(reverse("notebook-public-settings"))
        html = response.content.decode()
        match = re.search(r'<section\b[^>]*\bid="daytime-record-public-defaults"[^>]*>(.*?)</section>', html, re.S)
        self.assertIsNotNone(match)
        section = match.group(1)
        self.assertIn("日中記録の公開初期値", section)
        self.assertIn("No.32公開初期値が未登録", section)
        self.assertNotIn("No.18", section)
        self.assertFalse(SystemSetting.objects.exists())
        for control in ("<form", "<input", "<button", "<select", "<textarea", 'type="radio"'):
            self.assertNotIn(control, section)

    def test_u10_legacy_facility_url_rejects_notebook_schedule_post(self):
        response = self._staff_client().post(reverse("facility-operation-settings"), {
            "notebook_automation_action": "preview", "generate_time": "08:00", "publish_time": "16:00",
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SystemSetting.objects.filter(setting_code="NOTEBOOK_AUTOMATION_TIMES").exists())

    def test_u11_facility_operation_get_and_initial_form_remain_available(self):
        response = self._staff_client().get(reverse("facility-operation-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="sunday"')
        self.assertContains(response, 'name="holiday_policy"')
        self.assertContains(response, "初回登録")
        self.assertNotContains(response, "連絡帳・公開設定")

    def test_u12_automation_lock_and_business_services_remain_available(self):
        self._activate_today(generate="08:00", publish="16:00")
        self.assertEqual(schedule_for_day(self.today), {"generate": "08:00", "publish": "16:00"})
        now = timezone.now().astimezone(JST)
        self.assertIsNotNone(_claim_run(self.today, "generate", now))
        self.assertIsNone(_claim_run(self.today, "generate", now))
