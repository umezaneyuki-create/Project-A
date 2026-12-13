from datetime import timedelta
from unittest.mock import patch

from django import forms
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import FunctionPermission, PermissionRole, SystemLog, SystemUser
from .services.family_roles import FAMILY_ROLE_NAME
from .services.system_log_reader import SAFE_ERROR_INFO_FORMAT, make_safe_error_info, safe_error_info_label


class SystemLogReaderTests(TestCase):
    password = "System-Log-Reader-Test-Password-1"

    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="システムログ参照テストロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-SYSLOG000001", password=cls.password,
            permission_role=cls.role, full_name="システムログ参照職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        cls.family_role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        cls.family = SystemUser.objects.create_user(
            login_identifier="PA-FAMILY000001", password=cls.password,
            permission_role=cls.family_role, full_name="テスト家族",
            account_type=SystemUser.AccountType.FAMILY,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )

    def grant(self, business_function, value=FunctionPermission.PermissionValue.ALLOW):
        FunctionPermission.objects.update_or_create(
            permission_role=self.role,
            business_function=business_function,
            defaults={
                "view_permission": value,
                "create_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "edit_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "delete_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "confirm_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "publish_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                "manage_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
            },
        )

    def sign_in(self, user=None):
        self.client.force_login(user or self.staff)

    def log(self, *, level="WARN", when=None, source="test.source", details="test event",
            related=None, error=None):
        return SystemLog.objects.create(
            occurred_at=when or timezone.now(), log_level=level, source=source,
            event_details=details, related_info=related, error_info=error,
        )

    def test_system_log_permission_is_independent_from_operation_history(self):
        self.grant("OPERATION_HISTORY_VIEW")
        self.sign_in()
        denied = self.client.get(reverse("system-log-list"))
        self.assertEqual(denied.status_code, 403)
        self.assertNotContains(self.client.get(reverse("staff-home")), "システムログ")

        self.grant("SYSTEM_LOG_VIEW")
        allowed = self.client.get(reverse("system-log-list"))
        self.assertEqual(allowed.status_code, 200)
        self.assertContains(self.client.get(reverse("staff-home")), "システムログ")

    def test_family_person_and_unpermitted_staff_are_denied(self):
        self.sign_in()
        self.assertEqual(self.client.get(reverse("system-log-list")).status_code, 403)
        self.sign_in(self.family)
        self.assertEqual(self.client.get(reverse("system-log-list")).status_code, 403)

    def test_permission_revocation_blocks_list_and_direct_detail(self):
        self.grant("SYSTEM_LOG_VIEW")
        row = self.log(error=make_safe_error_info("VISIT_SCHEDULE_ERROR"))
        self.sign_in()
        response = self.client.get(reverse("system-log-list"), {"detail": str(row.pk)})
        self.assertEqual(response.status_code, 200)
        self.grant("SYSTEM_LOG_VIEW", FunctionPermission.PermissionValue.DENY)
        denied = self.client.get(reverse("system-log-list"), {"detail": str(row.pk)})
        self.assertEqual(denied.status_code, 403)

    def test_initial_seven_days_and_warn_error_defaults(self):
        self.grant("SYSTEM_LOG_VIEW")
        today = timezone.localdate()
        now = timezone.now()
        self.log(level="WARN", when=now)
        self.log(level="ERROR", when=now - timedelta(days=6))
        self.log(level="INFO", when=now)
        self.log(level="ERROR", when=now - timedelta(days=7))
        self.sign_in()

        response = self.client.get(reverse("system-log-list"))

        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        self.assertEqual(response.context["form"].initial["start_date"], today - timedelta(days=6))
        self.assertEqual(response.context["form"].initial["end_date"], today)
        self.assertEqual(response.context["form"].initial["log_levels"], ["WARN", "ERROR"])
        self.assertIsInstance(response.context["form"].fields["log_levels"].widget, forms.CheckboxSelectMultiple)
        self.assertContains(response, 'type="checkbox" name="log_levels" value="INFO"')

    def test_info_search_and_combined_filters(self):
        self.grant("SYSTEM_LOG_VIEW")
        today = timezone.localdate()
        match = self.log(level="INFO", source="core.alpha", details="target event")
        warn_match = self.log(level="WARN", source="core.alpha", details="target event")
        self.log(level="INFO", source="core.beta", details="target event")
        self.sign_in()

        response = self.client.get(reverse("system-log-list"), {
            "start_date": today.isoformat(), "end_date": today.isoformat(),
            "log_levels": ["INFO"], "source": "alpha", "system_log_id": str(match.pk),
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertEqual(response.context["page_obj"].object_list[0].pk, match.pk)

        warn_only = self.client.get(reverse("system-log-list"), {
            "start_date": today.isoformat(), "end_date": today.isoformat(),
            "log_levels": ["WARN"], "source": "alpha",
        })
        self.assertEqual(warn_only.context["page_obj"].paginator.count, 1)
        self.assertEqual(warn_only.context["page_obj"].object_list[0].pk, warn_match.pk)

    def test_invalid_date_reverse_and_id_do_not_query(self):
        self.grant("SYSTEM_LOG_VIEW")
        self.sign_in()
        with patch("core.views.system_logs_for_search") as search:
            for params in (
                {"start_date": "not-a-date", "end_date": ""},
                {"start_date": "2026-11-17", "end_date": "2026-11-16"},
                {"system_log_id": "not-an-id"},
            ):
                response = self.client.get(reverse("system-log-list"), params)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["search_valid"])
            search.assert_not_called()

    def test_ordering_pagination_and_filter_retention(self):
        self.grant("SYSTEM_LOG_VIEW")
        when = timezone.now()
        rows = [self.log(level="WARN", when=when, source="batch") for _ in range(51)]
        self.sign_in()
        filters = {"start_date": "", "end_date": "", "log_levels": ["WARN"], "source": "batch"}

        first = self.client.get(reverse("system-log-list"), filters)
        second = self.client.get(reverse("system-log-list"), {**filters, "page": "2"})

        self.assertEqual(first.context["page_obj"].paginator.count, 51)
        self.assertEqual(len(first.context["page_obj"].object_list), 50)
        self.assertEqual(len(second.context["page_obj"].object_list), 1)
        first_ids = [item.pk for item in first.context["page_obj"].object_list]
        self.assertEqual(first_ids, sorted(first_ids))
        self.assertIn("source=batch", first.context["page_urls"][2])
        self.assertEqual(second.context["page_obj"].object_list[0].pk, max(row.pk for row in rows))
        self.assertIn("source=batch", first.context["next_page_url"])
        self.assertIn("log_levels=WARN", first.context["next_page_url"])
        self.assertIn("page=1", second.context["previous_page_url"])
        self.assertContains(first, 'aria-label="検索結果のページ切替（上）"')
        self.assertContains(first, 'aria-label="検索結果のページ切替（下）"')
        self.assertContains(first, 'class="sl-page-number is-current" href="/staff/system-logs/?')
        self.assertContains(first, 'class="sl-page-number" href="/staff/system-logs/?')
        self.assertEqual(first.content.decode().count('>2</a>'), 2)
        self.assertEqual(first.content.decode().count('>1</a>'), 2)
        self.assertEqual(second.content.decode().count('aria-current="page"'), 2)
        self.assertIn('page=2', first.content.decode())
        self.assertIn('page=2', second.content.decode())
        self.assertEqual(first.content.decode().count('ページ 1 / 2'), 2)
        self.assertEqual(second.content.decode().count('ページ 2 / 2'), 2)
        self.assertEqual(first.content.decode().count('sl-pagination-control is-disabled" aria-disabled="true">前へ'), 2)
        self.assertEqual(second.content.decode().count('sl-pagination-control is-disabled" aria-disabled="true">次へ'), 2)
        self.assertContains(first, "1〜50件目を表示（全51件）")
        self.assertContains(second, "51〜51件目を表示（全51件）")
        self.assertEqual(first.content.decode().count("<tr>"), 51)
        self.assertEqual(second.content.decode().count("<tr>"), 2)

    def test_detail_is_rendered_in_modal_and_keeps_current_page_filters(self):
        self.grant("SYSTEM_LOG_VIEW")
        when = timezone.now()
        rows = [self.log(level="WARN", when=when, source="batch") for _ in range(51)]
        self.sign_in()
        filters = {"start_date": "", "end_date": "", "log_levels": ["WARN"], "source": "batch", "page": "2"}

        response = self.client.get(reverse("system-log-list"), {**filters, "detail": str(rows[-1].pk)})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["detail"])
        self.assertContains(response, '<dialog class="sr-dialog sr-dialog--wide sl-detail-dialog"')
        detail_url = response.context["detail_urls"][rows[-1].pk]
        for value in ("page=2", "log_levels=WARN", "source=batch"):
            self.assertIn(value, detail_url)
        self.assertIsNone(response.context["next_page_url"])
        self.assertIn("page=1", response.context["previous_page_url"])

    def test_null_attributes_render_as_dash_and_error_formats_are_fail_closed(self):
        self.grant("SYSTEM_LOG_VIEW")
        safe = self.log(level="ERROR", related=None, error=make_safe_error_info("HOLIDAY_IMPORT_ERROR"))
        old = self.log(level="ERROR", error={"exception_type": "LegacyError", "message": "legacy secret"})
        unknown = self.log(level="ERROR", error={"format": SAFE_ERROR_INFO_FORMAT, "code": "UNKNOWN"})
        self.sign_in()

        response = self.client.get(reverse("system-log-list"), {"start_date": "", "end_date": "", "detail": str(safe.pk)})
        old_response = self.client.get(reverse("system-log-list"), {"start_date": "", "end_date": "", "detail": str(old.pk)})
        unknown_response = self.client.get(reverse("system-log-list"), {"start_date": "", "end_date": "", "detail": str(unknown.pk)})

        self.assertContains(response, "祝日CSV処理のエラー（HOLIDAY_IMPORT_ERROR）")
        self.assertContains(response, "data-system-log-dialog")
        self.assertContains(response, "関連情報</dt><dd>－")
        self.assertContains(old_response, "安全性未確認のため詳細非表示")
        self.assertNotContains(old_response, "legacy secret")
        self.assertContains(unknown_response, "安全性未確認のため詳細非表示")

    def test_html_and_json_are_rendered_as_escaped_text(self):
        self.grant("SYSTEM_LOG_VIEW")
        payload = "<script>alert(1)</script>"
        row = self.log(details=payload, source=payload, related={"payload": payload},
                       error=make_safe_error_info("FACILITY_OPERATION_ERROR"))
        self.sign_in()

        response = self.client.get(reverse("system-log-list"), {"start_date": "", "end_date": "", "detail": str(row.pk)})

        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "施設運営設定処理のエラー（FACILITY_OPERATION_ERROR）")

    def test_zero_results_and_query_failure_are_distinct(self):
        self.grant("SYSTEM_LOG_VIEW")
        self.sign_in()
        empty = self.client.get(reverse("system-log-list"), {"start_date": "", "end_date": "", "system_log_id": "999999"})
        self.assertContains(empty, "該当するログはありません")

        with patch("core.views.system_logs_for_search", side_effect=RuntimeError("internal database details")):
            failed = self.client.get(reverse("system-log-list"), {"start_date": "", "end_date": ""})
        self.assertContains(failed, "システムログを取得できませんでした")
        self.assertNotContains(failed, "internal database details")

    def test_read_only_view_rejects_post(self):
        self.grant("SYSTEM_LOG_VIEW")
        self.sign_in()
        response = self.client.post(reverse("system-log-list"), {"delete": "1"})
        self.assertEqual(response.status_code, 405)
        self.assertEqual(SystemLog.objects.count(), 0)

    def test_safe_error_format_rejects_old_unknown_and_tampered_values(self):
        safe = make_safe_error_info("VISIT_SCHEDULE_ERROR")
        self.assertEqual(safe, {"format": SAFE_ERROR_INFO_FORMAT, "code": "VISIT_SCHEDULE_ERROR"})
        self.assertIn("VISIT_SCHEDULE_ERROR", safe_error_info_label(safe))
        self.assertIsNone(safe_error_info_label({"exception_type": "Error", "message": "secret"}))
        self.assertIsNone(safe_error_info_label({"format": SAFE_ERROR_INFO_FORMAT, "code": "UNKNOWN"}))
        self.assertIsNone(safe_error_info_label({"format": SAFE_ERROR_INFO_FORMAT, "code": "VISIT_SCHEDULE_ERROR", "message": "secret"}))
        with self.assertRaises(ValueError):
            make_safe_error_info("<script>secret</script>")

    def test_each_approved_writer_discards_exception_text(self):
        from .services import facility_operations, holiday_import, visit_schedule

        secret_values = ("mock-password-secret", "mock-token-secret", "mock-personal-info",
                         "SELECT * FROM private_table WHERE token='mock-sql-secret'")
        exception = RuntimeError(" | ".join(secret_values))
        visit_schedule.log_recheck_failure(exception)
        holiday_import._write_log(SystemLog.LogLevel.ERROR, "holiday failed", run_id="test-run",
                                  related={"phase": "preview"}, error=exception)
        facility_operations._operation_log(SystemLog.LogLevel.ERROR, "facility failed", actor=self.staff,
                                           data={"action": "test"}, error=exception)

        rows = list(SystemLog.objects.order_by("pk"))
        self.assertEqual([row.error_info["code"] for row in rows], [
            "VISIT_SCHEDULE_ERROR", "HOLIDAY_IMPORT_ERROR", "FACILITY_OPERATION_ERROR",
        ])
        for row in rows:
            self.assertEqual(set(row.error_info), {"format", "code"})
            serialized = str(row.error_info)
            for secret in secret_values:
                self.assertNotIn(secret, serialized)
