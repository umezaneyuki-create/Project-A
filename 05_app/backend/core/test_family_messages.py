"""25-2 family/person B-2 message screens and privacy controls."""

from datetime import date, timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS
from core.models import (
    ContactMessage,
    ContactMessageDraft,
    FacilityUser,
    FunctionPermission,
    Notebook,
    OperationHistory,
    PermissionRole,
    SystemUser,
)
from core.services.contact_messages import create_message_draft, send_message_draft
from core.services.family_roles import FAMILY_ROLE_NAME, expected_family_permission_values


BACKEND = "core.services.staff_authentication.StaffAuthenticationBackend"
PASSWORD = "Family-Messages-Test-Password-25-2"


@override_settings(AUTHENTICATION_BACKENDS=[BACKEND])
class FamilyMessageViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.family_role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.bulk_create([
            FunctionPermission(
                permission_role=cls.family_role,
                business_function=code,
                **expected_family_permission_values(code),
            ) for code in APPLICABLE_OPERATIONS
        ])
        cls.staff_role = PermissionRole.objects.create(
            role_name="25-2テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.create(
            permission_role=cls.staff_role,
            business_function="MESSAGE_MANAGE",
            view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
            delete_permission="ALLOW", confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE", manage_permission="NOT_APPLICABLE",
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-MSGSTAFF0001", password=PASSWORD, full_name="架空職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=cls.staff_role,
        )

    def setUp(self):
        self.facility_user = self.make_facility_user("本人対象")
        self.family = self.make_account(self.facility_user, "PA-MSGFAMILY001")
        self.other_facility_user = self.make_facility_user("別対象")
        self.other_family = self.make_account(self.other_facility_user, "PA-MSGFAMILY002")
        self.client = Client()
        self.login(self.client, self.family)

    @staticmethod
    def make_facility_user(name):
        return FacilityUser.objects.create(
            full_name=name, name_kana="カクウ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )

    def make_account(self, facility_user, login_identifier, *, account_type=SystemUser.AccountType.FAMILY):
        return SystemUser.objects.create_user(
            login_identifier=login_identifier, password=PASSWORD,
            permission_role=self.family_role, facility_user=facility_user,
            full_name="架空の家族" if account_type == SystemUser.AccountType.FAMILY else facility_user.full_name,
            account_type=account_type, account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            auto_disable_setting=SystemUser.AutoDisableSetting.UNDETERMINED,
        )

    @staticmethod
    def login(client, account):
        return client.post("/family/login/", {
            "login_identifier": account.login_identifier, "password": PASSWORD,
        })

    def make_message(self, *, facility_user=None, sender=None, content="本文", sent_at=None, hidden=False):
        facility_user = facility_user or self.facility_user
        sender = sender or self.staff
        incoming = sender.account_type == SystemUser.AccountType.STAFF
        return ContactMessage.objects.create(
            facility_user=facility_user, sender=sender,
            message_type=ContactMessage.MessageType.GENERAL,
            content=content,
            response_status=(ContactMessage.ResponseStatus.UNHANDLED if not incoming else None),
            confirmation_status=(ContactMessage.ConfirmationStatus.UNCONFIRMED if incoming else None),
            confirmed_at=None, hidden_by_family=hidden,
            sent_at=sent_at or timezone.now(),
        )

    def make_published_notebook(self, facility_user=None, *, status=Notebook.Status.PUBLISHED):
        facility_user = facility_user or self.facility_user
        day = timezone.localdate()
        notebook = Notebook.objects.create(
            facility_user=facility_user, target_date=day, body="公開連絡帳",
            notebook_status=status,
            confirmer=self.staff if status == Notebook.Status.PUBLISHED else None,
            confirmed_at=timezone.now() if status == Notebook.Status.PUBLISHED else None,
        )
        if status == Notebook.Status.PUBLISHED:
            OperationHistory.objects.create(
                target_entity="No.26", target_record_id=str(notebook.pk),
                operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                actor_type=OperationHistory.ActorType.SYSTEM, actor=None,
                operated_at=timezone.now(), change_details={
                    "source": "共通連絡帳公開処理",
                    "public_display": {
                        "format": "project-a-notebook-public-display", "version": 1,
                        "target_date": day.isoformat(),
                        "bath": {"state": "no_plan", "items": []},
                        "meals": {"state": "no_menu", "items": []},
                        "water": {"state": "no_record", "estimated_ml": 0,
                                  "unit": "mL", "notes": []},
                        "health_notes": [], "observations": [], "insights": [], "photos": [],
                    },
                },
            )
        return notebook

    def family_history(self, message):
        return OperationHistory.objects.filter(
            target_entity="No.28", target_record_id=str(message.pk),
        )

    def test_home_and_notebook_detail_link_to_separate_b2_url(self):
        notebook = self.make_published_notebook()
        self.assertContains(self.client.get("/family/"), "/family/messages/")
        response = self.client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertContains(response, f"/family/messages/new/?notebook_id={notebook.pk}")
        self.assertEqual(self.client.get("/family/messages/").status_code, 200)

    def test_list_is_no4_scoped_newest_first_and_preview_does_not_confirm(self):
        old = self.make_message(content="古い施設本文", sent_at=timezone.now() - timedelta(days=2))
        newest = self.make_message(content="最新施設本文")
        self.make_message(facility_user=self.other_facility_user, content="他利用者の秘密")
        response = self.client.get("/family/messages/")
        self.assertContains(response, "最新施設本文")
        self.assertContains(response, "古い施設本文")
        self.assertNotContains(response, "他利用者の秘密")
        self.assertLess(response.content.index("最新施設本文".encode()),
                        response.content.index("古い施設本文".encode()))
        old.refresh_from_db()
        newest.refresh_from_db()
        self.assertEqual(old.confirmation_status, ContactMessage.ConfirmationStatus.UNCONFIRMED)
        self.assertEqual(newest.confirmation_status, ContactMessage.ConfirmationStatus.UNCONFIRMED)
        self.assertFalse(self.family_history(newest).exists())

    def test_date_filter_and_invalid_period(self):
        old = self.make_message(content="期間外本文", sent_at=timezone.now() - timedelta(days=4))
        recent = self.make_message(content="期間内本文")
        response = self.client.get("/family/messages/", {
            "from": recent.sent_at.date().isoformat(), "to": recent.sent_at.date().isoformat(),
        })
        self.assertContains(response, "期間内本文")
        self.assertNotContains(response, "期間外本文")
        self.assertContains(self.client.get("/family/messages/", {"from": "2030-01-02", "to": "2030-01-01"}),
                            "期間を確認してください")
        self.assertEqual(self.family_history(old).count(), 0)

    def test_first_detail_confirms_incoming_once_and_audits_state_without_body(self):
        message = self.make_message(content="秘密本文を監査へ複写しない")
        first = self.client.get(f"/family/messages/{message.pk}/")
        self.assertContains(first, "秘密本文を監査へ複写しない")
        message.refresh_from_db()
        first_confirmed_at = message.confirmed_at
        self.assertEqual(message.confirmation_status, ContactMessage.ConfirmationStatus.CONFIRMED)
        self.assertIsNotNone(first_confirmed_at)
        event = self.family_history(message).get(operation_type=OperationHistory.OperationType.CONFIRM)
        self.assertNotIn("秘密本文を監査へ複写しない", str(event.change_details))
        self.client.get(f"/family/messages/{message.pk}/")
        message.refresh_from_db()
        self.assertEqual(message.confirmed_at, first_confirmed_at)
        self.assertEqual(self.family_history(message).count(), 1)

    def test_other_no4_and_hidden_message_details_are_not_disclosed(self):
        foreign = self.make_message(facility_user=self.other_facility_user, content="他人の詳細")
        hidden = self.make_message(content="非表示の詳細", hidden=True)
        self.assertEqual(self.client.get(f"/family/messages/{foreign.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/family/messages/{hidden.pk}/").status_code, 404)

    def test_get_composer_does_not_create_draft_and_explicit_save_does(self):
        self.assertEqual(self.client.get("/family/messages/new/").status_code, 200)
        self.assertEqual(ContactMessageDraft.objects.count(), 0)
        response = self.client.post("/family/messages/new/", {"content": "保存してから送る"})
        draft = ContactMessageDraft.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, f"/family/messages/drafts/{draft.pk}/")
        self.assertEqual(draft.content, "保存してから送る")

    def test_own_draft_edit_send_consumes_draft_and_creates_general_message(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.family})(),
            content="下書き本文", facility_user_id=self.facility_user.pk,
        )
        response = self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "save", "content": "保存後の本文",
        })
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.content, "保存後の本文")
        response = self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send", "content": "保存後の本文",
        })
        sent = ContactMessage.objects.get(sender=self.family)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(sent.content, "保存後の本文")
        self.assertEqual(sent.message_type, ContactMessage.MessageType.GENERAL)
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.28", target_record_id=str(sent.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).exists())

    def test_unsaved_edit_is_not_sent_and_remains_in_the_form(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.family})(), content="明日",
            facility_user_id=self.facility_user.pk,
        )
        history_before = OperationHistory.objects.count()
        response = self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send", "content": "明後日",
        })
        draft.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "下書きを保存してから送信してください")
        self.assertEqual(response.context["form"]["content"].value(), "明後日")
        self.assertEqual(draft.content, "明日")
        self.assertFalse(ContactMessage.objects.exists())
        self.assertEqual(OperationHistory.objects.count(), history_before)

    def test_send_without_posted_content_is_rejected(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.family})(), content="保存済み本文",
            facility_user_id=self.facility_user.pk,
        )
        history_before = OperationHistory.objects.count()
        response = self.client.post(f"/family/messages/drafts/{draft.pk}/", {"action": "send"})
        draft.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "本文を確認できません")
        self.assertEqual(draft.content, "保存済み本文")
        self.assertFalse(ContactMessage.objects.exists())
        self.assertEqual(OperationHistory.objects.count(), history_before)

    def test_stale_tab_cannot_send_after_saved_draft_was_changed_elsewhere(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.family})(), content="明日",
            facility_user_id=self.facility_user.pk,
        )
        self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "save", "content": "明後日",
        })
        response = self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send", "content": "明日",
        })
        draft.refresh_from_db()
        self.assertContains(response, "下書きを保存してから送信してください")
        self.assertEqual(response.context["form"]["content"].value(), "明日")
        self.assertEqual(draft.content, "明後日")
        self.assertFalse(ContactMessage.objects.exists())

    def test_direct_published_notebook_reply_is_notebook_reply_type(self):
        notebook = self.make_published_notebook()
        response = self.client.get(f"/family/messages/new/?notebook_id={notebook.pk}")
        self.assertContains(response, "公開済み連絡帳")
        self.assertEqual(ContactMessageDraft.objects.count(), 0)
        response = self.client.post("/family/messages/new/", {
            "notebook_id": notebook.pk, "content": "連絡帳への返信",
        })
        draft = ContactMessageDraft.objects.get()
        self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send", "content": draft.content,
        })
        message = ContactMessage.objects.get(sender=self.family)
        self.assertEqual(message.message_type, ContactMessage.MessageType.NOTEBOOK_REPLY)
        self.assertEqual(message.notebook_id, notebook.pk)
        self.assertIsNone(message.reply_to_message_id)

    def test_unpublished_or_other_no4_notebook_is_not_a_reply_source(self):
        unpublished = self.make_published_notebook(status=Notebook.Status.DRAFT)
        foreign = self.make_published_notebook(self.other_facility_user)
        for notebook in (unpublished, foreign):
            response = self.client.get(f"/family/messages/new/?notebook_id={notebook.pk}")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(ContactMessageDraft.objects.count(), 0)

    def test_hidden_reply_source_is_rejected_even_when_posted_directly(self):
        source = self.make_message(content="非表示の施設メッセージ", hidden=True)
        self.assertEqual(
            self.client.get(f"/family/messages/new/?reply_to_message_id={source.pk}").status_code,
            404,
        )
        response = self.client.post("/family/messages/new/", {
            "reply_to_message_id": source.pk, "content": "不正な返信",
        })
        self.assertEqual(response.status_code, 404)
        self.assertEqual(ContactMessageDraft.objects.count(), 0)

    def test_reply_to_staff_message_is_general_and_uses_matching_no4(self):
        source = self.make_message(content="施設からのお知らせ")
        self.assertEqual(
            self.client.get(f"/family/messages/new/?reply_to_message_id={source.pk}").status_code,
            200,
        )
        self.client.post("/family/messages/new/", {
            "reply_to_message_id": source.pk, "content": "お知らせへの返信",
        })
        draft = ContactMessageDraft.objects.get()
        self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send", "content": draft.content,
        })
        reply = ContactMessage.objects.get(sender=self.family)
        self.assertEqual(reply.message_type, ContactMessage.MessageType.GENERAL)
        self.assertEqual(reply.reply_to_message_id, source.pk)
        foreign = self.make_message(facility_user=self.other_facility_user)
        self.assertEqual(
            self.client.get(f"/family/messages/new/?reply_to_message_id={foreign.pk}").status_code,
            404,
        )

    def test_hide_keeps_official_record_and_confirmation_state_and_does_not_unhide_on_reply(self):
        original = self.make_message(sender=self.family, content="まだ未確認の家族連絡")
        response = self.client.post(f"/family/messages/{original.pk}/hide/")
        original.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(original.hidden_by_family)
        self.assertEqual(original.response_status, ContactMessage.ResponseStatus.UNHANDLED)
        self.assertIsNone(original.confirmed_at)
        self.assertTrue(self.family_history(original).filter(
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        ).exists())
        staff_request = type("Request", (), {"user": self.staff})()
        draft = create_message_draft(
            staff_request, content="新しい返信", facility_user_id=self.facility_user.pk,
            reply_to_message_id=original.pk,
        )
        send_message_draft(staff_request, draft.pk)
        self.assertEqual(self.client.get("/family/messages/").status_code, 200)
        self.assertNotContains(self.client.get("/family/messages/"), "まだ未確認の家族連絡")
        self.assertContains(self.client.get("/family/messages/"), "新しい返信")
        original.refresh_from_db()
        self.assertTrue(original.hidden_by_family)

    def test_draft_list_and_operations_are_author_only(self):
        owner_request = type("Request", (), {"user": self.family})()
        draft = create_message_draft(owner_request, content="本人だけの下書き",
                                     facility_user_id=self.facility_user.pk)
        self.assertContains(self.client.get("/family/messages/drafts/"), "本人だけの下書き")
        self.client.post("/family/logout/")
        self.login(self.client, self.other_family)
        self.assertNotContains(self.client.get("/family/messages/drafts/"), "本人だけの下書き")
        self.assertEqual(self.client.get(f"/family/messages/drafts/{draft.pk}/").status_code, 404)
        self.assertEqual(self.client.post(f"/family/messages/drafts/{draft.pk}/delete/").status_code, 404)
        draft.refresh_from_db()
        self.assertEqual(draft.content, "本人だけの下書き")

    def test_blank_send_fails_and_preserves_draft_for_correction(self):
        draft = create_message_draft(
            type("Request", (), {"user": self.family})(), content="  ",
            facility_user_id=self.facility_user.pk,
        )
        response = self.client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send", "content": "  ",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertFalse(ContactMessage.objects.filter(sender=self.family).exists())

    def test_staff_and_anonymous_cannot_use_b2(self):
        staff_client = Client()
        response = staff_client.get("/family/messages/")
        self.assertRedirects(response, "/family/login/")
        staff_client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier, "password": PASSWORD,
        })
        self.assertEqual(staff_client.get("/family/messages/").status_code, 403)
        self.assertEqual(self.client.get("/staff/family-accounts/").status_code, 403)

    def test_disabled_family_account_cannot_access_b2(self):
        self.family.account_status = SystemUser.AccountStatus.DISABLED
        self.family.save(update_fields=("account_status",))
        response = self.client.get("/family/messages/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/family/login/")

    def test_hide_post_requires_csrf_and_does_not_mutate_without_token(self):
        message = self.make_message()
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.get("/family/login/")
        token = csrf_client.cookies["csrftoken"].value
        csrf_client.post("/family/login/", {
            "login_identifier": self.family.login_identifier, "password": PASSWORD,
        }, HTTP_X_CSRFTOKEN=token)
        response = csrf_client.post(f"/family/messages/{message.pk}/hide/")
        message.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertFalse(message.hidden_by_family)
