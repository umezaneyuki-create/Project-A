from datetime import timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from core.forms import FamilyAccountRegistrationForm
from core.models import (
    FacilityUser,
    FunctionPermission,
    OperationHistory,
    PermissionRole,
    SystemLog,
    SystemUser,
)
from core.services.family_accounts import (
    FamilyAccountError,
    change_family_account_status,
    deadline_access_stopped,
    list_family_account_rows,
    register_family_account,
)
from core.services.family_roles import (
    FAMILY_ROLE_NAME,
    expected_family_permission_values,
)


class FamilySessionTestBackend:
    """Return test users to the shared session middleware without login UI."""

    def get_user(self, user_id):
        try:
            return SystemUser.objects.get(pk=user_id)
        except (SystemUser.DoesNotExist, TypeError, ValueError):
            return None


class FamilyAccountBaseTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.manager_role = PermissionRole.objects.create(
            role_name="架空施設管理者",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.create(
            permission_role=self.manager_role,
            business_function="FAMILY_ACCOUNT",
            view_permission="ALLOW",
            create_permission="ALLOW",
            edit_permission="DENY",
            delete_permission="NOT_APPLICABLE",
            confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE",
            manage_permission="ALLOW",
        )
        self.actor = SystemUser.objects.create_user(
            login_identifier="PA-FAMADMIN0001",
            full_name="架空施設管理者",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.manager_role,
        )
        self.request = self.factory.post("/staff/family-accounts/")
        self.request.user = self.actor
        self.family_role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        rows = [
            FunctionPermission(
                permission_role=self.family_role,
                business_function=business_function,
                **expected_family_permission_values(business_function),
            )
            for business_function in FunctionPermission.BusinessFunction.values
        ]
        FunctionPermission.objects.bulk_create(rows)

    def make_facility_user(
        self,
        *,
        name="架空利用者",
        start_date=None,
        end_date=None,
        suspension_start_date=None,
        resumption_date=None,
        contact_email="window@example.test",
    ):
        return FacilityUser.objects.create(
            full_name=name,
            name_kana="カクウリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=start_date,
            end_date=end_date,
            suspension_start_date=suspension_start_date,
            resumption_date=resumption_date,
            contact_name="架空窓口者",
            contact_relationship="子",
            contact_phone="03-1234-5678",
            contact_email=contact_email,
        )

    def make_account(self, facility_user, *, account_type=SystemUser.AccountType.FAMILY, **extra):
        values = {
            "facility_user": facility_user,
            "permission_role": self.family_role,
            "full_name": "架空窓口者" if account_type == SystemUser.AccountType.FAMILY else facility_user.full_name,
            "name_kana": "カクウマドグチ" if account_type == SystemUser.AccountType.FAMILY else facility_user.name_kana,
            "user_relationship": "子" if account_type == SystemUser.AccountType.FAMILY else "本人",
            "account_type": account_type,
            "account_status": SystemUser.AccountStatus.ENABLED,
            "credential_status": SystemUser.CredentialStatus.NOT_ISSUED,
            "email": "no1@example.test",
        }
        values.update(extra)
        return SystemUser.objects.create_user(
            login_identifier=f"PA-FAM{SystemUser.objects.count():09d}", **values,
        )

    def evidence(self, recipient_category="家族", *, result="一致", authority="確認済み"):
        from core.services.credential_issuance import VerificationEvidence

        return VerificationEvidence(
            verification_method="No.4の窓口情報との照合",
            verification_result=result,
            recipient_category=recipient_category,
            recipient_authority_result=authority,
            identity_confirmation_reference="架空本人確認記録-001",
            maintenance_record_reference="架空保守記録-001",
            facility_approval_reference="架空施設承認-001",
            operator_reference="架空担当者-001",
            reason="架空テスト理由",
        )


class FamilyAccountRegistrationTests(FamilyAccountBaseTests):
    def test_registers_for_prestart_active_and_suspended_no4_with_fixed_initial_values(self):
        today = timezone.localdate()
        facility_users = (
            self.make_facility_user(name="開始前"),
            self.make_facility_user(name="利用中", start_date=today - timedelta(days=2)),
            self.make_facility_user(
                name="休止", start_date=today - timedelta(days=30), suspension_start_date=today - timedelta(days=2),
            ),
        )
        for facility_user in facility_users:
            with self.subTest(facility_user=facility_user.full_name):
                account = register_family_account(self.request, facility_user.pk, {
                    "account_type": SystemUser.AccountType.FAMILY,
                    "full_name": facility_user.contact_name,
                    "name_kana": "カクウマドグチ",
                    "user_relationship": "子",
                    "email": "separate@example.test",
                    "phone": "03-1234-5678",
                })
                self.assertRegex(account.login_identifier, r"^PA-[A-Z2-9]{12}$")
                self.assertTrue(set(account.login_identifier[3:]).isdisjoint(set("01ILO")))
                self.assertEqual(account.facility_user_id, facility_user.pk)
                self.assertEqual(account.permission_role_id, self.family_role.pk)
                self.assertEqual(account.account_status, SystemUser.AccountStatus.ENABLED)
                self.assertEqual(account.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
                self.assertFalse(account.has_usable_password())
                self.assertEqual(account.auto_disable_setting, SystemUser.AutoDisableSetting.UNDETERMINED)
                self.assertIsNone(account.auto_disable_grace_days)
                self.assertFalse(account.auto_disable_exempt)
                self.assertEqual(account.email, "separate@example.test")
                self.assertNotEqual(account.email, facility_user.contact_email)
                self.assertEqual(
                    OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(account.pk)).count(),
                    1,
                )

    def test_person_relationship_is_derived_and_account_details_are_not_copied_from_no4(self):
        facility_user = self.make_facility_user(start_date=timezone.localdate() - timedelta(days=1))
        account = register_family_account(self.request, facility_user.pk, {
            "account_type": SystemUser.AccountType.PERSON,
            "full_name": facility_user.full_name,
            "name_kana": facility_user.name_kana,
            "user_relationship": "改ざん値",
            "email": "person@example.test",
            "phone": "",
        })
        self.assertEqual(account.user_relationship, "本人")
        self.assertEqual(account.email, "person@example.test")
        self.assertEqual(account.phone, "")

    def test_form_has_no_role_selector_and_requires_name(self):
        form = FamilyAccountRegistrationForm(data={
            "account_type": SystemUser.AccountType.FAMILY,
            "full_name": "",
            "confirm_registration": "on",
        })
        self.assertNotIn("permission_role", form.fields)
        self.assertFalse(form.is_valid())
        self.assertIn("full_name", form.errors)

    def test_rejects_ended_and_duplicate_accounts_even_when_existing_account_is_disabled(self):
        today = timezone.localdate()
        ended = self.make_facility_user(start_date=today - timedelta(days=20), end_date=today - timedelta(days=1))
        with self.assertRaises(FamilyAccountError):
            register_family_account(self.request, ended.pk, {"account_type": SystemUser.AccountType.FAMILY, "full_name": "架空"})

        active = self.make_facility_user(start_date=today - timedelta(days=2))
        existing = self.make_account(active, account_status=SystemUser.AccountStatus.DISABLED)
        with self.assertRaisesRegex(FamilyAccountError, "既にアカウント"):
            register_family_account(self.request, active.pk, {"account_type": SystemUser.AccountType.PERSON, "full_name": "架空"})
        self.assertEqual(SystemUser.objects.filter(facility_user=active).count(), 1)
        self.assertEqual(existing.account_status, SystemUser.AccountStatus.DISABLED)

    def test_missing_disabled_or_inconsistent_fixed_role_blocks_registration(self):
        facility_user = self.make_facility_user(start_date=timezone.localdate())
        self.family_role.status = PermissionRole.Status.DISABLED
        self.family_role.save(update_fields=("status",))
        with self.assertRaisesRegex(FamilyAccountError, "固定ロール"):
            register_family_account(self.request, facility_user.pk, {"account_type": SystemUser.AccountType.FAMILY, "full_name": "架空"})
        self.family_role.status = PermissionRole.Status.ENABLED
        self.family_role.save(update_fields=("status",))
        FunctionPermission.objects.filter(
            permission_role=self.family_role, business_function="MESSAGE_MANAGE",
        ).update(delete_permission="DENY")
        with self.assertRaisesRegex(FamilyAccountError, "固定ロール"):
            register_family_account(self.request, facility_user.pk, {"account_type": SystemUser.AccountType.FAMILY, "full_name": "架空"})

    def test_registration_and_audit_are_atomic_and_permission_is_checked(self):
        facility_user = self.make_facility_user(start_date=timezone.localdate())
        with patch("core.services.family_accounts._record_history", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(FamilyAccountError):
                register_family_account(self.request, facility_user.pk, {
                    "account_type": SystemUser.AccountType.FAMILY, "full_name": "架空"
                })
        self.assertFalse(SystemUser.objects.filter(facility_user=facility_user).exists())

        FunctionPermission.objects.filter(
            permission_role=self.manager_role, business_function="FAMILY_ACCOUNT",
        ).update(create_permission="DENY")
        with self.assertRaisesRegex(FamilyAccountError, "権限"):
            register_family_account(self.request, facility_user.pk, {
                "account_type": SystemUser.AccountType.FAMILY, "full_name": "架空"
            })

    def test_family_role_matrix_matches_latest_fr03_with_other_functions_denied(self):
        from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS

        rows = {row.business_function: row for row in FunctionPermission.objects.filter(permission_role=self.family_role)}
        self.assertEqual(set(rows), set(APPLICABLE_OPERATIONS))
        self.assertEqual(rows["NOTEBOOK_MANAGE"].view_permission, "ALLOW")
        self.assertEqual(rows["NOTEBOOK_MANAGE"].create_permission, "DENY")
        self.assertEqual(rows["NOTEBOOK_MANAGE"].confirm_permission, "NOT_APPLICABLE")
        self.assertEqual(rows["MESSAGE_MANAGE"].view_permission, "ALLOW")
        self.assertEqual(rows["MESSAGE_MANAGE"].create_permission, "ALLOW")
        self.assertEqual(rows["MESSAGE_MANAGE"].edit_permission, "ALLOW")
        self.assertEqual(rows["MESSAGE_MANAGE"].delete_permission, "ALLOW")
        self.assertEqual(rows["FAMILY_ACCOUNT"].view_permission, "DENY")
        self.assertTrue(all(
            getattr(rows[function], field) == value
            for function, row in rows.items()
            for field, value in expected_family_permission_values(function).items()
        ))

    def test_fixed_role_database_constraint_allows_only_name_group_pair(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PermissionRole.objects.create(
                    role_name=FAMILY_ROLE_NAME,
                    target_account_group=PermissionRole.AccountGroup.STAFF,
                    status=PermissionRole.Status.ENABLED,
                )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PermissionRole.objects.create(
                    role_name="任意家族ロール",
                    target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
                    status=PermissionRole.Status.ENABLED,
                )


class FamilyCredentialIssuanceTests(FamilyAccountBaseTests):
    def _client_with_authenticated_family_session(self, account):
        from django.conf import settings
        from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, load_backend
        from django.contrib.sessions.backends.db import SessionStore
        from django.test import Client

        client = Client()
        backend_path = "core.test_family_accounts.FamilySessionTestBackend"
        client.force_login(account, backend=backend_path)
        session_key = client.cookies[settings.SESSION_COOKIE_NAME].value
        values = SessionStore(session_key=session_key).load()
        self.assertEqual(values.get(SESSION_KEY), str(account.pk), values)
        self.assertEqual(values.get(BACKEND_SESSION_KEY), backend_path, values)
        self.assertEqual(values.get(HASH_SESSION_KEY), account.get_session_auth_hash(), values)
        self.assertIsNotNone(load_backend(values[BACKEND_SESSION_KEY]).get_user(account.pk))
        return client

    def _assert_old_session_is_cleared(self, client):
        from django.contrib.auth import SESSION_KEY
        from django.urls import reverse

        response = client.get(reverse("family-account-list"))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.wsgi_request.user.is_authenticated)
        self.assertNotIn(SESSION_KEY, response.wsgi_request.session)

    @override_settings(
        AUTHENTICATION_BACKENDS=["core.test_family_accounts.FamilySessionTestBackend"],
        EMAIL_HOST="smtp.example.test",
        DEFAULT_FROM_EMAIL="no-reply@example.test",
        EMAIL_USE_TLS=True,
        EMAIL_USE_SSL=False,
        PROJECT_A_LOGIN_URL="https://example.test/staff/login/",
        PROJECT_A_SUPPORT_CONTACT="support@example.test",
    )
    @patch("core.services.credential_issuance.send_mail", return_value=1)
    def test_family_and_person_existing_sessions_are_invalidated_after_reissue(self, send_mail):
        from django.urls import reverse
        from core.services.credential_issuance import issue_family_credentials

        for index, account_type in enumerate((SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON)):
            with self.subTest(account_type=account_type):
                facility_user = self.make_facility_user(
                    name=f"再発行対象{index}",
                    start_date=timezone.localdate() - timedelta(days=1),
                )
                account = self.make_account(
                    facility_user,
                    account_type=account_type,
                    credential_status=SystemUser.CredentialStatus.REGULAR,
                )
                account.set_password("Existing-Regular-Credential-123!")
                account.save(update_fields=("password",))
                client = self._client_with_authenticated_family_session(account)

                before = client.get(reverse("family-account-list"))
                self.assertEqual(before.status_code, 403)
                self.assertTrue(before.wsgi_request.user.is_authenticated)
                self.assertEqual(before.wsgi_request.user.pk, account.pk)

                result = issue_family_credentials(
                    self.request,
                    account.pk,
                    self.evidence(recipient_category=account_type),
                    reissue=True,
                )
                account.refresh_from_db()
                self.assertEqual(account.credential_status, SystemUser.CredentialStatus.TEMPORARY)
                self.assertEqual(account.issuance_id, result["issuance_id"])

                self._assert_old_session_is_cleared(client)

        self.assertEqual(send_mail.call_count, 2)

    @override_settings(
        AUTHENTICATION_BACKENDS=["core.test_family_accounts.FamilySessionTestBackend"],
        EMAIL_HOST="smtp.example.test",
        DEFAULT_FROM_EMAIL="no-reply@example.test",
        EMAIL_USE_TLS=True,
        EMAIL_USE_SSL=False,
        PROJECT_A_LOGIN_URL="https://example.test/staff/login/",
        PROJECT_A_SUPPORT_CONTACT="support@example.test",
    )
    def test_family_and_person_existing_sessions_are_invalidated_after_emergency_revoke(self):
        from django.urls import reverse
        from core.services.credential_issuance import revoke_family_credentials

        for index, account_type in enumerate((SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON)):
            with self.subTest(account_type=account_type):
                facility_user = self.make_facility_user(
                    name=f"緊急失効対象{index}",
                    start_date=timezone.localdate() - timedelta(days=1),
                )
                account = self.make_account(
                    facility_user,
                    account_type=account_type,
                    credential_status=SystemUser.CredentialStatus.REGULAR,
                )
                account.set_password("Existing-Regular-Credential-123!")
                account.save(update_fields=("password",))
                client = self._client_with_authenticated_family_session(account)

                before = client.get(reverse("family-account-list"))
                self.assertEqual(before.status_code, 403)
                self.assertTrue(before.wsgi_request.user.is_authenticated)
                self.assertEqual(before.wsgi_request.user.pk, account.pk)

                revoke_family_credentials(
                    self.request,
                    account.pk,
                    self.evidence(recipient_category=account_type),
                )
                account.refresh_from_db()
                self.assertEqual(account.credential_status, SystemUser.CredentialStatus.REVOKED)
                self.assertEqual(account.account_status, SystemUser.AccountStatus.ENABLED)
                self.assertFalse(account.has_usable_password())

                self._assert_old_session_is_cleared(client)

    @override_settings(
        EMAIL_HOST="smtp.example.test",
        DEFAULT_FROM_EMAIL="no-reply@example.test",
        EMAIL_USE_TLS=True,
        EMAIL_USE_SSL=False,
        PROJECT_A_LOGIN_URL="https://example.test/staff/login/",
        PROJECT_A_SUPPORT_CONTACT="support@example.test",
    )
    @patch("core.services.credential_issuance.send_mail", return_value=1)
    def test_issues_once_to_no4_window_email_and_activates_only_after_smtp_acceptance(self, send_mail):
        from core.services.credential_issuance import issue_family_credentials

        facility_user = self.make_facility_user(start_date=timezone.localdate() - timedelta(days=1))
        account = self.make_account(facility_user)
        started = timezone.now()
        result = issue_family_credentials(self.request, account.pk, self.evidence())
        account.refresh_from_db()

        self.assertEqual(send_mail.call_count, 1)
        self.assertEqual(send_mail.call_args.kwargs["recipient_list"], [facility_user.contact_email])
        self.assertNotIn(account.email, send_mail.call_args.kwargs["recipient_list"])
        self.assertEqual(result["credential_status"], SystemUser.CredentialStatus.TEMPORARY)
        self.assertEqual(account.credential_status, SystemUser.CredentialStatus.TEMPORARY)
        self.assertTrue(account.has_usable_password())
        self.assertEqual(account.issuance_id, result["issuance_id"])
        self.assertGreaterEqual(account.temporary_expires_at, started + timedelta(hours=167))
        self.assertLessEqual(account.temporary_expires_at, started + timedelta(hours=168, seconds=2))
        history = OperationHistory.objects.filter(
            target_entity="No.1", target_record_id=str(account.pk),
            change_details__after__credential_status=SystemUser.CredentialStatus.TEMPORARY,
        ).latest("operated_at")
        self.assertEqual(history.change_details["issuance_id"], str(result["issuance_id"]))
        self.assertEqual(SystemLog.objects.latest("occurred_at").related_info["issuance_id"], str(result["issuance_id"]))
        self.assertNotIn("一時パスワード", str(history.change_details))
        self.assertNotIn("no1@example.test", str(history.change_details))

    @override_settings(
        EMAIL_HOST="smtp.example.test", DEFAULT_FROM_EMAIL="no-reply@example.test", EMAIL_USE_TLS=True,
        EMAIL_USE_SSL=False, PROJECT_A_LOGIN_URL="https://example.test/login/", PROJECT_A_SUPPORT_CONTACT="support@example.test",
    )
    @patch("core.services.credential_issuance.send_mail")
    def test_missing_no4_email_blocks_sending_even_if_no1_email_exists(self, send_mail):
        from core.services.credential_issuance import CredentialOperationError, issue_family_credentials

        facility_user = self.make_facility_user(start_date=timezone.localdate(), contact_email="")
        account = self.make_account(facility_user)
        with self.assertRaisesRegex(CredentialOperationError, "No.4窓口メール"):
            issue_family_credentials(self.request, account.pk, self.evidence())
        send_mail.assert_not_called()
        account.refresh_from_db()
        self.assertEqual(account.credential_status, SystemUser.CredentialStatus.NOT_ISSUED)
        self.assertFalse(account.has_usable_password())

    @override_settings(
        EMAIL_HOST="smtp.example.test", DEFAULT_FROM_EMAIL="no-reply@example.test", EMAIL_USE_TLS=True,
        EMAIL_USE_SSL=False, PROJECT_A_LOGIN_URL="https://example.test/login/", PROJECT_A_SUPPORT_CONTACT="support@example.test",
    )
    @patch("core.services.credential_issuance.send_mail", side_effect=TimeoutError("uncertain"))
    def test_smtp_result_unknown_revokes_and_never_automatically_retries(self, send_mail):
        from core.services.credential_issuance import CredentialOperationError, issue_family_credentials

        facility_user = self.make_facility_user(start_date=timezone.localdate())
        account = self.make_account(facility_user)
        with self.assertRaisesRegex(CredentialOperationError, "結果不明"):
            issue_family_credentials(self.request, account.pk, self.evidence())
        self.assertEqual(send_mail.call_count, 1)
        account.refresh_from_db()
        self.assertEqual(account.credential_status, SystemUser.CredentialStatus.REVOKED)
        self.assertFalse(account.has_usable_password())
        self.assertEqual(SystemLog.objects.latest("occurred_at").log_level, SystemLog.LogLevel.ERROR)

    @override_settings(
        EMAIL_HOST="smtp.example.test", DEFAULT_FROM_EMAIL="no-reply@example.test", EMAIL_USE_TLS=True,
        EMAIL_USE_SSL=False, PROJECT_A_LOGIN_URL="https://example.test/login/", PROJECT_A_SUPPORT_CONTACT="support@example.test",
    )
    @patch("core.services.credential_issuance.send_mail", return_value=1)
    def test_rejects_mismatch_and_reissue_replaces_existing_secret(self, send_mail):
        from core.services.credential_issuance import CredentialOperationError, issue_family_credentials

        facility_user = self.make_facility_user(start_date=timezone.localdate())
        account = self.make_account(facility_user)
        with self.assertRaisesRegex(CredentialOperationError, "本人確認"):
            issue_family_credentials(self.request, account.pk, self.evidence(result="不一致"))
        send_mail.assert_not_called()
        first = issue_family_credentials(self.request, account.pk, self.evidence())
        second = issue_family_credentials(self.request, account.pk, self.evidence(), reissue=True)
        self.assertEqual(send_mail.call_count, 2)
        self.assertNotEqual(first["issuance_id"], second["issuance_id"])
        account.refresh_from_db()
        self.assertEqual(account.issuance_id, second["issuance_id"])

    def test_emergency_revoke_keeps_business_status_separate_and_invalidates_password(self):
        from core.services.credential_issuance import revoke_family_credentials

        facility_user = self.make_facility_user(start_date=timezone.localdate() - timedelta(days=1))
        account = self.make_account(
            facility_user,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            account_status=SystemUser.AccountStatus.ENABLED,
        )
        account.set_password("Never-Store-This-Plaintext-123!")
        account.save(update_fields=("password",))
        revoke_family_credentials(self.request, account.pk, self.evidence())
        account.refresh_from_db()
        self.assertEqual(account.account_status, SystemUser.AccountStatus.ENABLED)
        self.assertEqual(account.credential_status, SystemUser.CredentialStatus.REVOKED)
        self.assertFalse(account.has_usable_password())
        self.assertIsNone(account.temporary_expires_at)
        self.assertNotIn("Never-Store-This-Plaintext", str(OperationHistory.objects.latest("operated_at").change_details))


class FamilyAccountLifecycleTests(FamilyAccountBaseTests):
    def test_manual_stop_requires_ended_active_account_and_keeps_auto_disable_values(self):
        today = timezone.localdate()
        active = self.make_facility_user(start_date=today - timedelta(days=10))
        with self.assertRaisesRegex(FamilyAccountError, "利用終了"):
            account = self.make_account(active)
            change_family_account_status(self.request, account.pk, action="stop")

        ended = self.make_facility_user(start_date=today - timedelta(days=50), end_date=today - timedelta(days=10))
        account = self.make_account(
            ended,
            auto_disable_setting=SystemUser.AutoDisableSetting.ON,
            auto_disable_grace_days=3,
            auto_disable_exempt=False,
        )
        stopped = change_family_account_status(self.request, account.pk, action="stop")
        self.assertEqual(stopped.account_status, SystemUser.AccountStatus.DISABLED)
        self.assertEqual(stopped.auto_disable_setting, SystemUser.AutoDisableSetting.ON)
        self.assertEqual(stopped.auto_disable_grace_days, 3)
        self.assertFalse(stopped.auto_disable_exempt)
        history = OperationHistory.objects.latest("operated_at")
        self.assertEqual(history.change_details["reason"], "利用終了に伴う手動停止")

    def test_manual_reactivation_needs_reason_sets_exemption_and_preserves_other_values(self):
        today = timezone.localdate()
        ended = self.make_facility_user(start_date=today - timedelta(days=50), end_date=today - timedelta(days=10))
        account = self.make_account(
            ended,
            account_status=SystemUser.AccountStatus.DISABLED,
            auto_disable_setting=SystemUser.AutoDisableSetting.ON,
            auto_disable_grace_days=5,
            auto_disable_exempt=False,
        )
        with self.assertRaisesRegex(FamilyAccountError, "理由"):
            change_family_account_status(self.request, account.pk, action="reactivate")
        changed = change_family_account_status(self.request, account.pk, action="reactivate", reason="架空確認後の再開")
        self.assertEqual(changed.account_status, SystemUser.AccountStatus.ENABLED)
        self.assertTrue(changed.auto_disable_exempt)
        self.assertEqual(changed.auto_disable_setting, SystemUser.AutoDisableSetting.ON)
        self.assertEqual(changed.auto_disable_grace_days, 5)
        self.assertEqual(changed.permission_role_id, self.family_role.pk)
        self.assertEqual(changed.facility_user_id, ended.pk)

    def test_deadline_display_and_reactivation_are_derived_without_mutating_no4(self):
        today = timezone.localdate()
        ended = self.make_facility_user(start_date=today - timedelta(days=30), end_date=today - timedelta(days=5))
        account = self.make_account(
            ended,
            auto_disable_setting=SystemUser.AutoDisableSetting.ON,
            auto_disable_grace_days=2,
            auto_disable_exempt=False,
        )
        self.assertTrue(deadline_access_stopped(account, ended, as_of=today))
        rows = list_family_account_rows()
        row = next(row for row in rows if row["facility_user"].pk == ended.pk)
        self.assertTrue(row["deadline_stopped"])
        before = (ended.start_date, ended.end_date, ended.contact_email)
        changed = change_family_account_status(self.request, account.pk, action="reactivate", reason="架空確認")
        self.assertTrue(changed.auto_disable_exempt)
        ended.refresh_from_db()
        self.assertEqual((ended.start_date, ended.end_date, ended.contact_email), before)

    def test_prestart_cancellation_cannot_be_reactivated_and_state_is_not_inferred_from_end_only(self):
        today = timezone.localdate()
        canceled = self.make_facility_user(end_date=today - timedelta(days=3))
        account = self.make_account(canceled, account_status=SystemUser.AccountStatus.DISABLED)
        with self.assertRaisesRegex(FamilyAccountError, "初回利用前"):
            change_family_account_status(self.request, account.pk, action="reactivate", reason="架空")


class FamilyAccountViewPermissionTests(FamilyAccountBaseTests):
    def test_list_and_registration_screens_check_independent_view_and_create_permissions(self):
        from django.core.exceptions import PermissionDenied
        from core.views import family_account_list, family_account_new

        facility_user = self.make_facility_user(start_date=timezone.localdate())
        list_request = self.factory.get("/staff/family-accounts/")
        list_request.user = self.actor
        self.assertEqual(family_account_list(list_request).status_code, 200)

        create_request = self.factory.get(f"/staff/family-accounts/new/?facility_user_id={facility_user.pk}")
        create_request.user = self.actor
        self.assertEqual(family_account_new(create_request).status_code, 200)

        FunctionPermission.objects.filter(
            permission_role=self.manager_role, business_function="FAMILY_ACCOUNT",
        ).update(create_permission="DENY")
        denied_create = self.factory.get(f"/staff/family-accounts/new/?facility_user_id={facility_user.pk}")
        denied_create.user = self.actor
        with self.assertRaises(PermissionDenied):
            family_account_new(denied_create)
        still_can_view = self.factory.get("/staff/family-accounts/")
        still_can_view.user = self.actor
        self.assertEqual(family_account_list(still_can_view).status_code, 200)

    def test_detail_read_is_denied_without_view_even_when_manage_is_allowed(self):
        from django.core.exceptions import PermissionDenied
        from core.views import family_account_detail

        facility_user = self.make_facility_user(start_date=timezone.localdate())
        account = self.make_account(facility_user)
        FunctionPermission.objects.filter(
            permission_role=self.manager_role, business_function="FAMILY_ACCOUNT",
        ).update(view_permission="DENY")
        request = self.factory.get(f"/staff/family-accounts/{account.pk}/")
        request.user = self.actor
        with self.assertRaises(PermissionDenied):
            family_account_detail(request, account_id=account.pk)


@override_settings(
    AUTHENTICATION_BACKENDS=['core.test_family_accounts.FamilySessionTestBackend'],
    EMAIL_HOST='smtp.example.test', DEFAULT_FROM_EMAIL='no-reply@example.test', EMAIL_USE_TLS=True,
    PROJECT_A_LOGIN_URL='https://example.test/login/', PROJECT_A_SUPPORT_CONTACT='support@example.test',
)
class FamilyAccountDetailSecurityTests(FamilyAccountBaseTests):
    def setUp(self):
        super().setUp()
        from django.test import Client
        self.facility = self.make_facility_user(start_date=timezone.localdate() - timedelta(days=20), end_date=timezone.localdate() - timedelta(days=1))
        self.account = self.make_account(self.facility, phone='090-1234-5678')
        self.path = f'/staff/family-accounts/{self.account.pk}/'
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.actor, backend='core.test_family_accounts.FamilySessionTestBackend')
        self.client.get(self.path)
        self.csrf = self.client.cookies['csrftoken'].value
        self.evidence_data = dict(section='credential', credential_action='issue', verification_method='独立照合', verification_result='一致', recipient_category='家族', recipient_authority_result='確認済み', identity_confirmation_reference='記録', maintenance_record_reference='記録', facility_approval_reference='記録', operator_reference='記録', reason='検証', confirm_change='on')

    def permissions(self, view, manage):
        FunctionPermission.objects.filter(permission_role=self.manager_role, business_function='FAMILY_ACCOUNT').update(view_permission='ALLOW' if view else 'DENY', manage_permission='ALLOW' if manage else 'DENY')

    def post(self, path, data):
        return self.client.post(path, data, HTTP_X_CSRFTOKEN=self.csrf)

    def test_permission_before_target_and_invalid_sections(self):
        missing = '/staff/family-accounts/999999999/'
        for view, manage in ((True, True), (True, False), (False, True), (False, False)):
            self.permissions(view, manage)
            self.assertEqual(self.client.get(self.path).status_code, 200 if view else 403)
            self.assertEqual(self.client.get(missing).status_code, 404 if view else 403)
            for section in (None, '', 'unknown'):
                data = {} if section is None else {'section': section}
                for path in (self.path, missing):
                    self.assertEqual(self.post(path, data).status_code, 400 if manage else 403)
            if not manage:
                for path in (self.path, missing):
                    self.assertEqual(self.post(path, self.evidence_data).status_code, 403)
                    self.assertEqual(self.post(path, {'section': 'status', 'action': 'stop', 'confirm_change': 'on'}).status_code, 403)
        self.assertEqual(self.client.post(self.path, {'section': 'status'}).status_code, 403)

    @patch('core.services.credential_issuance.send_mail')
    def test_manage_without_view_uniform_failure_and_no_unauthorized_effects(self, send_mail):
        self.permissions(False, True)
        before = (self.account.password, self.account.credential_status, self.account.account_status, OperationHistory.objects.count())
        responses = [self.post('/staff/family-accounts/999999999/', self.evidence_data),
                     self.post(self.path, {'section': 'credential'}),
                     self.post(self.path, {'section': 'status', 'action': 'reactivate', 'reason': '検証', 'confirm_change': 'on'})]
        self.assertTrue(all(r.status_code == 400 for r in responses))
        self.assertEqual(responses[0].content, responses[1].content)
        self.assertEqual(responses[1].content, responses[2].content)
        for response in responses:
            self.assertEqual(response['Cache-Control'], 'no-store, private')
            self.assertNotContains(response, self.account.login_identifier, status_code=400)
            self.assertNotContains(response, self.account.full_name, status_code=400)
            self.assertNotContains(response, self.facility.contact_email, status_code=400)
            self.assertNotContains(response, 'recipient_category', status_code=400)
        self.account.refresh_from_db()
        self.assertEqual(before, (self.account.password, self.account.credential_status, self.account.account_status, OperationHistory.objects.count()))
        send_mail.assert_not_called()

    @patch('core.services.credential_issuance.send_mail', return_value=1)
    def test_manage_without_view_success_issue_reissue_revoke_and_status(self, send_mail):
        self.permissions(False, True)
        for action, expected in [('issue', SystemUser.CredentialStatus.TEMPORARY), ('reissue', SystemUser.CredentialStatus.TEMPORARY), ('revoke', SystemUser.CredentialStatus.REVOKED)]:
            response = self.post(self.path, {**self.evidence_data, 'credential_action': action})
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, '操作が完了しました')
            self.assertNotContains(response, self.account.login_identifier)
            self.assertNotIn('Location', response)
            self.assertEqual(response['Cache-Control'], 'no-store, private')
            self.account.refresh_from_db()
            self.assertEqual(self.account.credential_status, expected)
        self.assertEqual(send_mail.call_count, 2)
        self.assertEqual(send_mail.call_args.kwargs['recipient_list'], [self.facility.contact_email])
        self.assertEqual(OperationHistory.objects.filter(target_entity='No.1', target_record_id=str(self.account.pk)).count(), 5)
        for action, expected in [('stop', SystemUser.AccountStatus.DISABLED), ('reactivate', SystemUser.AccountStatus.ENABLED)]:
            response = self.post(self.path, {'section':'status', 'action':action, 'reason':'検証', 'confirm_change':'on'})
            self.assertEqual(response.status_code, 200)
            self.account.refresh_from_db()
            self.assertEqual(self.account.account_status, expected)
        self.assertTrue(self.account.auto_disable_exempt)
        self.assertEqual(OperationHistory.objects.filter(target_entity='No.1', target_record_id=str(self.account.pk)).count(), 7)
        self.assertEqual(self.client.get(self.path).status_code, 403)

    @patch('core.services.credential_issuance.send_mail', side_effect=TimeoutError('unknown'))
    def test_manage_without_view_send_failure_and_target_variants_are_uniform(self, send_mail):
        self.permissions(False, True)
        baseline = self.post('/staff/family-accounts/999999999/', self.evidence_data)
        invalid = self.post(self.path, {'section':'credential'})
        failed = self.post(self.path, self.evidence_data)
        self.account.refresh_from_db()
        self.assertEqual(self.account.credential_status, SystemUser.CredentialStatus.REVOKED)
        self.assertEqual(send_mail.call_count, 1)
        self.assertEqual(baseline.status_code, 400)
        self.assertEqual(baseline.content, invalid.content)
        self.assertEqual(baseline.content, failed.content)
        self.assertNotContains(failed, self.account.login_identifier, status_code=400)
        person = self.make_account(self.make_facility_user(), account_type=SystemUser.AccountType.PERSON)
        person_response = self.post(f'/staff/family-accounts/{person.pk}/', {'section':'credential'})
        self.assertEqual(person_response.content, baseline.content)
        self.account.refresh_from_db()
        revoked_response = self.post(self.path, {'section':'credential'})
        self.assertEqual(revoked_response.content, baseline.content)

    @patch('core.services.credential_issuance.send_mail', return_value=1)
    def test_view_and_manage_normal_operations_preserve_detail_and_redirect(self, send_mail):
        self.permissions(True, True)
        self.assertEqual(self.client.get(self.path).status_code, 200)
        for action in ('issue', 'reissue', 'revoke'):
            response = self.post(self.path, {**self.evidence_data, 'credential_action':action})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response['Location'].endswith('?credential=updated'))
        self.assertEqual(send_mail.call_count, 2)
        for action in ('stop', 'reactivate'):
            response = self.post(self.path, {'section':'status', 'action':action, 'reason':'検証', 'confirm_change':'on'})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response['Location'].endswith('?status=updated'))
        self.account.refresh_from_db()
        self.assertTrue(self.account.auto_disable_exempt)
        self.assertEqual(OperationHistory.objects.filter(target_entity='No.1', target_record_id=str(self.account.pk)).count(), 7)
        error = self.post(self.path, {'section':'status'})
        self.assertEqual(error.status_code, 200)
        self.assertContains(error, '家族・本人アカウント詳細')

    def test_permissions_are_rechecked_after_operation(self):
        def lose_view(*args, **kwargs):
            self.permissions(False, True)
        with patch('core.views.change_family_account_status', side_effect=lose_view):
            response = self.post(self.path, {'section':'status', 'action':'stop', 'confirm_change':'on'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '操作が完了しました')
        self.assertNotContains(response, self.account.login_identifier)
        self.permissions(True, True)
        def lose_manage(*args, **kwargs):
            self.permissions(True, False)
        with patch('core.views.change_family_account_status', side_effect=lose_manage):
            response = self.post(self.path, {'section':'status', 'action':'stop', 'confirm_change':'on'})
        self.assertEqual(response.status_code, 403)

@override_settings(AUTHENTICATION_BACKENDS=['core.test_family_accounts.FamilySessionTestBackend'])
class A46ListExperienceTests(FamilyAccountBaseTests):
    def setUp(self):
        super().setUp()
        from django.test import Client
        today = timezone.localdate()
        self.before = self.make_facility_user(name='前田', start_date=today + timedelta(days=2))
        self.active = self.make_facility_user(name='青木', start_date=today - timedelta(days=30))
        self.paused = self.make_facility_user(name='休止', start_date=today - timedelta(days=30), suspension_start_date=today - timedelta(days=2))
        self.ended = self.make_facility_user(name='終了', start_date=today - timedelta(days=60), end_date=today - timedelta(days=10))
        for item, kana in ((self.before, 'マエダ'), (self.active, 'アオキ'), (self.paused, 'キュウシ'), (self.ended, 'シュウリョウ')):
            item.name_kana = kana
            item.save(update_fields=['name_kana'])
        self.family = self.make_account(self.active, full_name='家族利用者')
        self.person = self.make_account(self.ended, account_type=SystemUser.AccountType.PERSON, account_status=SystemUser.AccountStatus.ENABLED, auto_disable_setting=SystemUser.AutoDisableSetting.ON, auto_disable_grace_days=1)
        self.client = Client()
        self.client.force_login(self.actor, backend='core.test_family_accounts.FamilySessionTestBackend')
        self.path = '/staff/family-accounts/'

    def ids(self, params=None):
        response = self.client.get(self.path, params or {})
        self.assertEqual(response.status_code, 200)
        return [row['facility_user'].pk for row in response.context['rows']]

    def test_initial_three_states_ignore_unrelated_parameters_and_no_writes(self):
        before = (SystemUser.objects.count(), OperationHistory.objects.count())
        self.assertEqual(self.ids(), [self.active.pk, self.paused.pk, self.before.pk])
        self.assertEqual(self.ids({'utm_source':'test'}), self.ids())
        self.assertEqual(before, (SystemUser.objects.count(), OperationHistory.objects.count()))
        response = self.client.get(self.path)
        self.assertContains(response, '未登録')
        self.assertContains(response, '施設利用者氏名・カナ')
        self.assertContains(response, '期限停止')
        self.assertNotContains(response, '認証状態')

    def test_individual_name_status_and_registration_filters(self):
        self.assertEqual(self.ids({'facility_name':'青'}), [self.active.pk])
        self.assertEqual(self.ids({'facility_kana':'マエ'}), [self.before.pk])
        self.assertEqual(self.ids({'account_name':'家族'}), [self.active.pk])
        self.assertEqual(self.ids({'statuses':['利用終了']}), [self.ended.pk])
        self.assertEqual(self.ids({'registration':'unregistered'}), [self.paused.pk, self.before.pk])
        self.assertEqual(self.ids({'registration':'registered'}), [self.active.pk])
        self.assertEqual(self.ids({'search_submitted':'1'}), [])

    def test_combined_or_and_deadline_sort_and_no_match(self):
        self.assertEqual(self.ids({'statuses':['利用中','利用終了'], 'account_types':['家族','本人']}), [self.active.pk, self.ended.pk])
        self.assertEqual(self.ids({'statuses':['利用中','利用終了'], 'account_types':['本人'], 'account_states':['有効'], 'deadline_only':'on'}), [self.ended.pk])
        self.assertEqual(self.ids({'account_types':['本人']}), [])
        self.assertEqual(self.ids({'account_states':['無効']}), [])
        self.assertEqual(self.ids({'kana_order':'desc'}), [self.before.pk, self.paused.pk, self.active.pk])
        self.assertEqual(self.ids({'facility_name':'存在しない'}), [])
        self.assertContains(self.client.get(self.path, {'facility_name':'存在しない'}), '該当する利用者はいません')

    def test_invalid_filter_fails_closed_and_registration_link_respects_status(self):
        self.assertEqual(self.ids({'statuses':['不正']}), [])
        self.assertEqual(self.ids({'kana_order':'invalid'}), [])
        response = self.client.get(self.path, {'statuses':['利用終了']})
        self.assertContains(response, '期限により停止')
        self.assertNotContains(response, '?facility_user_id=%s' % self.ended.pk)
        self.assertContains(self.client.get(self.path), '全条件解除')

    def test_nine_columns_invalid_selection_and_no1_state_filters(self):
        from html.parser import HTMLParser
        class HeaderCounter(HTMLParser):
            def __init__(self):
                super().__init__()
                self.headers = 0
            def handle_starttag(self, tag, attrs):
                if tag == 'th': self.headers += 1
        parser = HeaderCounter()
        parser.feed(self.client.get(self.path).content.decode('utf-8'))
        self.assertEqual(parser.headers, 9)
        self.family.account_status = SystemUser.AccountStatus.DISABLED
        self.family.save(update_fields=['account_status'])
        self.assertEqual(self.ids({'account_states':['無効']}), [self.active.pk])
        self.assertEqual(self.ids({'registration':'unregistered', 'account_types':['家族']}), [])
        self.assertEqual(self.ids({'registration':'registered', 'account_states':['有効','無効']}), [self.active.pk])
        self.assertEqual(self.ids({'account_types':['不正']}), [])
        self.assertEqual(self.ids({'registration':'invalid'}), [])
