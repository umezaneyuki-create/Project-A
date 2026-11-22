from contextlib import contextmanager
from unittest.mock import patch

from django.core.management import CommandError
from django.test import SimpleTestCase
from django.test.runner import DiscoverRunner

from core.safe_test_runner import (
    SafeDiscoverRunner,
    ensure_database_names_absent,
    validate_test_database_names,
)


class SafeTestDatabaseConfigurationTests(SimpleTestCase):
    def setUp(self):
        self.source_name = "project_a_verify_0123456789abcdef0123456789abcdef"
        self.test_name = f"test_{self.source_name}"

    def validate(self, **overrides):
        values = {
            "environment_name": self.source_name,
            "configured_name": self.source_name,
            "explicitly_set": True,
            "test_database_name": self.test_name,
            "keepdb": False,
            "parallel": 0,
        }
        values.update(overrides)
        return validate_test_database_names(**values)

    def test_unique_explicit_name_and_actual_django_test_name_are_accepted(self):
        self.assertEqual(self.validate(), (self.source_name, self.test_name))

    def test_missing_or_mismatched_environment_name_is_rejected(self):
        with self.assertRaises(CommandError):
            self.validate(environment_name=None, explicitly_set=False)
        with self.assertRaises(CommandError):
            self.validate(configured_name="project_a_dev")

    def test_protected_or_non_unique_name_is_rejected(self):
        with self.assertRaises(CommandError):
            self.validate(environment_name="project_a_dev", configured_name="project_a_dev")
        with self.assertRaises(CommandError):
            self.validate(environment_name="test_project_a_dev", configured_name="test_project_a_dev")
        with self.assertRaises(CommandError):
            self.validate(environment_name="project_a_verify_not-a-uuid", configured_name="project_a_verify_not-a-uuid")

    def test_unexpected_test_name_or_postgresql_name_length_is_rejected(self):
        with self.assertRaises(CommandError):
            self.validate(test_database_name="test_project_a_dev")
        too_long = "project_a_verify_" + ("a" * 47)
        with self.assertRaises(CommandError):
            validate_test_database_names(
                environment_name=too_long, configured_name=too_long,
                explicitly_set=True, test_database_name=f"test_{too_long}",
            )

    def test_keepdb_and_unverified_parallel_execution_are_rejected(self):
        with self.assertRaises(CommandError):
            self.validate(keepdb=True)
        with self.assertRaises(CommandError):
            self.validate(parallel=2)

    def test_either_existing_source_or_test_name_is_rejected(self):
        for existing in (self.source_name, self.test_name):
            with self.subTest(existing=existing), self.assertRaises(CommandError):
                ensure_database_names_absent(self.source_name, self.test_name, {existing})
        ensure_database_names_absent(self.source_name, self.test_name, {"project_a_dev", "test_project_a_dev"})


class SafeTestRunnerBehaviorTests(SimpleTestCase):
    def test_database_catalog_failure_fails_closed(self):
        class FakeConnection:
            vendor = "postgresql"

            @contextmanager
            def _nodb_cursor(self):
                raise RuntimeError("catalog unavailable")
                yield None

        runner = SafeDiscoverRunner(verbosity=0)
        with patch("core.safe_test_runner.connections", {"default": FakeConnection()}):
            with self.assertRaisesRegex(CommandError, "DB一覧を確認できない"):
                runner._check_database_names_absent("project_a_verify_0123456789abcdef0123456789abcdef", "test_project_a_verify_0123456789abcdef0123456789abcdef")

    def test_unexpected_maintenance_database_is_rejected(self):
        class FakeCursor:
            def execute(self, _query, _params=None):
                return None

            def fetchone(self):
                return ("project_a_dev",)

        class FakeConnection:
            vendor = "postgresql"

            @contextmanager
            def _nodb_cursor(self):
                yield FakeCursor()

        runner = SafeDiscoverRunner(verbosity=0)
        with patch("core.safe_test_runner.connections", {"default": FakeConnection()}):
            with self.assertRaisesRegex(CommandError, "保守用接続先が想定外"):
                runner._check_database_names_absent("project_a_verify_0123456789abcdef0123456789abcdef", "test_project_a_verify_0123456789abcdef0123456789abcdef")

    def test_noinput_mode_cannot_enable_django_autoclobber_on_creation_race(self):
        runner = SafeDiscoverRunner(verbosity=0, interactive=False)

        def simulate_database_name_race(runner_instance, **kwargs):
            self.assertTrue(runner_instance.interactive)
            self.assertEqual(input("Django duplicate database prompt"), "no")
            raise SystemExit(1)

        with patch.object(runner, "_preflight"):
            with patch.object(DiscoverRunner, "setup_databases", autospec=True, side_effect=simulate_database_name_race):
                with self.assertRaises(SystemExit):
                    runner.setup_databases()
        self.assertFalse(runner.interactive)


class SafeTestCommandTests(SimpleTestCase):
    def test_project_command_overrides_django_test_command(self):
        from django.core.management import get_commands

        self.assertEqual(get_commands().get("test"), "core")

    def test_command_rejects_testrunner_override(self):
        from core.management.commands.test import Command

        command = Command()
        for override in ("django.test.runner.DiscoverRunner", "core.safe_test_runner.SafeDiscoverRunner", ""):
            with self.subTest(override=override), self.assertRaises(CommandError):
                command.handle(testrunner=override)
