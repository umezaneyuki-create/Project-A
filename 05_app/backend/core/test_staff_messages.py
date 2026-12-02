"""25-3 staff message queue, history, autosave, and response workflow tests."""

from datetime import date

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS
from core.models import (
    ContactMessage, ContactMessageDraft, FacilityUser, FunctionPermission,
    OperationHistory, PermissionRole, SystemUser,
)
from core.services.contact_messages import create_message_draft, send_message_draft_batch
from core.services.family_roles import FAMILY_ROLE_NAME, expected_family_permission_values
from core.views import _staff_recipient_rows


BACKEND = "core.services.staff_authentication.StaffAuthenticationBackend"
PASSWORD = "Staff-Messages-Test-Password-25-3"


@override_settings(AUTHENTICATION_BACKENDS=[BACKEND])
class StaffMessageViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.family_role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.bulk_create([
            FunctionPermission(permission_role=cls.family_role, business_function=code,
                               **expected_family_permission_values(code))
            for code in APPLICABLE_OPERATIONS
        ])
        cls.staff_role = PermissionRole.objects.create(
            role_name="25-3連絡職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.create(
            permission_role=cls.staff_role, business_function="MESSAGE_MANAGE",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-25STAFF00001", password=PASSWORD, full_name="試験職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=cls.staff_role,
        )

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.staff)
        self.facility_user = self.make_facility_user("対象利用者")
        self.family = self.make_family(self.facility_user, "PA-25FAMILY0001")
        self.other_facility_user = self.make_facility_user("別利用者")
        self.other_family = self.make_family(self.other_facility_user, "PA-25FAMILY0002")

    @staticmethod
    def make_facility_user(name):
        return FacilityUser.objects.create(
            full_name=name, name_kana="カクウ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )

    def make_family(self, facility_user, identifier):
        return SystemUser.objects.create_user(
            login_identifier=identifier, password=PASSWORD, permission_role=self.family_role,
            facility_user=facility_user, full_name="架空家族",
            account_type=SystemUser.AccountType.FAMILY,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            auto_disable_setting=SystemUser.AutoDisableSetting.UNDETERMINED,
        )

    def incoming(self, facility_user=None, *, body="家族からの連絡",
                 status=ContactMessage.ResponseStatus.UNHANDLED):
        return ContactMessage.objects.create(
            facility_user=facility_user or self.facility_user, sender=self.family,
            message_type=ContactMessage.MessageType.GENERAL, content=body,
            response_status=status,
            confirmation_status=None, confirmed_at=None, sent_at=timezone.now(),
        )

    def test_queue_scopes_received_sent_and_drafts_and_keeps_family_unconfirmed(self):
        inbox = self.incoming()
        other = self.incoming(self.other_facility_user, body="他利用者の連絡")
        sent = ContactMessage.objects.create(
            facility_user=self.facility_user, sender=self.staff,
            message_type=ContactMessage.MessageType.GENERAL, content="施設からの連絡",
            response_status=None, confirmation_status=ContactMessage.ConfirmationStatus.UNCONFIRMED,
            confirmed_at=None, sent_at=timezone.now(),
        )
        own_draft = create_message_draft(
            type("Request", (), {"user": self.staff})(),
            content="自分の下書き", facility_user_id=self.facility_user.pk,
        )
        response = self.client.get("/staff/messages/?tab=inbox")
        self.assertContains(response, str(inbox.pk))
        response = self.client.get("/staff/messages/?tab=sent")
        self.assertContains(response, "施設からの連絡")
        self.assertNotContains(response, "家族からの連絡")
        self.assertEqual(sent.confirmation_status, ContactMessage.ConfirmationStatus.UNCONFIRMED)
        response = self.client.get("/staff/messages/?tab=drafts")
        self.assertContains(response, "自分の下書き")
        self.assertNotContains(response, "他利用者の連絡")
        self.assertTrue(ContactMessage.objects.filter(pk=inbox.pk).exists())
        self.assertTrue(ContactMessage.objects.filter(pk=other.pk).exists())
        self.assertTrue(ContactMessageDraft.objects.filter(pk=own_draft.pk).exists())

    def test_single_recipient_composer_hides_history_and_returns_to_filtered_selection(self):
        source = self.incoming(body="返信元全文をここで確認")
        return_to = "/staff/messages/?tab=inbox&ordering=oldest"
        filtered = self.client.get(
            f"/staff/messages/users/{self.facility_user.pk}/",
            {"sender": "架空家族", "response_status": "未対応", "from": timezone.localdate().isoformat(),
             "to": timezone.localdate().isoformat(), "ordering": "oldest", "message": source.pk,
             "return_to": return_to},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "新規連絡")
        self.assertContains(filtered, "data-history-url=")

        reply_draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="返信本文",
            facility_user_id=self.facility_user.pk, reply_to_message_id=source.pk,
        )
        composer = self.client.get(
            f"/staff/messages/users/{self.facility_user.pk}/",
            {"draft": reply_draft.pk, "sender": "架空家族", "response_status": "未対応",
             "from": timezone.localdate().isoformat(), "to": timezone.localdate().isoformat(), "ordering": "oldest",
             "message": source.pk, "return_to": return_to},
        )
        self.assertEqual(composer.status_code, 200)
        self.assertContains(composer, "<h1>返信</h1>", html=True)
        self.assertContains(composer, "対象利用者・送信先：対象利用者")
        self.assertContains(composer, "返信元全文をここで確認")
        self.assertContains(composer, 'id="save-status"')
        self.assertContains(composer, 'data-autosave="/staff/messages/drafts/autosave/"')
        self.assertNotContains(composer, "履歴を絞り込む")
        self.assertNotContains(composer, "メッセージ履歴")
        self.assertNotContains(composer, 'class="mx-nav"')
        self.assertContains(composer, "sender=%E6%9E%B6%E7%A9%BA%E5%AE%B6%E6%97%8F")
        self.assertContains(composer, "response_status=%E6%9C%AA%E5%AF%BE%E5%BF%9C")
        self.assertContains(composer, "ordering=oldest")
        self.assertContains(composer, "tab=inbox")

    def test_new_single_recipient_composer_has_no_reply_source_and_keeps_existing_controls(self):
        response = self.client.get(
            f"/staff/messages/users/{self.facility_user.pk}/?compose=1"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1>新規連絡</h1>", html=True)
        self.assertContains(response, "下書きを保存")
        self.assertContains(response, "送信")
        self.assertNotContains(response, "返信元のメッセージ")
        self.assertNotContains(response, "履歴を絞り込む")
        self.assertNotContains(response, "メッセージ履歴")

    def test_message_queue_visual_controls_match_tab_and_preserve_search_values(self):
        self.incoming(body="A2-3表示確認")
        response = self.client.get("/staff/messages/", {
            "tab": "inbox", "status": "未対応", "facility_user_name": self.facility_user.full_name,
            "ordering": "oldest",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "core/staff-message/staff-message-theme.css?v=1.3")
        self.assertContains(response, 'class="sm-search-input"')
        self.assertContains(response, 'class="sm-tab is-active"')
        self.assertContains(response, 'aria-current="page"')
        self.assertContains(response, 'name="facility_user_name" value="%s"' % self.facility_user.full_name)
        self.assertContains(response, "利用者名を入力")
        self.assertContains(response, "sm-filter-status--inbox")
        self.assertContains(response, "A2-3表示確認")
        self.assertContains(response, "sm-message-row is-unhandled")
        self.assertContains(response, "sm-state--warm")

    def test_empty_draft_queue_shows_specific_empty_state_and_only_effective_filter(self):
        response = self.client.get("/staff/messages/?tab=drafts")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "下書きはありません")
        self.assertContains(response, 'name="ordering"')
        self.assertNotContains(response, 'name="facility_user_name"')
        self.assertNotContains(response, 'name="start_date"')
        self.assertNotContains(response, 'name="end_date"')

    def test_recipient_picker_has_fixed_selection_bar_and_disables_zero_recipient_submit(self):
        response = self.client.get("/staff/messages/new/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "core/staff-message/staff-message-theme.css?v=1.3")
        self.assertContains(response, 'class="sm-search-input"')
        self.assertContains(response, 'class="sm-recipient-bar"')
        self.assertContains(response, 'id="selected-count"')
        self.assertContains(response, 'id="create-selected" disabled')

    def test_inbox_search_uses_target_user_name_not_family_sender_name(self):
        terada = self.make_facility_user("寺田デモ子")
        family = self.make_family(terada, "PA-25FAMILY0003")
        ContactMessage.objects.create(
            facility_user=terada, sender=family,
            message_type=ContactMessage.MessageType.GENERAL, content="寺田向けの連絡",
            response_status=ContactMessage.ResponseStatus.UNHANDLED,
            confirmation_status=None, confirmed_at=None, sent_at=timezone.now(),
        )

        response = self.client.get("/staff/messages/", {
            "tab": "inbox", "facility_user_name": "寺田",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "寺田向けの連絡")
        self.assertContains(response, "寺田デモ子")

        sender_match = self.client.get("/staff/messages/", {
            "tab": "inbox", "facility_user_name": family.full_name,
        })
        self.assertEqual(sender_match.status_code, 200)
        self.assertNotContains(sender_match, "寺田向けの連絡")

    def test_inbox_user_name_search_keeps_empty_state_when_no_recipient_matches(self):
        self.incoming(body="別名の連絡")
        response = self.client.get("/staff/messages/", {
            "tab": "inbox", "facility_user_name": "該当なし",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "条件に合う記録はありません")
        self.assertNotContains(response, "別名の連絡")

    def test_new_multiple_recipient_flow_autosaves_sends_and_groups_sent_list(self):
        response = self.client.post("/staff/messages/new/", {
            "action": "create_draft", "facility_user_ids": [str(self.facility_user.pk),
                                                                str(self.other_facility_user.pk)],
        })
        self.assertEqual(response.status_code, 302)
        draft_id = int(response["Location"].split("draft=")[1])
        draft = ContactMessageDraft.objects.get(pk=draft_id)
        self.assertEqual(draft.recipients.count(), 2)
        response = self.client.post("/staff/messages/drafts/autosave/", {
            "draft_id": draft.pk, "content": "一斉連絡本文",
            "expected_last_updated_at": draft.last_updated_at.isoformat(),
            "facility_user_ids": [str(self.facility_user.pk), str(self.other_facility_user.pk)],
        })
        self.assertEqual(response.status_code, 200)
        draft.refresh_from_db()
        rejected = self.client.post("/staff/messages/new/", {
            "action": "send", "draft_id": draft.pk, "content": "画面未保存の別本文",
            "facility_user_ids": [str(self.facility_user.pk), str(self.other_facility_user.pk)],
        })
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "先に保存してください")
        self.assertEqual(ContactMessage.objects.filter(sender=self.staff).count(), 0)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        response = self.client.post("/staff/messages/new/", {
            "action": "send", "draft_id": draft.pk, "content": "一斉連絡本文",
            "facility_user_ids": [str(self.facility_user.pk), str(self.other_facility_user.pk)],
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "送信成功 2件")
        sent = ContactMessage.objects.filter(sender=self.staff).order_by("facility_user_id")
        self.assertEqual(sent.count(), 2)
        self.assertEqual(set(sent.values_list("broadcast_group_id", flat=True)), {str(draft.pk)})
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        response = self.client.get("/staff/messages/?tab=sent")
        self.assertContains(response, "ほか1名")
        self.assertContains(response, "確認済み 0/2")
        self.assertContains(response, "一斉送信の詳細")
        self.assertContains(response, 'data-dialog="broadcast-1"')
        self.assertContains(response, 'class="sm-recipient-group sm-recipient-group--unconfirmed"')
        family_client = Client()
        self.assertEqual(family_client.post("/family/login/", {
            "login_identifier": self.family.login_identifier, "password": PASSWORD,
        }).status_code, 302)
        family_message = sent.get(facility_user=self.facility_user)
        self.assertContains(family_client.get("/family/messages/"), "一斉連絡本文")
        self.assertEqual(family_client.get(f"/family/messages/{family_message.pk}/").status_code, 200)
        family_message.refresh_from_db()
        self.assertEqual(family_message.confirmation_status, ContactMessage.ConfirmationStatus.CONFIRMED)

    def test_partial_broadcast_one_remaining_keeps_group_and_retries_from_broadcast_page(self):
        request = type("Request", (), {"user": self.staff})()
        draft = create_message_draft(
            request, content="部分成功後の再送本文",
            facility_user_ids=[self.facility_user.pk, self.other_facility_user.pk],
        )
        self.other_family.account_status = SystemUser.AccountStatus.DISABLED
        self.other_family.save(update_fields=("account_status",))
        first = send_message_draft_batch(request, draft.pk, submitted_content=draft.content)
        self.assertEqual(len(first["succeeded"]), 1)
        self.assertEqual(len(first["failed"]), 1)
        first_message = ContactMessage.objects.get(sender=self.staff)
        first_message.confirmation_status = ContactMessage.ConfirmationStatus.CONFIRMED
        first_message.confirmed_at = timezone.now()
        first_message.save(update_fields=("confirmation_status", "confirmed_at"))
        self.assertContains(self.client.get("/staff/messages/?tab=sent"), "確認済み 1/1")

        drafts_page = self.client.get("/staff/messages/?tab=drafts")
        self.assertContains(drafts_page, f"/staff/messages/new/?draft={draft.pk}")
        self.assertNotContains(drafts_page, "下書きを削除")
        self.assertEqual(self.client.post(f"/staff/messages/drafts/{draft.pk}/delete/").status_code, 404)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        remaining_id = draft.recipients.get().facility_user_id
        individual_attempt = self.client.post(f"/staff/messages/users/{remaining_id}/", {
            "action": "final_send", "draft_id": draft.pk, "content": draft.content,
        })
        self.assertEqual(individual_attempt.status_code, 200)
        self.assertEqual(ContactMessage.objects.filter(sender=self.staff).count(), 1)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

        compose = self.client.get(f"/staff/messages/new/?draft={draft.pk}")
        self.assertEqual(compose.status_code, 200)
        self.assertContains(compose, "未送信宛先へ再送を確定")
        self.other_family.account_status = SystemUser.AccountStatus.ENABLED
        self.other_family.save(update_fields=("account_status",))
        retry = self.client.post("/staff/messages/new/", {
            "action": "send", "draft_id": draft.pk, "content": draft.content,
            "facility_user_ids": [str(remaining_id)],
        })
        self.assertContains(retry, "送信成功 1件")
        messages = ContactMessage.objects.filter(sender=self.staff).order_by("pk")
        self.assertEqual(messages.count(), 2)
        self.assertEqual(set(messages.values_list("broadcast_group_id", flat=True)), {str(draft.pk)})
        self.assertContains(self.client.get("/staff/messages/?tab=sent"), "確認済み 1/2")

    def test_unsubmitted_multi_recipient_draft_can_be_deleted_from_both_screens(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="削除対象",
            facility_user_ids=[self.facility_user.pk, self.other_facility_user.pk],
        )
        drafts_page = self.client.get("/staff/messages/?tab=drafts")
        self.assertContains(drafts_page, "下書きを削除")
        self.assertContains(drafts_page, "confirm(")
        compose = self.client.get(f"/staff/messages/new/?draft={draft.pk}")
        self.assertContains(compose, "下書きを削除")
        self.assertContains(compose, "confirm(")
        response = self.client.post(f"/staff/messages/drafts/{draft.pk}/delete/")
        self.assertRedirects(response, "/staff/messages/?tab=drafts")
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertFalse(draft.recipients.exists())
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.33", target_record_id=str(draft.pk),
        ).count(), 2)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.34").count(), 4)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.34", operation_type=OperationHistory.OperationType.RELATION_DELETE,
        ).count(), 2)

    def test_recipient_picker_filters_actual_visit_date(self):
        # With no applicable weekly attendance plan, this date is not a planned visit.
        response = self.client.get("/staff/messages/new/", {"visit_date": "2026-11-16"})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.facility_user.full_name)
        self.assertNotContains(response, self.other_facility_user.full_name)

    def test_staff_home_link_requires_message_view_permission(self):
        response = self.client.get("/staff/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/staff/messages/")
        permission = FunctionPermission.objects.get(permission_role=self.staff_role,
                                                     business_function="MESSAGE_MANAGE")
        permission.view_permission = "DENY"
        permission.save(update_fields=("view_permission",))
        response = self.client.get("/staff/")
        self.assertNotContains(response, "/staff/messages/")
        self.assertEqual(self.client.get("/staff/messages/").status_code, 403)

    def test_family_account_cannot_open_staff_message_routes(self):
        family_client = Client()
        response = family_client.post("/family/login/", {
            "login_identifier": self.family.login_identifier, "password": PASSWORD,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(family_client.get("/staff/messages/").status_code, 403)

    def test_ended_facility_user_can_be_sent_when_account_is_exempt(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="送信予定",
            facility_user_id=self.facility_user.pk,
        )
        other_staff = SystemUser.objects.create_user(
            login_identifier="PA-25STAFF00002", password=PASSWORD, full_name="別職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.staff_role,
        )
        other_client = Client()
        other_client.force_login(other_staff)
        self.assertEqual(other_client.get(
            f"/staff/messages/users/{self.facility_user.pk}/?draft={draft.pk}"
        ).status_code, 404)
        self.facility_user.end_date = date(2025, 1, 1)
        self.facility_user.save(update_fields=("end_date",))
        self.family.auto_disable_exempt = True
        self.family.save(update_fields=("auto_disable_exempt",))
        selection = self.client.get("/staff/messages/new/")
        self.assertContains(selection, "利用終了")
        self.assertContains(selection, "送信可能")
        response = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/", {
            "action": "final_send", "draft_id": draft.pk, "content": "送信予定",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(ContactMessage.objects.filter(sender=self.staff, facility_user=self.facility_user).exists())
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

    def test_expired_or_disabled_family_account_still_cannot_be_sent_to(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="送信予定",
            facility_user_id=self.facility_user.pk,
        )
        self.family.account_status = SystemUser.AccountStatus.DISABLED
        self.family.save(update_fields=("account_status",))
        response = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/", {
            "action": "final_send", "draft_id": draft.pk, "content": "送信予定",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ContactMessage.objects.filter(sender=self.staff).exists())
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

        expired_user = self.make_facility_user("期限切れ利用者")
        expired_user.end_date = date(2026, 11, 13)
        expired_user.save(update_fields=("end_date",))
        expired_family = self.make_family(expired_user, "PA-25FAMILY0003")
        expired_family.auto_disable_setting = SystemUser.AutoDisableSetting.ON
        expired_family.auto_disable_grace_days = 1
        expired_family.save(update_fields=("auto_disable_setting", "auto_disable_grace_days"))
        expired_draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="期限切れ宛送信",
            facility_user_id=expired_user.pk,
        )
        self.assertFalse(any(row["sendable"] for row in _staff_recipient_rows()
                             if row["facility_user"].pk == expired_user.pk))
        response = self.client.post(f"/staff/messages/users/{expired_user.pk}/", {
            "action": "final_send", "draft_id": expired_draft.pk, "content": "期限切れ宛送信",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ContactMessage.objects.filter(sender=self.staff, facility_user=expired_user).exists())
        self.assertTrue(ContactMessageDraft.objects.filter(pk=expired_draft.pk).exists())

    def test_a2_4_status_filter_scopes_to_matching_inbound_and_all_keeps_mixed_history(self):
        unhandled = self.incoming(body="未対応受信")
        in_progress = self.incoming(body="対応中受信", status=ContactMessage.ResponseStatus.IN_PROGRESS)
        completed = self.incoming(body="対応済み受信", status=ContactMessage.ResponseStatus.COMPLETED)
        outgoing = ContactMessage.objects.create(
            facility_user=self.facility_user, sender=self.staff,
            message_type=ContactMessage.MessageType.GENERAL, content="施設送信",
            response_status=None, confirmation_status=ContactMessage.ConfirmationStatus.UNCONFIRMED,
            confirmed_at=None, sent_at=timezone.now(),
        )
        for selected, expected, hidden in (
            ("未対応", "未対応受信", ("対応中受信", "対応済み受信", "施設送信")),
            ("対応中", "対応中受信", ("未対応受信", "対応済み受信", "施設送信")),
            ("対応済み", "対応済み受信", ("未対応受信", "対応中受信", "施設送信")),
        ):
            response = self.client.get(
                f"/staff/messages/users/{self.facility_user.pk}/?response_status={selected}"
            )
            self.assertContains(response, expected)
            for body in hidden:
                self.assertNotContains(response, body)
        response = self.client.get(f"/staff/messages/users/{self.facility_user.pk}/")
        for body in ("未対応受信", "対応中受信", "対応済み受信", "施設送信"):
            self.assertContains(response, body)
        self.assertEqual(ContactMessage.objects.filter(pk__in=(unhandled.pk, in_progress.pk,
                         completed.pk, outgoing.pk)).count(), 4)

    def test_a2_4_shows_hidden_message_and_does_not_change_family_confirmation(self):
        message = self.incoming()
        message.hidden_by_family = True
        message.save(update_fields=("hidden_by_family",))
        response = self.client.get(f"/staff/messages/users/{self.facility_user.pk}/?message={message.pk}")
        self.assertContains(response, "家族からの連絡")
        self.assertIsNone(ContactMessage.objects.get(pk=message.pk).confirmed_at)
        self.assertIsNone(ContactMessage.objects.get(pk=message.pk).confirmation_status)

    def test_status_change_is_audited_without_touching_confirmation(self):
        message = self.incoming()
        return_to = "/staff/messages/?tab=inbox&status=%E6%9C%AA%E5%AF%BE%E5%BF%9C&ordering=oldest"
        response = self.client.post(f"/staff/messages/{message.pk}/status/", {
            "response_status": ContactMessage.ResponseStatus.IN_PROGRESS,
            "return_to": return_to,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], return_to)
        message.refresh_from_db()
        self.assertEqual(message.response_status, ContactMessage.ResponseStatus.IN_PROGRESS)
        self.assertIsNone(message.confirmed_at)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.28",
                         target_record_id=str(message.pk),
                         operation_type=OperationHistory.OperationType.STATUS_CHANGE).count(), 1)

    def test_user_history_back_link_defaults_to_message_list_and_staff_home(self):
        response = self.client.get(f"/staff/messages/users/{self.facility_user.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["return_to"], "/staff/messages/")
        self.assertContains(response, 'href="/staff/messages/"')
        self.assertContains(response, 'href="/staff/">職員ページへ戻る</a>')
        self.assertContains(response, "core/message-experience.css?v=1.3")
        self.assertContains(response, 'class="staff-notebook staff-message-page mx-theme mx-theme--staff"')
        self.assertContains(response, "履歴を絞り込む")

    def test_user_history_opens_selected_message_inside_its_card(self):
        first = self.incoming(body="選択した本文をカード内に表示")
        self.incoming(body="別カードは閉じたまま")
        return_to = "/staff/messages/?tab=inbox&status=未対応&ordering=oldest"
        response = self.client.get(
            f"/staff/messages/users/{self.facility_user.pk}/",
            {"message": first.pk, "sender": "家族", "response_status": "未対応",
             "from": "2026-01-01", "to": "2026-12-31", "ordering": "oldest",
             "return_to": return_to},
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(f'data-message-id="{first.pk}" open', html)
        self.assertEqual(html.count(" data-message-id="), 2)
        self.assertEqual(html.count(" open>"), 1)
        self.assertContains(response, "選択した本文をカード内に表示")
        self.assertContains(response, "mx-detail-toggle")
        self.assertContains(response, "閉じる")
        self.assertContains(response, "mx-search-field")
        self.assertContains(response, 'name="response_status" value="対応中"')

    def test_user_history_back_link_preserves_safe_list_filters(self):
        self.incoming(body="検索条件引継ぎ確認")
        today = timezone.localdate()
        month_start = today.replace(day=1)
        queue = self.client.get("/staff/messages/", {
            "tab": "inbox", "status": "未対応", "facility_user_name": self.facility_user.full_name,
            "start_date": month_start.isoformat(), "end_date": today.isoformat(), "ordering": "oldest",
        })
        self.assertEqual(queue.status_code, 200)
        self.assertContains(queue, "検索条件引継ぎ確認")
        return_to = queue.context["return_to"]
        response = self.client.get(
            f"/staff/messages/users/{self.facility_user.pk}/",
            {"return_to": return_to},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["return_to"], return_to)
        self.assertContains(response, "メッセージ一覧へ戻る")

    def test_user_history_rejects_external_or_nested_return_targets(self):
        for unsafe in (
            "https://example.invalid/staff/messages/",
            "//example.invalid/staff/messages/",
            "/staff/messages/../../family/",
            "/staff/messages/%2e%2e/family/",
        ):
            with self.subTest(unsafe=unsafe):
                response = self.client.get(
                    f"/staff/messages/users/{self.facility_user.pk}/",
                    {"return_to": unsafe},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["return_to"], "/staff/messages/")

    def test_autosave_uses_version_and_rejects_stale_overwrite(self):
        data = {"facility_user_id": self.facility_user.pk, "content": "最初の本文"}
        response = self.client.post("/staff/messages/drafts/autosave/", data)
        self.assertEqual(response.status_code, 200, response.content)
        saved = response.json()
        draft = ContactMessageDraft.objects.get(pk=saved["draft_id"])
        stale_version = saved["last_updated_at"]
        response = self.client.post("/staff/messages/drafts/autosave/", {
            "draft_id": draft.pk, "facility_user_id": self.facility_user.pk,
            "content": "新しい本文", "expected_last_updated_at": stale_version,
        })
        self.assertEqual(response.status_code, 200, response.content)
        new_version = response.json()["last_updated_at"]
        response = self.client.post("/staff/messages/drafts/autosave/", {
            "draft_id": draft.pk, "facility_user_id": self.facility_user.pk,
            "content": "古いタブの本文", "expected_last_updated_at": stale_version,
        })
        self.assertEqual(response.status_code, 409)
        draft.refresh_from_db()
        self.assertEqual(draft.content, "新しい本文")
        self.assertEqual(draft.last_updated_at.isoformat(), new_version)

    def test_general_message_requires_saved_body_then_sends_unconfirmed(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="保存済み本文",
            facility_user_id=self.facility_user.pk,
        )
        review = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/?draft={draft.pk}", {
            "action": "review", "draft_id": draft.pk, "facility_user_id": self.facility_user.pk,
            "content": "保存済み本文",
        })
        self.assertEqual(review.status_code, 200)
        self.assertContains(review, "送信内容を確認")
        response = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/", {
            "action": "final_send", "draft_id": draft.pk,
            "content": "保存済み本文",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/staff/messages/")
        message = ContactMessage.objects.get(sender=self.staff)
        self.assertEqual(message.content, "保存済み本文")
        self.assertEqual(message.confirmation_status, ContactMessage.ConfirmationStatus.UNCONFIRMED)
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

    def test_general_send_rejects_unsaved_body_and_preserves_draft(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="保存済み本文",
            facility_user_id=self.facility_user.pk,
        )
        response = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/", {
            "action": "final_send", "draft_id": draft.pk, "content": "未保存本文",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "別の画面で下書きが更新されています")
        self.assertFalse(ContactMessage.objects.filter(sender=self.staff).exists())
        draft.refresh_from_db()
        self.assertEqual(draft.content, "保存済み本文")

    def test_reply_send_and_status_change_are_atomic(self):
        source = self.incoming()
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="返信本文",
            facility_user_id=self.facility_user.pk, reply_to_message_id=source.pk,
        )
        return_to = "/staff/messages/?tab=inbox&facility_user_name=対象利用者&ordering=oldest"
        response = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/?draft={draft.pk}", {
            "action": "review", "draft_id": draft.pk, "facility_user_id": self.facility_user.pk,
            "content": "返信本文", "return_to": return_to,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="return_to"')
        response = self.client.post(f"/staff/messages/users/{self.facility_user.pk}/", {
            "action": "final_send", "draft_id": draft.pk, "content": "返信本文",
            "expected_response_status": ContactMessage.ResponseStatus.UNHANDLED,
            "response_status": ContactMessage.ResponseStatus.COMPLETED,
            "return_to": return_to,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/staff/messages/?tab=inbox&facility_user_name=%E5%AF%BE%E8%B1%A1%E5%88%A9%E7%94%A8%E8%80%85&ordering=oldest")
        source.refresh_from_db()
        reply = ContactMessage.objects.get(sender=self.staff)
        self.assertEqual(source.response_status, ContactMessage.ResponseStatus.COMPLETED)
        self.assertEqual(reply.reply_to_message_id, source.pk)
        self.assertEqual(reply.confirmation_status, ContactMessage.ConfirmationStatus.UNCONFIRMED)
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

    def test_reply_send_failure_rolls_back_and_retains_draft(self):
        source = self.incoming()
        draft = create_message_draft(
            type("Request", (), {"user": self.staff})(), content="返信本文",
            facility_user_id=self.facility_user.pk, reply_to_message_id=source.pk,
        )
        with self.settings():
            from unittest.mock import patch
            with patch("core.services.contact_messages._write_history", side_effect=RuntimeError("audit")):
                with self.assertRaises(RuntimeError):
                    from core.services.contact_messages import send_staff_reply_draft
                    send_staff_reply_draft(
                        type("Request", (), {"user": self.staff})(), draft.pk,
                        response_status=ContactMessage.ResponseStatus.IN_PROGRESS,
                        expected_response_status=ContactMessage.ResponseStatus.UNHANDLED,
                    )
        source.refresh_from_db()
        self.assertEqual(source.response_status, ContactMessage.ResponseStatus.UNHANDLED)
        self.assertFalse(ContactMessage.objects.filter(sender=self.staff).exists())
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

