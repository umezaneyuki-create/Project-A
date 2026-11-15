"""Isolated 24-2 tests for family/person authentication and session guards."""

from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS
from core.models import (
    FacilityUser,
    FunctionPermission,
    LoginAttemptState,
    OperationHistory,
    PermissionRole,
    SystemLog,
    SystemUser,
)
from core.services.family_roles import FAMILY_ROLE_NAME, expected_family_permission_values


BACKEND = "core.services.staff_authentication.StaffAuthenticationBackend"
PASSWORD = "Temporary-Account-Password-1"


@override_settings(AUTHENTICATION_BACKENDS=[BACKEND])
class FamilyAuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.bulk_create([
            FunctionPermission(
                permission_role=cls.role,
                business_function=code,
                **expected_family_permission_values(code),
            )
            for code in APPLICABLE_OPERATIONS
        ])

    def make_user(self, account_type=SystemUser.AccountType.FAMILY, **changes):
        no4 = FacilityUser.objects.create(
            full_name="架空利用者",
            name_kana="カクウリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2026, 11, 1),
        )
        values = {
            "facility_user": no4,
            "permission_role": self.role,
            "full_name": "架空の家族" if account_type == SystemUser.AccountType.FAMILY else "架空利用者",
            "account_type": account_type,
            "account_status": SystemUser.AccountStatus.ENABLED,
            "credential_status": SystemUser.CredentialStatus.REGULAR,
            "auto_disable_setting": SystemUser.AutoDisableSetting.UNDETERMINED,
        }
        values.update(changes)
        user = SystemUser.objects.create_user(
            login_identifier=f"PA-AUTH{SystemUser.objects.count():08d}",
            password=PASSWORD,
            **values,
        )
        return user, no4

    def test_family_and_person_regular_login_show_minimal_home_and_post_logout(self):
        for kind in (SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON):
            with self.subTest(kind=kind):
                user, _ = self.make_user(kind)
                client = Client()
                response = client.post("/family/login/", {
                    "login_identifier": user.login_identifier,
                    "password": PASSWORD,
                })
                self.assertRedirects(response, "/family/")
                home = client.get("/family/")
                self.assertContains(home, "家族・本人としてログインしています")
                self.assertNotContains(home, user.full_name)
                self.assertContains(home, "連絡帳一覧")
                self.assertContains(home, "公開済みの連絡帳はありません")
                self.assertFalse(OperationHistory.objects.filter(target_record_id=str(user.pk)).exists())
                self.assertEqual(client.post("/family/logout/").status_code, 302)
                self.assertNotIn("_auth_user_id", client.session)

    def test_temporary_login_changes_password_without_auto_login_then_relogin(self):
        for kind in (SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON):
            with self.subTest(kind=kind):
                user, _ = self.make_user(
                    kind,
                    credential_status=SystemUser.CredentialStatus.TEMPORARY,
                    temporary_expires_at=timezone.now() + timedelta(hours=1),
                )
                user.set_password(PASSWORD)
                user.save(update_fields=("password",))
                client = Client()
                response = client.post("/family/login/", {
                    "login_identifier": user.login_identifier,
                    "password": PASSWORD,
                })
                self.assertContains(response, "パスワードを変更してください")
                self.assertNotIn("_auth_user_id", client.session)
                response = client.post("/family/change-temporary-password/", {
                    "login_identifier": user.login_identifier,
                    "temporary_password": PASSWORD,
                    "new_password": "New-Family-Password-2",
                    "confirm_password": "New-Family-Password-2",
                })
                self.assertContains(response, "再ログインしてください")
                user.refresh_from_db()
                self.assertEqual(user.credential_status, SystemUser.CredentialStatus.REGULAR)
                self.assertIsNone(user.temporary_expires_at)
                self.assertTrue(user.check_password("New-Family-Password-2"))
                self.assertEqual(client.session.get("_auth_user_id"), None)
                self.assertEqual(OperationHistory.objects.filter(
                    target_record_id=str(user.pk),
                    operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                ).count(), 1)
                response = client.post("/family/login/", {
                    "login_identifier": user.login_identifier,
                    "password": "New-Family-Password-2",
                })
                self.assertRedirects(response, "/family/")

    def test_temporary_credential_at_exact_expiry_is_rejected(self):
        now = timezone.now()
        user, _ = self.make_user(
            credential_status=SystemUser.CredentialStatus.TEMPORARY,
            temporary_expires_at=now,
        )
        user.set_password(PASSWORD)
        user.save(update_fields=("password",))
        with patch("core.services.staff_authentication.timezone.now", return_value=now):
            response = Client().post("/family/login/", {
                "login_identifier": user.login_identifier,
                "password": PASSWORD,
            })
        self.assertContains(response, "ログインIDまたはパスワードを確認")

    def test_valid_family_activity_renews_idle_expiry_and_expired_session_stays_expired(self):
        now = timezone.now()
        for kind in (SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON):
            with self.subTest(kind=kind):
                user, _ = self.make_user(kind)
                client = Client()
                with patch("django.utils.timezone.now", return_value=now):
                    login = client.post("/family/login/", {
                        "login_identifier": user.login_identifier,
                        "password": PASSWORD,
                    })
                self.assertEqual(login.status_code, 302)
                session_key = client.session.session_key

                with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=20)):
                    activity = client.get("/family/")
                self.assertEqual(activity.status_code, 200)
                expected_expiry = now + timedelta(minutes=50)
                self.assertEqual(Session.objects.get(session_key=session_key).expire_date, expected_expiry)

                with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=31)):
                    later_activity = client.get("/family/")
                self.assertEqual(later_activity.status_code, 200)
                expected_expiry = now + timedelta(minutes=61)
                self.assertEqual(Session.objects.get(session_key=session_key).expire_date, expected_expiry)

                with patch("django.utils.timezone.now", return_value=expected_expiry):
                    expired = client.get("/family/")
                self.assertEqual(expired.status_code, 302)
                self.assertNotIn("_auth_user_id", client.session)

    def test_invalid_family_search_does_not_renew_idle_expiry(self):
        now = timezone.now()
        user, _ = self.make_user()
        client = Client()
        with patch("django.utils.timezone.now", return_value=now):
            self.assertEqual(client.post("/family/login/", {
                "login_identifier": user.login_identifier,
                "password": PASSWORD,
            }).status_code, 302)
        session_key = client.session.session_key
        before = Session.objects.get(session_key=session_key).expire_date

        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=10)):
            invalid_search = client.get("/family/", {"date": "not-a-date"})
        self.assertEqual(invalid_search.status_code, 200)
        self.assertEqual(Session.objects.get(session_key=session_key).expire_date, before)
        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=15)):
            invalid_page = client.get("/family/", {"page": "not-a-number"})
        self.assertEqual(invalid_page.status_code, 200)
        self.assertEqual(Session.objects.get(session_key=session_key).expire_date, before)

    def test_invalid_account_role_permission_linkage_and_deadline_fail_closed(self):
        invalid_user, _ = self.make_user(account_status=SystemUser.AccountStatus.DISABLED)
        role_bad, _ = self.make_user()
        role_bad.permission_role.status = PermissionRole.Status.DISABLED
        role_bad.permission_role.save(update_fields=("status",))
        no4_missing, _ = self.make_user()
        no4_missing.facility_user = None
        no4_missing.save(update_fields=("facility_user",))
        indeterminate_ended, no4 = self.make_user(
            auto_disable_setting=SystemUser.AutoDisableSetting.UNDETERMINED,
        )
        no4.end_date = date(2026, 11, 1)
        no4.save(update_fields=("end_date",))
        for user in (invalid_user, role_bad, no4_missing, indeterminate_ended):
            with self.subTest(user=user.pk):
                response = Client().post("/family/login/", {
                    "login_identifier": user.login_identifier,
                    "password": PASSWORD,
                })
                self.assertContains(response, "ログインIDまたはパスワードを確認")

    def test_credential_states_and_exact_no3_matrix_are_required(self):
        accounts = []
        for state in (
            SystemUser.CredentialStatus.NOT_ISSUED,
            SystemUser.CredentialStatus.PREPARING,
            SystemUser.CredentialStatus.REVOKED,
        ):
            account, _ = self.make_user(credential_status=state)
            account.set_password(PASSWORD)
            account.save(update_fields=("password",))
            accounts.append(account)
        for user in accounts:
            with self.subTest(user=user.pk):
                response = Client().post("/family/login/", {
                    "login_identifier": user.login_identifier,
                    "password": PASSWORD,
                })
                self.assertContains(response, "ログインIDまたはパスワードを確認")

        matrix_bad, _ = self.make_user()
        permission = FunctionPermission.objects.get(
            permission_role=self.role,
            business_function="NOTEBOOK_MANAGE",
        )
        permission.create_permission = FunctionPermission.PermissionValue.ALLOW
        permission.save(update_fields=("create_permission",))
        response = Client().post("/family/login/", {
            "login_identifier": matrix_bad.login_identifier,
            "password": PASSWORD,
        })
        self.assertContains(response, "ログインIDまたはパスワードを確認")

    def test_failed_attempt_limit_blocks_correct_password_and_uses_shared_state(self):
        user, _ = self.make_user()
        client = Client()
        for _ in range(5):
            response = client.post("/family/login/", {
                "login_identifier": user.login_identifier,
                "password": "wrong-password",
            })
        self.assertContains(response, "ログインIDまたはパスワードを確認")
        state = LoginAttemptState.objects.get(target_type=LoginAttemptState.TargetType.LOGIN_ID)
        self.assertEqual(state.failure_count, 5)
        self.assertGreater(state.blocked_until, timezone.now())
        blocked = Client().post("/family/login/", {
            "login_identifier": user.login_identifier,
            "password": PASSWORD,
        })
        self.assertContains(blocked, "ログインIDまたはパスワードを確認")

    def test_account_disable_invalidates_existing_session_on_next_request(self):
        user, _ = self.make_user()
        client = Client()
        client.post("/family/login/", {"login_identifier": user.login_identifier, "password": PASSWORD})
        session = client.session
        self.assertEqual(session.get_expiry_age(), 1800)
        user.account_status = SystemUser.AccountStatus.DISABLED
        user.save(update_fields=("account_status",))
        response = client.get("/family/")
        self.assertRedirects(response, "/family/login/")
        self.assertNotIn("_auth_user_id", client.session)

    def test_dec064_deadline_boundary_off_exemption_and_facility_status_do_not_deny(self):
        today = timezone.localdate()
        ended, no4 = self.make_user(
            auto_disable_setting=SystemUser.AutoDisableSetting.ON,
            auto_disable_grace_days=3,
        )
        no4.end_date = today - timedelta(days=3)
        no4.save(update_fields=("end_date",))
        self.assertEqual(Client().post("/family/login/", {
            "login_identifier": ended.login_identifier, "password": PASSWORD,
        }).status_code, 302)
        no4.end_date = today - timedelta(days=4)
        no4.save(update_fields=("end_date",))
        self.assertContains(Client().post("/family/login/", {
            "login_identifier": ended.login_identifier, "password": PASSWORD,
        }), "ログインIDまたはパスワードを確認")

        off, no4_off = self.make_user(auto_disable_setting=SystemUser.AutoDisableSetting.OFF)
        no4_off.start_date = today - timedelta(days=60)
        no4_off.end_date = today - timedelta(days=30)
        no4_off.save(update_fields=("start_date", "end_date"))
        self.assertEqual(Client().post("/family/login/", {
            "login_identifier": off.login_identifier, "password": PASSWORD,
        }).status_code, 302)
        exempt, no4_exempt = self.make_user(
            auto_disable_setting=SystemUser.AutoDisableSetting.ON,
            auto_disable_grace_days=1,
            auto_disable_exempt=True,
        )
        no4_exempt.start_date = today - timedelta(days=60)
        no4_exempt.end_date = today - timedelta(days=30)
        no4_exempt.save(update_fields=("start_date", "end_date"))
        self.assertEqual(Client().post("/family/login/", {
            "login_identifier": exempt.login_identifier, "password": PASSWORD,
        }).status_code, 302)

    def test_family_session_is_invalidated_after_password_hash_changes(self):
        user, _ = self.make_user()
        client = Client()
        client.post("/family/login/", {"login_identifier": user.login_identifier, "password": PASSWORD})
        user.set_password("Changed-Password-After-Login-3")
        user.save(update_fields=("password",))
        response = client.get("/family/")
        self.assertRedirects(response, "/family/login/")
        self.assertNotIn("_auth_user_id", client.session)

    def test_family_session_cannot_open_staff_url_and_staff_cannot_open_family_home(self):
        family, _ = self.make_user()
        client = Client()
        client.post("/family/login/", {"login_identifier": family.login_identifier, "password": PASSWORD})
        response = client.get("/staff/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(client.session.get("_auth_user_id"), str(family.pk))

        staff_role = PermissionRole.objects.create(
            role_name="認証回帰職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        staff = SystemUser.objects.create_user(
            login_identifier="PA-AUTHSTAFF001", password=PASSWORD, permission_role=staff_role,
            full_name="架空職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        staff_client = Client()
        login = staff_client.post("/staff/login/", {
            "login_identifier": staff.login_identifier,
            "password": PASSWORD,
        })
        self.assertEqual(login.status_code, 302)
        response = staff_client.get("/family/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(staff_client.session.get("_auth_user_id"), str(staff.pk))

    def test_logout_requires_post_and_csrf(self):
        user, _ = self.make_user()
        client = Client(enforce_csrf_checks=True)
        login = client.post("/family/login/", {"login_identifier": user.login_identifier, "password": PASSWORD})
        self.assertEqual(login.status_code, 403)
        page = client.get("/family/login/")
        csrf = client.cookies["csrftoken"].value
        login = client.post("/family/login/", {
            "login_identifier": user.login_identifier,
            "password": PASSWORD,
            "csrfmiddlewaretoken": csrf,
        })
        self.assertEqual(login.status_code, 302)
        csrf = client.cookies["csrftoken"].value
        self.assertEqual(client.get("/family/logout/").status_code, 405)
        self.assertEqual(client.post("/family/logout/", {"csrfmiddlewaretoken": csrf}).status_code, 302)

    def test_no_password_or_identifier_is_written_to_auth_logs(self):
        user, _ = self.make_user()
        client = Client()
        client.post("/family/login/", {"login_identifier": user.login_identifier, "password": "wrong-secret"})
        serialized = " ".join(
            list(SystemLog.objects.values_list("event_details", flat=True))
            + [str(value) for row in SystemLog.objects.values_list("related_info", flat=True) for value in row.values()]
        )
        self.assertNotIn("wrong-secret", serialized)
        self.assertNotIn(user.login_identifier, serialized)
