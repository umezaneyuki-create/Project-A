"""Focused 25-1 tests for No.28/33/34 and owner-scoped operations."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone as datetime_timezone
from threading import Barrier
from unittest.mock import patch

from django.db import DatabaseError, close_old_connections, connection, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS
from core.models import (
    ContactMessage,
    ContactMessageDraft,
    ContactMessageDraftRecipient,
    FacilityUser,
    FunctionPermission,
    Notebook,
    OperationHistory,
    PermissionRole,
    SystemUser,
)
from core.services.contact_messages import (
    ContactMessageError,
    create_message_draft,
    delete_message_draft,
    get_message_draft,
    list_staff_message_queue,
    send_message_draft,
    send_message_draft_batch,
    send_message_draft_batch,
    update_message_draft,
)
from core.services.family_roles import FAMILY_ROLE_NAME, expected_family_permission_values


PASSWORD = "Message-Test-Password-25-1"


class ContactMessageTestSupport:
    @classmethod
    def create_roles(cls):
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
            )
            for code in APPLICABLE_OPERATIONS
        ])
        cls.staff_role = PermissionRole.objects.create(
            role_name="25-1メッセージ職員",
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

    def make_facility_user(self, suffix):
        return FacilityUser.objects.create(
            full_name=f"架空利用者{suffix}",
            name_kana=f"カクウリヨウシャ{suffix}",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )

    def make_family(self, facility_user, *, suffix, account_type=SystemUser.AccountType.FAMILY, **extra):
        values = {
            "permission_role": self.family_role,
            "facility_user": facility_user,
            "full_name": f"架空の家族{suffix}" if account_type == SystemUser.AccountType.FAMILY else facility_user.full_name,
            "account_type": account_type,
            "account_status": SystemUser.AccountStatus.ENABLED,
            "credential_status": SystemUser.CredentialStatus.REGULAR,
            "auto_disable_setting": SystemUser.AutoDisableSetting.UNDETERMINED,
        }
        values.update(extra)
        return SystemUser.objects.create_user(
            login_identifier=f"PA-MSG{suffix:09d}", password=PASSWORD, **values
        )

    def make_staff(self, suffix=1):
        return SystemUser.objects.create_user(
            login_identifier=f"PA-STF{suffix:09d}", password=PASSWORD,
            permission_role=self.staff_role, full_name="架空職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )

    def make_published_notebook(self, facility_user, *, day=None):
        day = day or timezone.localdate()
        notebook = Notebook.objects.create(
            facility_user=facility_user, target_date=day, body="公開連絡帳",
            notebook_status=Notebook.Status.PUBLISHED, confirmer=self.staff, confirmed_at=timezone.now(),
        )
        OperationHistory.objects.create(
            target_entity="No.26", target_record_id=str(notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=self.staff,
            operated_at=timezone.now(), change_details={
                "source": "共通連絡帳公開処理",
                "public_display": {
                    "format": "project-a-notebook-public-display",
                    "version": 1,
                    "target_date": day.isoformat(),
                },
            },
        )
        return notebook

    @staticmethod
    def request_for(user):
        return type("Request", (), {"user": user})()


class ContactMessageModelTests(SimpleTestCase):
    def test_models_have_exact_approved_attribute_counts(self):
        self.assertEqual(len(ContactMessage._meta.local_fields), 13)
        self.assertEqual(len(ContactMessageDraft._meta.local_fields), 7)
        self.assertEqual(len(ContactMessageDraftRecipient._meta.local_fields), 3)


class ContactMessageServiceTests(ContactMessageTestSupport, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.create_roles()
        cls.staff = ContactMessageTestSupport.make_staff(cls, 90)

    def setUp(self):
        self.family_no4 = self.make_facility_user(1)
        self.family = self.make_family(self.family_no4, suffix=1)
        self.other_no4 = self.make_facility_user(2)
        self.other_family = self.make_family(self.other_no4, suffix=2)
        self.staff = SystemUser.objects.get(login_identifier="PA-STF000000090")

    def test_staff_inbox_search_matches_target_user_name_not_family_name(self):
        message = ContactMessage.objects.create(
            facility_user=self.family_no4, sender=self.family,
            message_type=ContactMessage.MessageType.GENERAL, content="受信検索対象",
            response_status=ContactMessage.ResponseStatus.UNHANDLED,
            confirmation_status=None, confirmed_at=None, sent_at=timezone.now(),
        )
        request = self.request_for(self.staff)

        _actor, matches = list_staff_message_queue(
            request, tab="inbox", facility_user_name="利用者1",
        )
        self.assertEqual(list(matches), [message])
        _actor, sender_only = list_staff_message_queue(
            request, tab="inbox", facility_user_name=self.family.full_name,
        )
        self.assertEqual(list(sender_only), [])
        _actor, no_filter = list_staff_message_queue(request, tab="inbox", facility_user_name="")
        self.assertEqual(list(no_filter), [message])

    def test_staff_sent_single_search_matches_target_user_name(self):
        sent = ContactMessage.objects.create(
            facility_user=self.family_no4, sender=self.staff,
            message_type=ContactMessage.MessageType.GENERAL, content="個別送信",
            response_status=None, confirmation_status=ContactMessage.ConfirmationStatus.UNCONFIRMED,
            confirmed_at=None, sent_at=timezone.now(),
        )
        _actor, matches = list_staff_message_queue(
            self.request_for(self.staff), tab="sent", facility_user_name="利用者1",
        )
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].messages, [sent])
        _actor, no_sender_match = list_staff_message_queue(
            self.request_for(self.staff), tab="sent", facility_user_name="架空職員",
        )
        self.assertEqual(no_sender_match, [])

    def test_broadcast_search_uses_all_successful_recipient_names_and_keeps_group_totals(self):
        second_user = self.make_facility_user(3)
        third_user = self.make_facility_user(4)
        now = timezone.now()
        group_id = "a23-search-broadcast-group"
        first = ContactMessage.objects.create(
            facility_user=self.family_no4, sender=self.staff,
            message_type=ContactMessage.MessageType.GENERAL, content="同じ一斉送信",
            response_status=None, confirmation_status=ContactMessage.ConfirmationStatus.CONFIRMED,
            confirmed_at=now, sent_at=now, broadcast_group_id=group_id,
        )
        second = ContactMessage.objects.create(
            facility_user=second_user, sender=self.staff,
            message_type=ContactMessage.MessageType.GENERAL, content="同じ一斉送信",
            response_status=None, confirmation_status=ContactMessage.ConfirmationStatus.UNCONFIRMED,
            confirmed_at=None, sent_at=now, broadcast_group_id=group_id,
        )

        _actor, matches = list_staff_message_queue(
            self.request_for(self.staff), tab="sent", status="未確認",
            facility_user_name="利用者3",
        )
        self.assertEqual(len(matches), 1)
        row = matches[0]
        self.assertTrue(row.is_broadcast)
        self.assertEqual(row.facility_user.full_name, self.family_no4.full_name)
        self.assertEqual(row.display_name, f"{self.family_no4.full_name} ほか1名")
        self.assertEqual(row.messages, [first, second])
        self.assertEqual(row.recipient_count, 2)
        self.assertEqual(row.confirmed_count, 1)
        self.assertEqual(row.unconfirmed_count, 1)
        self.assertEqual([item.facility_user_id for item in row.unconfirmed_messages], [second_user.pk])

        _actor, failed_or_unsent_only = list_staff_message_queue(
            self.request_for(self.staff), tab="sent", facility_user_name=third_user.full_name,
        )
        self.assertEqual(failed_or_unsent_only, [])

    def test_family_can_explicitly_save_reopen_edit_and_delete_own_empty_draft(self):
        request = self.request_for(self.family)
        draft = create_message_draft(request, content="", facility_user_id=self.family_no4.pk)
        self.assertEqual(draft.content, "")
        self.assertEqual(list(draft.recipients.values_list("facility_user_id", flat=True)), [self.family_no4.pk])
        reopened = get_message_draft(request, draft.pk)
        self.assertEqual(reopened.pk, draft.pk)
        update_message_draft(request, draft.pk, content="保存した本文")
        self.assertEqual(ContactMessageDraft.objects.get(pk=draft.pk).content, "保存した本文")
        delete_message_draft(request, draft.pk)
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.33", target_record_id=str(draft.pk)).count(), 3)

    def test_family_cannot_select_another_facility_user(self):
        with self.assertRaises(ContactMessageError):
            create_message_draft(
                self.request_for(self.family), content="本文", facility_user_id=self.other_no4.pk
            )
        self.assertEqual(ContactMessageDraft.objects.count(), 0)

    def test_draft_is_invisible_and_immutable_to_another_author(self):
        owner_request = self.request_for(self.family)
        draft = create_message_draft(owner_request, content="本人だけ", facility_user_id=self.family_no4.pk)
        stranger_request = self.request_for(self.other_family)
        for action in (
            lambda: get_message_draft(stranger_request, draft.pk),
            lambda: update_message_draft(stranger_request, draft.pk, content="変更"),
            lambda: delete_message_draft(stranger_request, draft.pk),
        ):
            with self.subTest(action=action), self.assertRaises(ContactMessageError):
                action()
        self.assertEqual(ContactMessageDraft.objects.get(pk=draft.pk).content, "本人だけ")

    def test_family_direct_reply_requires_own_published_notebook(self):
        notebook = self.make_published_notebook(self.family_no4)
        draft = create_message_draft(
            self.request_for(self.family), content="返信", notebook_id=notebook.pk,
        )
        self.assertEqual(draft.notebook_id, notebook.pk)
        self.assertEqual(draft.recipients.get().facility_user_id, self.family_no4.pk)

        private = Notebook.objects.create(
            facility_user=self.family_no4, target_date=timezone.localdate() - timedelta(days=1), body="未公開",
            notebook_status=Notebook.Status.DRAFT,
        )
        with self.assertRaises(ContactMessageError):
            create_message_draft(self.request_for(self.family), notebook_id=private.pk)
        with self.assertRaises(ContactMessageError):
            create_message_draft(self.request_for(self.other_family), notebook_id=notebook.pk)

    def test_staff_send_creates_one_message_and_audits_in_same_unit(self):
        request = self.request_for(self.staff)
        draft = create_message_draft(request, content="施設からの連絡", facility_user_id=self.family_no4.pk)
        message = send_message_draft(request, draft.pk)
        self.assertEqual(message.sender_id, self.staff.pk)
        self.assertEqual(message.confirmation_status, ContactMessage.ConfirmationStatus.UNCONFIRMED)
        self.assertIsNone(message.response_status)
        self.assertFalse(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertEqual(ContactMessage.objects.count(), 1)
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.28", target_record_id=str(message.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).exists())
        self.assertEqual(OperationHistory.objects.filter(target_entity__in=("No.28", "No.33", "No.34")).count(), 5)

    def test_broadcast_partial_success_retains_only_failed_recipient_and_retry_reuses_group(self):
        request = self.request_for(self.staff)
        draft = create_message_draft(
            request, content="一斉送信本文", facility_user_ids=[self.family_no4.pk, self.other_no4.pk],
        )
        self.other_family.account_status = SystemUser.AccountStatus.DISABLED
        self.other_family.save(update_fields=("account_status",))
        first = send_message_draft_batch(request, draft.pk, submitted_content="一斉送信本文")
        self.assertEqual(len(first["succeeded"]), 1)
        self.assertEqual(len(first["failed"]), 1)
        self.assertFalse(first["draft_consumed"])
        self.assertEqual(list(draft.recipients.values_list("facility_user_id", flat=True)), [self.other_no4.pk])
        sent = ContactMessage.objects.get(sender=self.staff)
        self.assertEqual(sent.broadcast_group_id, str(draft.pk))
        with self.assertRaises(ContactMessageError):
            send_message_draft(request, draft.pk)
        with self.assertRaises(ContactMessageError):
            update_message_draft(request, draft.pk, content="変更本文")
        with self.assertRaises(ContactMessageError):
            update_message_draft(
                request, draft.pk, content="一斉送信本文",
                facility_user_ids=[self.other_no4.pk, self.family_no4.pk],
            )
        with self.assertRaises(ContactMessageError):
            delete_message_draft(request, draft.pk)

        self.other_family.account_status = SystemUser.AccountStatus.ENABLED
        self.other_family.save(update_fields=("account_status",))
        second = send_message_draft_batch(request, draft.pk, submitted_content="一斉送信本文")
        self.assertEqual(len(second["succeeded"]), 1)
        self.assertEqual(second["failed"], [])
        self.assertTrue(second["draft_consumed"])
        self.assertEqual(ContactMessage.objects.filter(sender=self.staff).count(), 2)
        self.assertEqual(set(ContactMessage.objects.filter(sender=self.staff).values_list(
            "broadcast_group_id", flat=True)), {str(draft.pk)})
        self.assertFalse(ContactMessageDraftRecipient.objects.filter(draft_id=draft.pk).exists())

    def test_broadcast_audit_failure_rolls_back_only_that_recipient(self):
        request = self.request_for(self.staff)
        draft = create_message_draft(
            request, content="一斉送信本文", facility_user_ids=[self.family_no4.pk, self.other_no4.pk],
        )
        from core.services import contact_messages as service
        original = service._write_history

        def fail_first_message_audit(**kwargs):
            if (kwargs.get("entity") == "No.28"
                    and kwargs.get("after", {}).get("facility_user_id") == self.family_no4.pk):
                raise DatabaseError("simulated No.29 write failure")
            return original(**kwargs)

        with patch("core.services.contact_messages._write_history", side_effect=fail_first_message_audit):
            result = send_message_draft_batch(request, draft.pk, submitted_content="一斉送信本文")
        self.assertEqual(len(result["succeeded"]), 1)
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(ContactMessage.objects.count(), 1)
        self.assertEqual(draft.recipients.count(), 1)
        self.assertEqual(draft.recipients.get().facility_user_id, self.family_no4.pk)

    def test_sent_broadcast_date_filter_uses_japan_calendar_date(self):
        request = self.request_for(self.staff)
        sent_at = datetime(2026, 11, 15, 16, 30, tzinfo=datetime_timezone.utc)
        group_id = "date-boundary-group"
        for facility_user in (self.family_no4, self.other_no4):
            ContactMessage.objects.create(
                facility_user=facility_user, sender=self.staff,
                message_type=ContactMessage.MessageType.GENERAL, content="日付境界",
                response_status=None, confirmation_status=ContactMessage.ConfirmationStatus.UNCONFIRMED,
                confirmed_at=None, sent_at=sent_at, broadcast_group_id=group_id,
            )
        _actor, on_japan_date = list_staff_message_queue(
            request, tab="sent", start_date=date(2026, 11, 16), end_date=date(2026, 11, 16),
        )
        _actor, on_utc_date = list_staff_message_queue(
            request, tab="sent", start_date=date(2026, 11, 15), end_date=date(2026, 11, 15),
        )
        _actor, start_boundary = list_staff_message_queue(
            request, tab="sent", start_date=date(2026, 11, 16),
        )
        _actor, end_boundary = list_staff_message_queue(
            request, tab="sent", end_date=date(2026, 11, 16),
        )
        self.assertEqual(len(on_japan_date), 1)
        self.assertEqual(len(start_boundary), 1)
        self.assertEqual(len(end_boundary), 1)
        self.assertEqual(on_japan_date[0].broadcast_group_id, group_id)
        self.assertEqual(on_japan_date[0].sent_at.date(), date(2026, 11, 15))
        self.assertEqual(on_utc_date, [])

    def test_family_notebook_reply_sends_with_initial_response_status(self):
        notebook = self.make_published_notebook(self.family_no4)
        request = self.request_for(self.family)
        draft = create_message_draft(request, content="施設への返信", notebook_id=notebook.pk)
        message = send_message_draft(request, draft.pk)
        self.assertEqual(message.message_type, ContactMessage.MessageType.NOTEBOOK_REPLY)
        self.assertEqual(message.notebook_id, notebook.pk)
        self.assertEqual(message.response_status, ContactMessage.ResponseStatus.UNHANDLED)
        self.assertIsNone(message.confirmation_status)

    def test_reply_message_target_must_match_and_opposite_side_may_reply(self):
        source = ContactMessage.objects.create(
            facility_user=self.family_no4, sender=self.family,
            message_type=ContactMessage.MessageType.GENERAL, content="家族からの連絡",
            response_status=ContactMessage.ResponseStatus.UNHANDLED,
            hidden_by_family=False, sent_at=timezone.now(),
        )
        with self.assertRaises(ContactMessageError):
            create_message_draft(
                self.request_for(self.staff), content="不一致", facility_user_id=self.other_no4.pk,
                reply_to_message_id=source.pk,
            )
        draft = create_message_draft(
            self.request_for(self.staff), content="職員返信", facility_user_id=self.family_no4.pk,
            reply_to_message_id=source.pk,
        )
        message = send_message_draft(self.request_for(self.staff), draft.pk)
        self.assertEqual(message.reply_to_message_id, source.pk)
        self.assertEqual(message.message_type, ContactMessage.MessageType.GENERAL)

    def test_send_failure_rolls_back_message_audit_and_draft_deletion(self):
        request = self.request_for(self.staff)
        draft = create_message_draft(request, content="保持する本文", facility_user_id=self.family_no4.pk)
        from core.services import contact_messages
        real_write = contact_messages._write_history

        def fail_no28(**kwargs):
            if kwargs["entity"] == "No.28":
                raise RuntimeError("injected audit failure")
            return real_write(**kwargs)

        with patch("core.services.contact_messages._write_history", side_effect=fail_no28):
            with self.assertRaises(RuntimeError):
                send_message_draft(request, draft.pk)
        self.assertEqual(ContactMessage.objects.count(), 0)
        self.assertEqual(ContactMessageDraft.objects.get(pk=draft.pk).content, "保持する本文")

    def test_duplicate_send_does_not_create_second_message(self):
        request = self.request_for(self.staff)
        draft = create_message_draft(request, content="一度だけ", facility_user_id=self.family_no4.pk)
        send_message_draft(request, draft.pk)
        with self.assertRaises(ContactMessageError):
            send_message_draft(request, draft.pk)
        self.assertEqual(ContactMessage.objects.count(), 1)

    def test_expired_or_disabled_family_recipient_is_rejected_at_send_time(self):
        draft = create_message_draft(
            self.request_for(self.staff), content="期限確認", facility_user_id=self.family_no4.pk
        )
        self.family.credential_status = SystemUser.CredentialStatus.REVOKED
        self.family.save(update_fields=("credential_status",))
        with self.assertRaises(ContactMessageError):
            send_message_draft(self.request_for(self.staff), draft.pk)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_blank_message_is_not_sent_and_draft_is_retained(self):
        request = self.request_for(self.staff)
        draft = create_message_draft(request, content="   ", facility_user_id=self.family_no4.pk)
        with self.assertRaises(ContactMessageError):
            send_message_draft(request, draft.pk)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

    def test_multiple_recipients_are_rejected_in_25_1(self):
        draft = create_message_draft(
            self.request_for(self.staff), content="単一宛先", facility_user_id=self.family_no4.pk
        )
        ContactMessageDraftRecipient.objects.create(draft=draft, facility_user=self.other_no4)
        with self.assertRaises(ContactMessageError):
            send_message_draft(self.request_for(self.staff), draft.pk)
        self.assertEqual(ContactMessage.objects.count(), 0)
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())

    def test_foreign_key_delete_protection_and_uniqueness(self):
        draft = create_message_draft(
            self.request_for(self.staff), content="保護", facility_user_id=self.family_no4.pk
        )
        with self.assertRaises(Exception):
            with transaction.atomic():
                draft.delete()
        self.assertTrue(ContactMessageDraft.objects.filter(pk=draft.pk).exists())
        self.assertEqual(ContactMessageDraftRecipient.objects.filter(draft=draft).count(), 1)


class ContactMessageConcurrentSendTests(ContactMessageTestSupport, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.create_roles()
        self.staff = self.make_staff()
        self.facility_user = self.make_facility_user(1)
        self.family = self.make_family(self.facility_user, suffix=1)
        self.draft = create_message_draft(
            self.request_for(self.staff), content="並行送信", facility_user_id=self.facility_user.pk
        )

    def test_concurrent_duplicate_requests_create_one_formal_message(self):
        self.assertEqual(connection.vendor, "postgresql")
        barrier = Barrier(2)

        def send_once():
            close_old_connections()
            try:
                request = self.request_for(SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=5)
                try:
                    send_message_draft(request, self.draft.pk)
                    return "sent"
                except ContactMessageError:
                    return "rejected"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _n: send_once(), range(2)))
        self.assertCountEqual(results, ["sent", "rejected"])
        self.assertEqual(ContactMessage.objects.filter(sender=self.staff).count(), 1)

    def test_concurrent_broadcast_clicks_do_not_duplicate_any_recipient(self):
        self.assertEqual(connection.vendor, "postgresql")
        second_no4 = self.make_facility_user(2)
        self.make_family(second_no4, suffix=2)
        draft = create_message_draft(
            self.request_for(self.staff), content="一斉並行送信",
            facility_user_ids=[self.facility_user.pk, second_no4.pk],
        )
        barrier = Barrier(2)

        def send_once():
            close_old_connections()
            try:
                request = self.request_for(SystemUser.objects.get(pk=self.staff.pk))
                barrier.wait(timeout=5)
                try:
                    return send_message_draft_batch(
                        request, draft.pk, submitted_content="一斉並行送信",
                    )
                except ContactMessageError:
                    return "rejected"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _n: send_once(), range(2)))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertEqual(sum(result == "rejected" for result in results), 1)
        sent = ContactMessage.objects.filter(sender=self.staff, broadcast_group_id=str(draft.pk))
        self.assertEqual(sent.count(), 2)
        self.assertEqual(sent.values("facility_user_id").distinct().count(), 2)
