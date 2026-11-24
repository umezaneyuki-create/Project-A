from __future__ import annotations

import argparse
from io import StringIO
import json
import hashlib
import secrets
import tempfile
from datetime import date, datetime, timezone as datetime_timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import authenticate
from django.core.management.base import CommandError
from django.core.management import call_command
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.management.commands.generate_synthetic_facility import (
    Command as GenerateSyntheticFacilityCommand,
    MEMORY_EMAIL_SETTINGS,
    _authenticated_operator,
    _register_synthetic_initial_operation_version,
    _register_synthetic_initial_weekly_plan,
    create_baseline_package,
    generate_synthetic_daily_records,
    generate_synthetic_foundation,
    prepare_initial_admin_credentials,
    _authenticated_synthetic_recorder,
    assert_audit_data_has_no_plaintext_credentials,
    restore_baseline_package,
    _weekly_values,
    SYNTHETIC_RESIDENT_SURNAMES,
    synthetic_facility_user_identity,
    validate_synthetic_database_name,
    verify_baseline_package,
    WEEKDAY_FIELDS,
    history_date_window,
    parse_reference_date,
    resolve_reference_date,
)
from core.management.commands.validate_synthetic_facility import (
    DATE_GENERATION_CLASSIFICATION,
    validate_foundation,
)
from core.models import (
    ActivityPlan,
    ActivityRecord,
    FacilityUser,
    FacilityOperationVersion,
    HealthMeasurementRecord,
    MealMenu,
    MealRecord,
    Notebook,
    NotebookPhotoRelation,
    OtherRecord,
    OperationHistory,
    Photo,
    PermissionRole,
    SystemLog,
    SystemSetting,
    SystemUser,
    WaterRecord,
    WeeklyPlanVersion,
)
from core.services.credential_issuance import VerificationEvidence
from core.services.facility_user_management import (
    FacilityUserOperationError,
    register_facility_user_start_date,
)
from core.services.facility_operations import (
    FacilityOperationError,
    register_initial_operation_version,
    register_weekly_plan,
)
from core.services.record_publication_defaults import (
    HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
    PUBLICATION_DEFAULTS_FORM_FIELDS,
    WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
)
from core.services.staff_permissions import has_staff_permission


class SyntheticReferenceDateTests(SimpleTestCase):
    def test_fixed_reference_date_produces_the_approved_fourteen_day_window(self):
        reference_date = parse_reference_date("2026-11-20")
        self.assertEqual(
            history_date_window(reference_date, 14),
            (date(2026, 11, 7), date(2026, 11, 20)),
        )

    def test_revised_isolated_database_window_ends_on_november_21(self):
        self.assertEqual(
            history_date_window(date(2026, 11, 21), 14),
            (date(2026, 11, 8), date(2026, 11, 21)),
        )

    def test_omitted_reference_date_preserves_local_today_behavior(self):
        expected = date(2026, 11, 20)
        with patch("core.management.commands.generate_synthetic_facility.timezone.localdate", return_value=expected):
            self.assertEqual(resolve_reference_date(), expected)
            self.assertEqual(history_date_window(None, 1), (expected, expected))

    def test_invalid_reference_dates_are_rejected(self):
        for value in ("2026/11/20", "20261120", "2026-02-30", ""):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                parse_reference_date(value)

    def test_history_days_outside_existing_range_are_rejected(self):
        for days in (0, 15, True, 1.5):
            with self.subTest(days=days), self.assertRaises(CommandError):
                history_date_window(date(2026, 11, 20), days)


class SyntheticResidentIdentityTests(SimpleTestCase):
    def test_approved_surname_mapping_and_gender_names_are_stable_and_sortable(self):
        expected_surnames = [
            ("山田", "ヤマダ"), ("青木", "アオキ"), ("西川", "ニシカワ"),
            ("加藤", "カトウ"), ("渡辺", "ワタナベ"), ("木村", "キムラ"),
            ("大野", "オオノ"), ("田中", "タナカ"), ("藤田", "フジタ"),
            ("江口", "エグチ"), ("吉田", "ヨシダ"), ("久保", "クボ"),
            ("中村", "ナカムラ"), ("柴田", "シバタ"), ("古川", "フルカワ"),
            ("戸田", "トダ"), ("千葉", "チバ"), ("森", "モリ"),
            ("橋本", "ハシモト"), ("上田", "ウエダ"), ("石井", "イシイ"),
            ("小林", "コバヤシ"), ("高橋", "タカハシ"), ("沼田", "ヌマタ"),
            ("寺田", "テラダ"), ("平野", "ヒラノ"), ("岡田", "オカダ"),
            ("松本", "マツモト"), ("村田", "ムラタ"), ("津田", "ツダ"),
            ("佐藤", "サトウ"), ("根本", "ネモト"), ("野口", "ノグチ"),
            ("本田", "ホンダ"), ("三浦", "ミウラ"),
        ]
        self.assertEqual(list(SYNTHETIC_RESIDENT_SURNAMES), expected_surnames)
        identities = []
        for index in range(1, 36):
            gender = "女性" if index % 2 else "男性"
            identity = synthetic_facility_user_identity(index, gender)
            self.assertEqual(identity, synthetic_facility_user_identity(index, gender))
            surname, surname_kana = expected_surnames[index - 1]
            given, given_kana = ("デモ子", "デモコ") if gender == "女性" else ("デモ男", "デモオ")
            self.assertEqual(identity, (f"{surname}　{given}", f"{surname_kana}　{given_kana}"))
            identities.append(identity)

        kana_in_number_order = [name_kana for _name, name_kana in identities]
        self.assertNotEqual(kana_in_number_order, sorted(kana_in_number_order))

    def test_unknown_gender_or_out_of_range_number_is_rejected(self):
        with self.assertRaises(CommandError):
            synthetic_facility_user_identity(1, "")
        with self.assertRaises(CommandError):
            synthetic_facility_user_identity(36, "女性")


class SyntheticWeeklyAssignmentTests(SimpleTestCase):
    def test_approved_weekly_assignments_have_expected_daily_counts(self):
        assignments = {
            1: ({"wed", "sat"}, {"sat"}), 9: ({"wed", "sat"}, {"sat"}),
            15: ({"wed", "sat"}, {"sat"}), 21: ({"wed", "sat"}, {"sat"}),
            27: ({"wed", "sat"}, {"sat"}), 33: ({"wed", "sat"}, {"sat"}),
            2: ({"tue", "fri"}, {"fri"}), 8: ({"tue", "fri"}, {"fri"}),
            14: ({"tue", "fri"}, {"fri"}), 20: ({"tue", "fri"}, {"fri"}),
            26: ({"tue", "fri"}, {"fri"}), 32: ({"tue", "fri"}, {"fri"}),
            3: ({"mon", "thu"}, {"thu"}), 7: ({"mon", "thu"}, {"thu"}),
            13: ({"mon", "thu"}, {"thu"}), 19: ({"mon", "thu"}, {"thu"}),
            25: ({"mon", "thu"}, {"thu"}), 31: ({"mon", "thu"}, {"thu"}),
            4: ({"mon", "thu"}, {"mon"}), 10: ({"mon", "thu"}, {"mon"}),
            16: ({"mon", "thu"}, {"mon"}), 22: ({"mon", "thu"}, {"mon"}),
            28: ({"mon", "thu"}, {"mon"}), 34: ({"mon", "thu"}, {"mon"}),
            5: ({"tue", "fri"}, {"tue"}), 11: ({"tue", "fri"}, {"tue"}),
            17: ({"tue", "fri"}, {"tue"}), 23: ({"tue", "fri"}, {"tue"}),
            29: ({"tue", "fri"}, {"tue"}), 35: ({"tue", "fri"}, {"tue"}),
            6: ({"wed", "sat"}, {"wed"}), 12: ({"wed", "sat"}, {"wed"}),
            18: ({"wed", "sat"}, {"wed"}), 24: ({"wed", "sat"}, {"wed"}),
            30: ({"wed", "sat"}, {"wed"}),
        }
        self.assertEqual(set(assignments), set(range(1, 36)))
        daily_visits = {day: 0 for day in WEEKDAY_FIELDS}
        daily_baths = {day: 0 for day in WEEKDAY_FIELDS}
        for index, (expected_attendance, expected_bathing) in assignments.items():
            first = _weekly_values(index, 20261120, date(2026, 11, 8))
            second = _weekly_values(index, 17, date(2026, 11, 8))
            self.assertEqual(first, second)
            attendance = {
                day for day in WEEKDAY_FIELDS
                if first[f"attendance_{day}"] == WeeklyPlanVersion.DayValue.YES
            }
            bathing = {
                day for day in WEEKDAY_FIELDS
                if first[f"bathing_{day}"] == WeeklyPlanVersion.DayValue.YES
            }
            self.assertEqual(attendance, expected_attendance)
            self.assertEqual(bathing, expected_bathing)
            self.assertEqual(len(first), 15)
            for day in attendance:
                daily_visits[day] += 1
            for day in bathing:
                daily_baths[day] += 1
        self.assertEqual(daily_visits, {"sun": 0, "mon": 12, "tue": 12, "wed": 11, "thu": 12, "fri": 12, "sat": 11})
        self.assertEqual(daily_baths, {"sun": 0, "mon": 6, "tue": 6, "wed": 5, "thu": 6, "fri": 6, "sat": 6})


class SyntheticCommandHolidayIntegrationTests(SimpleTestCase):
    def test_foundation_command_runs_existing_initial_holiday_import_after_commit(self):
        order = []
        output = StringIO()
        command = GenerateSyntheticFacilityCommand(stdout=output)
        fake_admin = SimpleNamespace(pk=1)
        fake_request = SimpleNamespace(user=fake_admin)
        fake_result = SimpleNamespace(
            facility_users=35, family_accounts=30, staff_accounts=9,
            weekly_plan_versions=35, generated_date="2026-11-21",
            historical_start_date="2026-11-08", seed=20261120,
        )
        with (
            patch("core.management.commands.generate_synthetic_facility.getpass.getpass",
                  side_effect=("operator-password", "demo-password", "demo-password")),
            patch("core.management.commands.generate_synthetic_facility._authenticated_operator",
                  return_value=(fake_admin, fake_request)),
            patch("core.management.commands.generate_synthetic_facility.generate_synthetic_foundation",
                  side_effect=lambda **_kwargs: (order.append("foundation"), fake_result)[1]),
            patch("core.management.commands.generate_synthetic_facility.import_initial_holidays_after_operation_registration",
                  side_effect=lambda _request: (order.append("holiday-import"),
                                                {"years": 1, "changes": {"追加": 1}})[1]),
        ):
            command._generate({
                "operator_login_id": "synthetic-admin",
                "seed": 20261120,
                "history_days": 14,
                "reference_date": date(2026, 11, 21),
            })
        self.assertEqual(order, ["foundation", "holiday-import"])
        self.assertIn("公式祝日CSV初回取得: 成功", output.getvalue())


class SyntheticAuditCredentialCheckTests(SimpleTestCase):
    def test_safe_structured_audit_values_pass(self):
        assert_audit_data_has_no_plaintext_credentials(
            ({"action": "temporary_password_changed", "after": {"credential_status": "通常"}},
             [("発行処理", {"operation": "password_change_status"})]),
            ("temporary-secret-123", "new-secret-456"),
        )

    def test_password_fragment_in_unrelated_audit_phrase_passes(self):
        assert_audit_data_has_no_plaintext_credentials(
            {"action": "initial_admin_issue_prepare", "note": "credential issuance prepared"},
            ("credential-phrase-123", "new-secret-456"),
        )

    def test_exact_plaintext_password_value_is_rejected_without_echo(self):
        secret = "new-secret-456"
        with self.assertRaises(CommandError) as raised:
            assert_audit_data_has_no_plaintext_credentials({"note": secret}, (secret,))
        self.assertNotIn(secret, str(raised.exception))

    def test_embedded_plaintext_password_in_audit_sentence_is_rejected(self):
        secret = "new-secret-456"
        with self.assertRaises(CommandError):
            assert_audit_data_has_no_plaintext_credentials(
                {"note": f"unexpected value: {secret}"}, (secret,),
            )

    def test_nested_dictionary_and_array_plaintext_is_rejected(self):
        secret = "temporary-secret-123"
        with self.assertRaises(CommandError):
            assert_audit_data_has_no_plaintext_credentials(
                [{"metadata": [{"description": f"leaked {secret}"}]}], (secret,),
            )

    def test_secret_bearing_audit_keys_are_rejected(self):
        for key in ("password", "temporary_password", "new_password", "raw_password",
                    "secret", "token", "api_key", "private_key", "smtpPassword"):
            with self.subTest(key=key), self.assertRaises(CommandError):
                assert_audit_data_has_no_plaintext_credentials({key: "redacted"}, ())

    def test_status_and_operation_keys_are_not_rejected_by_name(self):
        assert_audit_data_has_no_plaintext_credentials(
            {"credential_status": "通常", "password_changed": True,
             "password_change_status": "完了"}, (),
        )

    def test_temporary_password_is_checked(self):
        secret = "temporary-secret-123"
        with self.assertRaises(CommandError):
            assert_audit_data_has_no_plaintext_credentials(
                {"event": f"temporary credential {secret}"}, (secret, "new-secret-456"),
            )

    def test_errors_and_unsupported_shapes_never_echo_audit_or_secret(self):
        secret = "temporary-secret-123"
        with self.assertRaises(CommandError) as raised:
            assert_audit_data_has_no_plaintext_credentials(
                {"password": secret}, (secret,),
            )
        self.assertNotIn(secret, str(raised.exception))
        with self.assertRaises(CommandError) as raised_shape:
            assert_audit_data_has_no_plaintext_credentials({"value": object()}, (secret,))
        self.assertNotIn(secret, str(raised_shape.exception))


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    AUTHENTICATION_BACKENDS=["core.services.staff_authentication.StaffAuthenticationBackend"],
)
class SyntheticAdminCredentialPreparationTests(TestCase):
    def setUp(self):
        self.real_database_name = connection.settings_dict["NAME"]
        connection.settings_dict["NAME"] = "project_a_synthetic_test_fixture"

    def tearDown(self):
        connection.settings_dict["NAME"] = self.real_database_name

    def evidence(self):
        return VerificationEvidence(
            verification_method="隔離テスト内の本人確認",
            verification_result="一致",
            recipient_category="本人",
            recipient_authority_result="確認済み",
            identity_confirmation_reference="synthetic-test-identity-check",
            maintenance_record_reference="synthetic-test-maintenance",
            facility_approval_reference="synthetic-test-approval",
            operator_reference="synthetic-test-operator",
            reason="架空施設データの隔離テスト",
        )

    def test_only_explicit_synthetic_database_names_are_accepted(self):
        validate_synthetic_database_name("project_a_synthetic_uat_01")
        for value in (
            "project_a_dev",
            "project_a_uat_existing",
            "test_project_a_dev",
            "project_a_synthetic_../dev",
            "project_a_synthetic_",
        ):
            with self.subTest(value=value), self.assertRaises(CommandError):
                validate_synthetic_database_name(value)

    def test_historical_generation_classification_preserves_service_constraints(self):
        self.assertEqual(DATE_GENERATION_CLASSIFICATION["health_measurement"]["class"], "A")
        self.assertEqual(DATE_GENERATION_CLASSIFICATION["water_record"]["class"], "B")
        self.assertEqual(DATE_GENERATION_CLASSIFICATION["family_messages_and_replies"]["class"], "C")
        self.assertIn("No.38", DATE_GENERATION_CLASSIFICATION["meal_menu_and_meal_record"]["synthetic_history_limit"])

    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    def test_no38_historical_exception_is_limited_to_fourteen_days(self, _ssl, _smtp):
        password = secrets.token_urlsafe(24)
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            prepared = prepare_initial_admin_credentials(
                admin_name="架空テスト管理者",
                new_password=password,
                password_confirmation=password,
                evidence=self.evidence(),
            )
        manager, request = _authenticated_operator(prepared.login_identifier, password)
        from datetime import timedelta

        reference_date = date(2026, 11, 20)

        values = {
            "effective_date": reference_date - timedelta(days=14),
            "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
            "sunday": FacilityOperationVersion.DayValue.CLOSED,
            **{day: FacilityOperationVersion.DayValue.OPEN for day in
               ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
        }
        with self.assertRaisesRegex(CommandError, "指定基準日の対象期間"):
            _register_synthetic_initial_operation_version(
                manager=manager, request=request, values=values,
                reference_date=reference_date, history_days=14,
            )
        self.assertFalse(FacilityOperationVersion.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.38").exists())

    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    def test_fixed_reference_date_initial_setup_works_when_execution_is_later(self, _ssl, _smtp):
        manager_password = secrets.token_urlsafe(24)
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            prepared = prepare_initial_admin_credentials(
                admin_name="架空テスト管理者",
                new_password=manager_password,
                password_confirmation=manager_password,
                evidence=self.evidence(),
            )
        manager, request = _authenticated_operator(prepared.login_identifier, manager_password)
        demo_password = secrets.token_urlsafe(24)
        reference_date = date(2026, 11, 20)
        simulated_execution_date = date(2026, 12, 15)

        with patch(
            "core.management.commands.generate_synthetic_facility.timezone.localdate",
            return_value=simulated_execution_date,
        ):
            result = generate_synthetic_foundation(
                manager=manager,
                request=request,
                demo_password=demo_password,
                seed=20261120,
                history_days=14,
                reference_date=reference_date,
            )

        self.assertEqual(result.historical_start_date, "2026-11-07")
        self.assertEqual(result.generated_date, "2026-11-20")
        residents = list(FacilityUser.objects.order_by("pk"))
        self.assertEqual(len(residents), 35)
        self.assertTrue(all(resident.start_date == date(2026, 11, 7) for resident in residents))
        plans = list(WeeklyPlanVersion.objects.order_by("pk"))
        self.assertEqual(len(plans), 35)
        self.assertTrue(all(plan.effective_date == date(2026, 11, 7) for plan in plans))
        operation = FacilityOperationVersion.objects.get()
        self.assertEqual(operation.effective_date, date(2026, 11, 7))

        histories = list(OperationHistory.objects.filter(
            target_entity__in=("No.4", "No.37", "No.38"),
        ))
        self.assertTrue(histories)
        self.assertTrue(all(row.actor_id == manager.pk for row in histories))
        self.assertTrue(all(row.operated_at.date() == timezone.now().date() for row in histories))

        with patch(
            "core.management.commands.generate_synthetic_facility.timezone.localdate",
            return_value=simulated_execution_date,
        ):
            with self.assertRaisesRegex(FacilityOperationError, "本日以降"):
                register_initial_operation_version(request, {
                    "effective_date": date(2026, 11, 7),
                    "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
                    "sunday": FacilityOperationVersion.DayValue.CLOSED,
                    **{day: FacilityOperationVersion.DayValue.OPEN for day in
                       ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
                })
            with self.assertRaisesRegex(FacilityOperationError, "本日または将来"):
                register_weekly_plan(
                    request,
                    residents[0],
                    {
                        "effective_date": date(2026, 11, 7),
                        **{f"{kind}_{day}": WeeklyPlanVersion.DayValue.YES
                           for kind in ("attendance", "bathing") for day in WEEKDAY_FIELDS},
                    },
                    initial_only=True,
                )

    def test_new_password_mismatch_refuses_before_initialization(self):
        with self.assertRaises(CommandError):
            prepare_initial_admin_credentials(
                admin_name="架空テスト管理者",
                new_password=secrets.token_urlsafe(24),
                password_confirmation="different-value",
                evidence=self.evidence(),
            )
        self.assertEqual(SystemUser.objects.count(), 0)
        self.assertEqual(PermissionRole.objects.count(), 0)

    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    def test_memory_mail_issue_password_change_and_normal_auth_use_existing_services(self, _ssl, _smtp):
        new_password = secrets.token_urlsafe(24)
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            result = prepare_initial_admin_credentials(
                admin_name="架空テスト管理者",
                new_password=new_password,
                password_confirmation=new_password,
                evidence=self.evidence(),
            )

        admin = SystemUser.objects.get(pk=result.system_user_id)
        self.assertEqual(result.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertTrue(result.authenticated)
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertIsNone(admin.temporary_expires_at)
        self.assertTrue(admin.check_password(new_password))
        self.assertEqual(authenticate(login_identifier=admin.login_identifier, password=new_password).pk, admin.pk)
        request = SimpleNamespace(user=admin)
        self.assertTrue(has_staff_permission(request, "CLIENT_MANAGE", "manage"))
        self.assertTrue(has_staff_permission(request, "BASIC_WEEKLY_PLAN", "manage"))

        rows = list(OperationHistory.objects.filter(
            target_entity="No.1", target_record_id=str(admin.pk)
        ).values_list("change_details", flat=True))
        actions = [row.get("action") for row in rows if isinstance(row, dict)]
        self.assertIn("initial_admin_issue_prepare", actions)
        self.assertIn("initial_admin_issue_smtp_accepted", actions)
        self.assertIn("temporary_password_changed", actions)
        self.assertEqual(SystemLog.objects.filter(
            source="core.credential_issuance", related_info__action="initial_admin_issue"
        ).count(), 2)
        serialized = json.dumps(
            {
                "history": rows,
                "logs": list(SystemLog.objects.values_list("event_details", "related_info", "error_info")),
            },
            ensure_ascii=False,
        )
        self.assertNotIn(new_password, serialized)
        self.assertNotIn("一時パスワード:", serialized)

    @patch("core.management.commands.generate_synthetic_facility.getpass.getpass")
    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    def test_prepare_admin_cli_uses_hidden_input_and_keeps_credentials_out_of_output(
        self, _ssl, _smtp, getpass_mock,
    ):
        new_password = secrets.token_urlsafe(24)
        getpass_mock.side_effect = (new_password, new_password)
        command_path = "core.management.commands.generate_synthetic_facility.sys"
        output = StringIO()
        with patch(f"{command_path}.stdin") as stdin, patch(f"{command_path}.stderr") as stderr:
            stdin.isatty.return_value = True
            stderr.isatty.return_value = True
            with override_settings(**MEMORY_EMAIL_SETTINGS):
                call_command(
                    "generate_synthetic_facility", "--prepare-admin", "--confirm",
                    "--admin-name", "架空CLI管理者", stdout=output,
                )

        admin = SystemUser.objects.get()
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertTrue(admin.check_password(new_password))
        self.assertNotIn(new_password, output.getvalue())
        self.assertEqual(getpass_mock.call_count, 2)

    @patch(
        "core.management.commands.generate_synthetic_facility.assert_audit_data_has_no_plaintext_credentials",
        side_effect=CommandError("監査記録の安全性を確認できませんでした。"),
    )
    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    def test_audit_check_failure_preserves_existing_service_transaction_boundaries(
        self, _ssl, _smtp, _audit_check,
    ):
        new_password = secrets.token_urlsafe(24)
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            with self.assertRaisesRegex(CommandError, "監査記録の安全性"):
                prepare_initial_admin_credentials(
                    admin_name="架空テスト管理者",
                    new_password=new_password,
                    password_confirmation=new_password,
                    evidence=self.evidence(),
                )

        admin = SystemUser.objects.get()
        self.assertEqual(admin.credential_status, SystemUser.CredentialStatus.REGULAR)
        self.assertIsNone(admin.temporary_expires_at)
        self.assertTrue(admin.check_password(new_password))
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.1", target_record_id=str(admin.pk),
            change_details__action="temporary_password_changed",
        ).exists())
        self.assertTrue(SystemLog.objects.filter(source="core.credential_issuance").exists())

    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("django.utils.timezone.now", return_value=datetime(
        2026, 11, 21, 3, 0, tzinfo=datetime_timezone.utc,
    ))
    @patch.object(
        WaterRecord._meta.get_field("created_at"), "_get_default",
        return_value=datetime(2026, 11, 21, 3, 0, tzinfo=datetime_timezone.utc),
    )
    def test_service_based_foundation_generation_is_deterministic_and_replay_safe(
        self, _water_created_at, _now, _ssl, _smtp,
    ):
        self.assertEqual(date(2026, 11, 21), timezone.localdate())
        self.assertEqual(date(2026, 11, 21), timezone.localtime(timezone.now()).date())
        manager_password = secrets.token_urlsafe(24)
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            prepared = prepare_initial_admin_credentials(
                admin_name="架空テスト管理者",
                new_password=manager_password,
                password_confirmation=manager_password,
                evidence=self.evidence(),
            )
        manager, request = _authenticated_operator(prepared.login_identifier, manager_password)
        demo_password = secrets.token_urlsafe(24)
        reference_date = timezone.localdate()
        with patch(
            "core.services.credential_issuance.issue_staff_credentials",
            side_effect=AssertionError("synthetic generation must not issue or email credentials"),
        ):
            result = generate_synthetic_foundation(
                manager=manager, request=request, demo_password=demo_password,
                seed=7152026, reference_date=reference_date,
            )

        self.assertEqual(result.facility_users, 35)
        self.assertEqual(result.family_accounts, 30)
        self.assertEqual(result.staff_accounts, 9)
        self.assertEqual(result.weekly_plan_versions, 35)
        self.assertEqual(result.generated_date, reference_date.isoformat())
        validation = validate_foundation(demo_credentials=True)
        self.assertEqual(validation["status"], "valid", validation["errors"])
        self.assertEqual(validation["authentication_mode"], "demo_shared_password")
        self.assertEqual(
            validate_foundation(demo_credentials=True, expected_family_accounts=29)["status"],
            "invalid",
        )
        self.assertTrue(validation["read_only"])
        self.assertTrue(validation["baseline_ready"])
        self.assertEqual(validation["missing_or_invalid_publication_defaults"], [])
        self.assertEqual(validation["non_private_publication_defaults"], [])
        self.assertIn("past_daily_records_outside_eligible_facility_days", validation["not_generated"])
        self.assertEqual(len(validation["historical_window"]), 14)
        self.assertTrue(all(row["active_residents"] == 35 for row in validation["historical_window"]))
        self.assertTrue(all(row["residents_with_applicable_no37"] == 35 for row in validation["historical_window"]))
        self.assertEqual(validation["past_dates_without_applicable_no38"], [])
        self.assertTrue(all(row["facility_opening_known"] for row in validation["historical_window"]))
        self.assertEqual(
            validation["counts"]["no38_initial_setup_histories"], 1,
        )
        self.assertEqual(
            WeeklyPlanVersion.objects.filter(
                version_status=WeeklyPlanVersion.VersionStatus.REGISTERED
            ).count(),
            35,
        )
        generated_users = list(SystemUser.objects.exclude(pk=manager.pk).select_related("permission_role"))
        self.assertEqual(len(generated_users), 38)
        self.assertEqual(sum(user.account_type == SystemUser.AccountType.STAFF for user in generated_users), 8)
        self.assertEqual(sum(user.account_type == SystemUser.AccountType.FAMILY for user in generated_users), 27)
        self.assertEqual(sum(user.account_type == SystemUser.AccountType.PERSON for user in generated_users), 3)
        self.assertTrue(all(user.account_status == SystemUser.AccountStatus.ENABLED for user in generated_users))
        self.assertTrue(all(user.credential_status == SystemUser.CredentialStatus.REGULAR for user in generated_users))
        manager.refresh_from_db()
        all_demo_users = [manager, *generated_users]
        self.assertTrue(all(user.has_usable_password() and user.check_password(demo_password) for user in all_demo_users))
        self.assertTrue(all(user.password != demo_password for user in all_demo_users))
        for account_type in (SystemUser.AccountType.STAFF, SystemUser.AccountType.FAMILY,
                             SystemUser.AccountType.PERSON):
            account = next(user for user in all_demo_users if user.account_type == account_type)
            if account_type == SystemUser.AccountType.STAFF:
                authenticated = authenticate(login_identifier=account.login_identifier, password=demo_password)
                self.assertIsNotNone(authenticated)
                self.assertEqual(authenticated.pk, account.pk)
                self.assertIsNone(authenticate(
                    login_identifier=account.login_identifier, password="incorrect-test-password",
                ))
            else:
                family_client = Client()
                response = family_client.post("/family/login/", {
                    "login_identifier": account.login_identifier,
                    "password": demo_password,
                })
                self.assertRedirects(response, "/family/")
                self.assertEqual(family_client.session.get("_auth_user_id"), str(account.pk))
                self.assertContains(Client().post("/family/login/", {
                    "login_identifier": account.login_identifier,
                    "password": "incorrect-test-password",
                }), "ログインIDまたはパスワードを確認")
        self.assertEqual(
            authenticate(login_identifier=manager.login_identifier, password=demo_password).pk,
            manager.pk,
        )
        self.assertIsNone(authenticate(login_identifier=manager.login_identifier, password=manager_password))
        self.assertFalse(has_staff_permission(SimpleNamespace(user=generated_users[0]), "STAFF_ACCOUNT", "manage"))
        family_account = next(user for user in generated_users if user.account_type == SystemUser.AccountType.FAMILY)
        self.assertFalse(has_staff_permission(SimpleNamespace(user=family_account), "STAFF_ACCOUNT", "manage"))
        demo_credential_histories = list(OperationHistory.objects.filter(
            target_entity="No.1", target_record_id__in=[str(user.pk) for user in all_demo_users],
            change_details__after__source="synthetic_demo_initial_setup",
        ))
        self.assertEqual(len(demo_credential_histories), 39)
        self.assertTrue(all(row.actor_id == manager.pk for row in demo_credential_histories))
        self.assertTrue(all(row.operated_at.date() == timezone.now().date() for row in demo_credential_histories))
        audit_json = json.dumps(
            list(OperationHistory.objects.values_list("change_details", flat=True))
            + list(SystemLog.objects.values_list("event_details", "related_info", "error_info")),
            ensure_ascii=False,
        )
        self.assertNotIn(demo_password, audit_json)
        self.assertNotEqual(validate_foundation()["status"], "valid")
        self.assertEqual(
            FacilityUser.objects.filter(start_date=date.fromisoformat(result.historical_start_date)).count(),
            35,
        )
        first_user = FacilityUser.objects.order_by("pk").first()
        operation = FacilityOperationVersion.objects.get()
        self.assertEqual(operation.effective_date, date.fromisoformat(result.historical_start_date))
        self.assertEqual(
            [getattr(operation, field) for field in ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")],
            ["休業", "営業", "営業", "営業", "営業", "営業", "営業"],
        )
        no38_history = OperationHistory.objects.get(target_entity="No.38", target_record_id=str(operation.pk))
        self.assertEqual(no38_history.actor_type, OperationHistory.ActorType.SYSTEM_USER)
        self.assertEqual(no38_history.actor_id, prepared.system_user_id)
        self.assertEqual(no38_history.change_details["after"]["source"], "synthetic_facility_initial_setup")
        with self.assertRaisesRegex(FacilityOperationError, "本日以降"):
            register_initial_operation_version(request, {
                "effective_date": date.fromisoformat(result.historical_start_date),
                "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
                "sunday": FacilityOperationVersion.DayValue.CLOSED,
                **{day: FacilityOperationVersion.DayValue.OPEN for day in
                   ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
            })
        with self.assertRaisesRegex(CommandError, "未登録DB"):
            _register_synthetic_initial_operation_version(
                manager=manager, request=request,
                values={
                    "effective_date": date.fromisoformat(result.historical_start_date),
                    "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
                    "sunday": FacilityOperationVersion.DayValue.CLOSED,
                    **{day: FacilityOperationVersion.DayValue.OPEN for day in
                       ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
                },
                reference_date=date.fromisoformat(result.generated_date),
                history_days=14,
            )
        required_no32 = set(PUBLICATION_DEFAULTS_FORM_FIELDS.values())
        settings_by_code = {
            row.setting_code: row
            for row in SystemSetting.objects.filter(setting_code__in=required_no32)
        }
        self.assertEqual(set(settings_by_code), required_no32)
        self.assertTrue(all(row.setting_value == "非公開" and row.is_active for row in settings_by_code.values()))
        self.assertEqual(settings_by_code["BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"].value_type, "選択")
        self.assertEqual(
            settings_by_code["BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS"].setting_name,
            "入浴特記事項公開初期値",
        )
        self.assertEqual(validation["missing_or_invalid_publication_defaults"], [])
        self.assertEqual(validation["non_private_publication_defaults"], [])
        self.assertEqual(len(validation["publication_defaults"]), 8)
        fixed_bath_comment = next(
            row for row in validation["publication_defaults"]
            if row["record"] == "No.18 入浴記録" and row["item"] == "確認コメント"
        )
        self.assertFalse(fixed_bath_comment["configurable"])
        self.assertTrue(fixed_bath_comment["fixed_by_existing_contract"])
        self.assertEqual(fixed_bath_comment["value"], "非公開")
        self.assertFalse(SystemSetting.objects.filter(setting_code="BATH_RECORD_CONFIRMATION_COMMENT_PUBLISH_STATUS").exists())
        synthetic_no32_histories = OperationHistory.objects.filter(
            target_entity="No.32",
            change_details__source="synthetic_facility_initial_setup",
        )
        self.assertEqual(synthetic_no32_histories.count(), 5)
        self.assertEqual(set(synthetic_no32_histories.values_list("actor_id", flat=True)), {manager.pk})
        self.assertTrue(all(
            history.operation_type == OperationHistory.OperationType.CREATE
            and history.actor_type == OperationHistory.ActorType.SYSTEM_USER
            and history.operated_at <= timezone.now()
            for history in synthetic_no32_histories
        ))
        self.assertEqual(
            WeeklyPlanVersion.objects.filter(facility_user=first_user).get().effective_date,
            first_user.start_date,
        )
        initial_history = OperationHistory.objects.filter(
            target_entity="No.37", target_record_id=str(
                WeeklyPlanVersion.objects.filter(facility_user=first_user).get().pk
            ),
        ).get()
        self.assertEqual(initial_history.actor_type, OperationHistory.ActorType.SYSTEM_USER)
        self.assertEqual(initial_history.actor_id, manager.pk)
        self.assertTrue(initial_history.change_details["after"]["source"].startswith("synthetic_facility"))
        self.assertLessEqual(initial_history.operated_at.date(), date.today())
        with self.assertRaisesRegex(FacilityOperationError, "本日または将来"):
            register_weekly_plan(
                request,
                first_user,
                {
                    "effective_date": date.fromisoformat(result.historical_start_date),
                    **{f"{kind}_{day}": WeeklyPlanVersion.DayValue.YES
                       for kind in ("attendance", "bathing") for day in WEEKDAY_FIELDS},
                },
                initial_only=True,
            )

        photo_storage = Photo._meta.get_field("file_reference").storage
        original_location = photo_storage.location
        try:
            with tempfile.TemporaryDirectory(prefix="project-a-synthetic-media-") as media_dir:
                photo_storage.location = media_dir
                with override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=Path(media_dir)):
                    recorder = SystemUser.objects.filter(
                        account_type=SystemUser.AccountType.STAFF,
                        permission_role__role_name="一般職員",
                        credential_status=SystemUser.CredentialStatus.REGULAR,
                    ).order_by("pk").first()
                    recorder, recorder_request = _authenticated_synthetic_recorder(
                        recorder.login_identifier, demo_password,
                    )
                    reviewer = SystemUser.objects.filter(
                        account_type=SystemUser.AccountType.STAFF,
                        permission_role__role_name="記録確認担当",
                        credential_status=SystemUser.CredentialStatus.REGULAR,
                    ).order_by("pk").first()
                    reviewer, reviewer_request = _authenticated_synthetic_recorder(
                        reviewer.login_identifier, demo_password,
                    )
                    daily = generate_synthetic_daily_records(
                        manager=recorder, request=recorder_request, seed=7152026,
                        history_days=14, reference_date=reference_date,
                        confirmation_request=reviewer_request,
                    )
                    self.assertEqual(daily.eligible_dates[-1], reference_date.isoformat())
                    eligible_count = len(validation["eligible_open_dates"])
                    self.assertGreater(eligible_count, 1)
                    self.assertEqual(len(daily.eligible_dates), eligible_count)
                    self.assertEqual(len(daily.excluded_past_dates), 14 - eligible_count)
                    scheduled_record_count = 0
                    plans_by_user = {
                        plan.facility_user_id: plan
                        for plan in WeeklyPlanVersion.objects.filter(
                            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
                        )
                    }
                    for eligible_date in map(date.fromisoformat, daily.eligible_dates):
                        weekday_field = WEEKDAY_FIELDS[(eligible_date.weekday() + 1) % 7]
                        scheduled_record_count += sum(
                            getattr(plans_by_user[resident.pk], f"attendance_{weekday_field}")
                            == WeeklyPlanVersion.DayValue.YES
                            for resident in FacilityUser.objects.all()
                        )
                    self.assertEqual(daily.health_measurements, scheduled_record_count)
                    self.assertEqual(daily.meal_menus, eligible_count)
                    self.assertEqual(daily.meal_records, scheduled_record_count)
                    self.assertEqual(daily.activity_plans, eligible_count)
                    self.assertEqual(daily.activity_records, scheduled_record_count)
                    self.assertLess(daily.activity_records, 35 * eligible_count)
                    self.assertEqual(daily.photos, sum(
                        any(getattr(plans_by_user[resident.pk], f"attendance_{WEEKDAY_FIELDS[(date.fromisoformat(day).weekday() + 1) % 7]}")
                            == WeeklyPlanVersion.DayValue.YES for resident in FacilityUser.objects.all())
                        for day in daily.eligible_dates
                    ))
                    self.assertEqual(daily.notebooks, daily.photos)
                    self.assertEqual(daily.water_records, 1)
                    self.assertEqual(daily.confirmed_insights, 1)
                    self.assertFalse(daily.not_generated)
                    generated_photo = Photo.objects.first()
                    self.assertTrue(Path(generated_photo.file_reference.path).is_file())
                    notebook = Notebook.objects.first()
                    self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
                    relation = NotebookPhotoRelation.objects.get(notebook=notebook, photo=generated_photo)
                    self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
                    self.assertEqual(HealthMeasurementRecord.objects.count(), scheduled_record_count)
                    self.assertEqual(MealMenu.objects.count(), eligible_count)
                    self.assertEqual(MealRecord.objects.count(), scheduled_record_count)
                    self.assertEqual(ActivityPlan.objects.count(), eligible_count)
                    self.assertEqual(ActivityRecord.objects.count(), scheduled_record_count)
                    water = WaterRecord.objects.get(created_at__date=reference_date)
                    user_one = FacilityUser.objects.order_by("pk").first()
                    self.assertEqual(
                        (water.facility_user_id, water.cup_count, water.cup_ml),
                        (user_one.pk, 1, 200),
                    )
                    self.assertEqual(water.special_note, "")
                    self.assertIsNone(water.note_confirmation_status)
                    self.assertIsNone(water.note_publish_status)
                    insight = OtherRecord.objects.get(created_at__date=reference_date)
                    self.assertEqual(insight.facility_user_id, user_one.pk)
                    self.assertEqual(insight.record_category, OtherRecord.RecordCategory.HEALTH)
                    self.assertEqual(
                        insight.content,
                        "午後の休憩時、職員の声かけに笑顔で応じ、落ち着いて過ごされた。",
                    )
                    self.assertEqual(insight.confirmation_status, OtherRecord.ConfirmationStatus.CONFIRMED)
                    self.assertEqual(insight.publish_status, OtherRecord.PublishStatus.PRIVATE)
                    self.assertEqual(insight.confirmer_id, reviewer.pk)
                    self.assertTrue(all(
                        row.health_record.special_note_publish_status == "非公開"
                        and row.health_record.confirmation_comment_publish_status == "非公開"
                        for row in HealthMeasurementRecord.objects.select_related("health_record")
                    ))
                    self.assertTrue(all(row.note_publish_status == "非公開" for row in MealRecord.objects.all()))
                    generated_validation = validate_foundation(demo_credentials=True)
                    self.assertEqual(generated_validation["status"], "valid", generated_validation["errors"])
                    self.assertTrue(generated_validation["baseline_ready"])
                    self.assertEqual(generated_validation["missing_or_invalid_publication_defaults"], [])
                    self.assertEqual(generated_validation["non_private_publication_defaults"], [])
                    self.assertEqual(generated_validation["activity_schedule_violations"], [])
                    with tempfile.TemporaryDirectory(prefix="project-a-synthetic-package-") as package_dir:
                        package_path = Path(package_dir) / "no32-baseline-package"

                        def mock_dump_runner(command, **kwargs):
                            if command[0] == "pg_dump":
                                Path(command[command.index("--file") + 1]).write_bytes(b"isolated-no32-dump-fixture")
                            return SimpleNamespace(returncode=0, stdout="", stderr="")

                        manifest = create_baseline_package(
                            destination=package_path,
                            media_root=Path(media_dir),
                            seed=7152026,
                            demo_credentials=True,
                            runner=mock_dump_runner,
                        )
                        package_validation = json.loads(
                            (package_path / "validation-result.json").read_text(encoding="utf-8")
                        )
                        self.assertEqual(verify_baseline_package(package_path), manifest)
                        self.assertEqual(manifest["authentication_mode"], "demo_shared_password")
                        self.assertEqual(len(package_validation["publication_defaults"]), 8)
                        self.assertTrue(all(
                            row["value"] == "非公開" for row in package_validation["publication_defaults"]
                        ))
                        self.assertEqual(package_validation["data_counts"]["health_measurements"], scheduled_record_count)
                        self.assertEqual(package_validation["data_counts"]["meal_records"], scheduled_record_count)
                    self.assertEqual(
                        SystemUser.objects.filter(account_type=SystemUser.AccountType.STAFF,
                                                   credential_status=SystemUser.CredentialStatus.REGULAR).count(),
                        9,
                    )

                    family_for_negative_check = next(
                        user for user in generated_users if user.account_type == SystemUser.AccountType.FAMILY
                    )
                    family_for_negative_check.credential_status = SystemUser.CredentialStatus.NOT_ISSUED
                    family_for_negative_check.save(update_fields=("credential_status", "updated_at"))
                    self.assertEqual(validate_foundation(demo_credentials=True)["status"], "invalid")
                    family_for_negative_check.credential_status = SystemUser.CredentialStatus.REGULAR
                    family_for_negative_check.save(update_fields=("credential_status", "updated_at"))
                    family_for_negative_check.account_type = SystemUser.AccountType.PERSON
                    family_for_negative_check.save(update_fields=("account_type", "updated_at"))
                    self.assertEqual(validate_foundation(demo_credentials=True)["status"], "invalid")
                    family_for_negative_check.account_type = SystemUser.AccountType.FAMILY
                    family_for_negative_check.save(update_fields=("account_type", "updated_at"))

                    # Recreate the legacy credential state in this rollback-isolated
                    # test and verify the default validator remains intact.
                    for user in generated_users:
                        user.set_unusable_password()
                        user.credential_status = SystemUser.CredentialStatus.NOT_ISSUED
                        user.save(update_fields=("password", "credential_status", "updated_at"))
                    one_general = SystemUser.objects.filter(
                        account_type=SystemUser.AccountType.STAFF,
                        permission_role__role_name="一般職員",
                    ).order_by("pk").first()
                    one_general.set_password(secrets.token_urlsafe(24))
                    one_general.credential_status = SystemUser.CredentialStatus.REGULAR
                    one_general.save(update_fields=("password", "credential_status", "updated_at"))
                    standard_validation = validate_foundation()
                    self.assertEqual(standard_validation["status"], "valid", standard_validation["errors"])
                    self.assertEqual(standard_validation["authentication_mode"], "standard")
                    self.assertEqual(validate_foundation(demo_credentials=True)["status"], "invalid")
        finally:
            photo_storage.location = original_location

        first_user = FacilityUser.objects.order_by("pk").first()
        before = {
            "users": list(FacilityUser.objects.order_by("pk").values()),
            "weekly": list(WeeklyPlanVersion.objects.order_by("pk").values()),
            "operations": list(FacilityOperationVersion.objects.order_by("pk").values()),
            "history": list(OperationHistory.objects.filter(
                target_entity__in=("No.4", "No.37", "No.38"),
            ).order_by("pk").values()),
        }
        initial_date = date.fromisoformat(result.historical_start_date)
        weekly_values = {
            "effective_date": initial_date,
            **{f"{kind}_{day}": WeeklyPlanVersion.DayValue.YES
               for kind in ("attendance", "bathing") for day in WEEKDAY_FIELDS},
        }
        operation_values = {
            "effective_date": initial_date,
            "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
            "sunday": FacilityOperationVersion.DayValue.CLOSED,
            **{day: FacilityOperationVersion.DayValue.OPEN for day in
               ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
        }

        with self.assertRaisesRegex(FacilityUserOperationError, "すでに登録"):
            register_facility_user_start_date(request, first_user.pk, initial_date)
        with self.assertRaisesRegex(CommandError, "利用開始日前"):
            _register_synthetic_initial_weekly_plan(
                manager=manager, request=request, resident=first_user,
                values=weekly_values, reference_date=reference_date, history_days=14,
            )
        with self.assertRaisesRegex(CommandError, "未登録DB"):
            _register_synthetic_initial_operation_version(
                manager=manager, request=request, values=operation_values,
                reference_date=reference_date, history_days=14,
            )
        with self.assertRaises(CommandError):
            generate_synthetic_foundation(
                manager=manager, request=request, demo_password=demo_password, seed=7152026,
            )

        after = {
            "users": list(FacilityUser.objects.order_by("pk").values()),
            "weekly": list(WeeklyPlanVersion.objects.order_by("pk").values()),
            "operations": list(FacilityOperationVersion.objects.order_by("pk").values()),
            "history": list(OperationHistory.objects.filter(
                target_entity__in=("No.4", "No.37", "No.38"),
            ).order_by("pk").values()),
        }
        self.assertEqual(after, before)


class SyntheticBaselinePackageTests(TestCase):
    def setUp(self):
        self.real_database_name = connection.settings_dict["NAME"]
        connection.settings_dict["NAME"] = "project_a_synthetic_baseline_test"

    def tearDown(self):
        connection.settings_dict["NAME"] = self.real_database_name

    def _create_package(self, root: Path, media_root: Path, reference_date: date | None = None,
                        demo_credentials: bool = False):
        media_root.mkdir(parents=True, exist_ok=True)
        (media_root / "synthetic.txt").write_bytes(b"synthetic-media")
        package = root / f"baseline-{media_root.name}"
        fake_validation = {
            "status": "valid",
            "baseline_ready": True,
            "authentication_mode": "demo_shared_password" if demo_credentials else "standard",
            "counts": {"facility_users": 35, "family_person_accounts": 30, "staff_accounts": 9},
            "date_generation_classification": {"health_measurement": {"class": "A"}},
        }
        def fake_runner(command, **kwargs):
            if command[0] == "pg_dump":
                Path(command[command.index("--file") + 1]).write_bytes(b"mock-pg-dump")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch(
            "core.management.commands.validate_synthetic_facility.validate_foundation",
            return_value=fake_validation,
        ), override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=media_root):
            manifest = create_baseline_package(
                destination=package, media_root=media_root, seed=7152026,
                reference_date=reference_date, demo_credentials=demo_credentials, runner=fake_runner,
            )
        return package, manifest

    def test_baseline_package_has_required_payloads_and_verified_checksums(self):
        with tempfile.TemporaryDirectory(prefix="project-a-synthetic-package-") as temp:
            root = Path(temp)
            package, manifest = self._create_package(root, root / "media-source")
            self.assertEqual(manifest["source_database"], "project_a_synthetic_baseline_test")
            self.assertTrue((package / "database" / "baseline.dump").is_file())
            self.assertTrue((package / "media" / "private_photos.tar").is_file())
            self.assertTrue((package / "validation-result.json").is_file())
            self.assertEqual(verify_baseline_package(package), manifest)
            expected = hashlib.sha256(b"synthetic-media").hexdigest()
            self.assertEqual(manifest["media_files"]["synthetic.txt"], expected)

    def test_manifest_records_explicit_reference_date(self):
        with tempfile.TemporaryDirectory(prefix="project-a-synthetic-package-") as temp:
            root = Path(temp)
            reference_date = date(2026, 11, 20)
            package, manifest = self._create_package(
                root, root / "media-source", reference_date=reference_date,
            )
            self.assertEqual(manifest["baseline_date"], "2026-11-20")
            self.assertEqual(verify_baseline_package(package)["baseline_date"], "2026-11-20")

    def test_demo_authentication_mode_is_recorded_without_credentials(self):
        with tempfile.TemporaryDirectory(prefix="project-a-synthetic-package-") as temp:
            root = Path(temp)
            package, manifest = self._create_package(
                root, root / "demo-media-source", demo_credentials=True,
            )
            self.assertEqual(manifest["authentication_mode"], "demo_shared_password")
            self.assertEqual(verify_baseline_package(package)["authentication_mode"], "demo_shared_password")
            self.assertNotIn("demo-password-secret-sentinel", json.dumps(manifest))

    def test_package_tampering_and_same_database_restore_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix="project-a-synthetic-package-") as temp:
            root = Path(temp)
            package, _manifest = self._create_package(root, root / "media-source")
            dump_file = package / "database" / "baseline.dump"
            dump_file.write_bytes(b"tampered")
            with self.assertRaisesRegex(CommandError, "マニフェスト・ハッシュ"):
                verify_baseline_package(package)

            # Rebuild a valid package, then prove the source DB cannot be its own target.
            package, _manifest = self._create_package(root, root / "media-source-2")
            media_destination = root / "restore-media"
            with override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=root / "different-media"):
                with self.assertRaisesRegex(CommandError, "同一"):
                    restore_baseline_package(package_path=package, media_destination=media_destination)
            self.assertFalse(media_destination.exists())

    def test_baseline_save_refuses_incomplete_operational_defaults(self):
        with tempfile.TemporaryDirectory(prefix="project-a-synthetic-package-") as temp:
            root = Path(temp)
            media_root = root / "media-source"
            media_root.mkdir()
            destination = root / "not-ready-baseline"
            with patch(
                "core.management.commands.validate_synthetic_facility.validate_foundation",
                return_value={"status": "valid", "baseline_ready": False},
            ), override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=media_root):
                with self.assertRaisesRegex(CommandError, "未準備"):
                    create_baseline_package(
                        destination=destination, media_root=media_root, seed=7152026,
                    )
            self.assertFalse(destination.exists())
