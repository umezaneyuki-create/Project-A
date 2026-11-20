from __future__ import annotations

import argparse
import json
import hashlib
import secrets
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import authenticate
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.management.commands.generate_synthetic_facility import (
    MEMORY_EMAIL_SETTINGS,
    _authenticated_operator,
    _register_synthetic_initial_operation_version,
    create_baseline_package,
    generate_synthetic_daily_records,
    generate_synthetic_foundation,
    prepare_initial_admin_credentials,
    prepare_synthetic_recorder_credentials,
    _authenticated_synthetic_recorder,
    restore_baseline_package,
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
    OperationHistory,
    Photo,
    PermissionRole,
    SystemLog,
    SystemSetting,
    SystemUser,
    WeeklyPlanVersion,
)
from core.services.credential_issuance import VerificationEvidence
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


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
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
        from django.utils import timezone

        values = {
            "effective_date": timezone.localdate() - timedelta(days=14),
            "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
            "sunday": FacilityOperationVersion.DayValue.CLOSED,
            **{day: FacilityOperationVersion.DayValue.OPEN for day in
               ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
        }
        with self.assertRaisesRegex(CommandError, "過去14日間"):
            _register_synthetic_initial_operation_version(
                manager=manager, request=request, values=values,
            )
        self.assertFalse(FacilityOperationVersion.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.38").exists())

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

    @patch("smtplib.SMTP", side_effect=AssertionError("external SMTP must never be opened"))
    @patch("smtplib.SMTP_SSL", side_effect=AssertionError("external SMTP must never be opened"))
    def test_service_based_foundation_generation_is_deterministic_and_replay_safe(self, _ssl, _smtp):
        manager_password = secrets.token_urlsafe(24)
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            prepared = prepare_initial_admin_credentials(
                admin_name="架空テスト管理者",
                new_password=manager_password,
                password_confirmation=manager_password,
                evidence=self.evidence(),
            )
        manager, request = _authenticated_operator(prepared.login_identifier, manager_password)
        reference_date = timezone.localdate()
        result = generate_synthetic_foundation(
            manager=manager, request=request, seed=7152026, reference_date=reference_date,
        )

        self.assertEqual(result.facility_users, 35)
        self.assertEqual(result.family_accounts, 30)
        self.assertEqual(result.staff_accounts, 9)
        self.assertEqual(result.weekly_plan_versions, 35)
        self.assertEqual(result.generated_date, reference_date.isoformat())
        validation = validate_foundation()
        self.assertEqual(validation["status"], "valid", validation["errors"])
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
        self.assertEqual(
            SystemUser.objects.filter(
                account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
                credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
            ).count(),
            30,
        )
        self.assertEqual(
            SystemUser.objects.filter(
                account_type=SystemUser.AccountType.STAFF,
                credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
            ).count(),
            8,
        )
        from datetime import date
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
                        credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
                    ).order_by("pk").first()
                    recorder_password = secrets.token_urlsafe(24)
                    recorder_setup = prepare_synthetic_recorder_credentials(
                        manager=manager, manager_request=request, target_user=recorder,
                        new_password=recorder_password, password_confirmation=recorder_password,
                    )
                    self.assertTrue(recorder_setup.authenticated)
                    recorder, recorder_request = _authenticated_synthetic_recorder(
                        recorder.login_identifier, recorder_password,
                    )
                    daily = generate_synthetic_daily_records(
                        manager=recorder, request=recorder_request, seed=7152026,
                        history_days=14, reference_date=reference_date,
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
                    self.assertTrue(all(
                        row.health_record.special_note_publish_status == "非公開"
                        and row.health_record.confirmation_comment_publish_status == "非公開"
                        for row in HealthMeasurementRecord.objects.select_related("health_record")
                    ))
                    self.assertTrue(all(row.note_publish_status == "非公開" for row in MealRecord.objects.all()))
                    generated_validation = validate_foundation()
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
                            runner=mock_dump_runner,
                        )
                        package_validation = json.loads(
                            (package_path / "validation-result.json").read_text(encoding="utf-8")
                        )
                        self.assertEqual(verify_baseline_package(package_path), manifest)
                        self.assertEqual(len(package_validation["publication_defaults"]), 8)
                        self.assertTrue(all(
                            row["value"] == "非公開" for row in package_validation["publication_defaults"]
                        ))
                        self.assertEqual(package_validation["data_counts"]["health_measurements"], scheduled_record_count)
                        self.assertEqual(package_validation["data_counts"]["meal_records"], scheduled_record_count)
                    self.assertEqual(
                        SystemUser.objects.filter(
                            account_type=SystemUser.AccountType.STAFF,
                            credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
                        ).count(),
                        7,
                    )
        finally:
            photo_storage.location = original_location
        with self.assertRaises(CommandError):
            generate_synthetic_foundation(manager=manager, request=request, seed=7152026)


class SyntheticBaselinePackageTests(TestCase):
    def setUp(self):
        self.real_database_name = connection.settings_dict["NAME"]
        connection.settings_dict["NAME"] = "project_a_synthetic_baseline_test"

    def tearDown(self):
        connection.settings_dict["NAME"] = self.real_database_name

    def _create_package(self, root: Path, media_root: Path, reference_date: date | None = None):
        media_root.mkdir(parents=True, exist_ok=True)
        (media_root / "synthetic.txt").write_bytes(b"synthetic-media")
        package = root / f"baseline-{media_root.name}"
        fake_validation = {
            "status": "valid",
            "baseline_ready": True,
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
                reference_date=reference_date, runner=fake_runner,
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
