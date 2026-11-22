"""Fail-closed test database creation for Project A's PostgreSQL tests."""

import builtins
import os
import re
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from django.test.runner import DiscoverRunner


_SAFE_DATABASE_NAME = re.compile(r"project_a_verify_[0-9a-f]{32}\Z")
_PROTECTED_DATABASE_NAMES = {"project_a_dev", "project_a_demo", "test_project_a_dev"}


def validate_test_database_names(
    *, environment_name, configured_name, explicitly_set, test_database_name,
    keepdb=False, parallel=0,
):
    """Validate naming and runner options without opening a database connection."""
    if not explicitly_set or not environment_name:
        raise CommandError("PROJECT_A_DB_NAMEをPowerShell環境変数で明示してください。")
    if configured_name != environment_name:
        raise CommandError("環境変数とDjangoの接続先DB名が一致しません。")
    if environment_name in _PROTECTED_DATABASE_NAMES or not _SAFE_DATABASE_NAME.fullmatch(environment_name):
        raise CommandError("テスト用の一意なDB名形式ではありません。")
    if len(environment_name.encode("ascii")) > 63:
        raise CommandError("元DB名がPostgreSQLの識別子長制限を超えています。")
    expected_test_name = f"test_{environment_name}"
    if test_database_name != expected_test_name:
        raise CommandError("DjangoのテストDB名が許可された命名形式と一致しません。")
    if len(test_database_name.encode("ascii")) > 63:
        raise CommandError("テストDB名がPostgreSQLの識別子長制限を超えています。")
    if test_database_name in _PROTECTED_DATABASE_NAMES:
        raise CommandError("保護対象DB名をテストDBとして使用できません。")
    if keepdb:
        raise CommandError("--keepdbは既存DBを再利用するため使用できません。")
    if parallel not in (None, 0, 1):
        raise CommandError("未確認の並列テストDBは使用できません。")
    return environment_name, test_database_name


def ensure_database_names_absent(source_name, test_name, existing_names):
    """Reject any pre-existing source or Django test database."""
    collisions = {source_name, test_name}.intersection(existing_names)
    if collisions:
        raise CommandError("元DB名またはテストDB名が既存DBと衝突しています。テストを開始しません。")


class SafeDiscoverRunner(DiscoverRunner):
    """DiscoverRunner that never autoclobbers a pre-existing PostgreSQL DB."""

    def _validated_names(self):
        if settings.DATABASES.keys() != {DEFAULT_DB_ALIAS}:
            raise CommandError("複数DB構成のテストは安全性未確認のため停止しました。")
        if connections[DEFAULT_DB_ALIAS].vendor != "postgresql":
            raise CommandError("安全なテストDB確認にはPostgreSQLが必要です。")

        connection = connections[DEFAULT_DB_ALIAS]
        source_name = settings.DATABASES[DEFAULT_DB_ALIAS]["NAME"]
        test_name = connection.creation._get_test_db_name()
        return validate_test_database_names(
            environment_name=os.environ.get("PROJECT_A_DB_NAME"),
            configured_name=source_name,
            explicitly_set=getattr(settings, "PROJECT_A_DB_NAME_EXPLICIT", False),
            test_database_name=test_name,
            keepdb=self.keepdb,
            parallel=self.parallel,
        )

    def _check_database_names_absent(self, source_name, test_name):
        connection = connections[DEFAULT_DB_ALIAS]
        try:
            with connection._nodb_cursor() as cursor:
                cursor.execute("SELECT current_database()")
                maintenance_database = cursor.fetchone()[0]
                if maintenance_database not in {"postgres", "template1"}:
                    raise CommandError("DB一覧を確認する保守用接続先が想定外です。テストを開始しません。")
                cursor.execute(
                    "SELECT datname FROM pg_catalog.pg_database "
                    "WHERE datname = %s OR datname = %s",
                    [source_name, test_name],
                )
                existing_names = {row[0] for row in cursor.fetchall()}
        except CommandError:
            raise
        except Exception:
            raise CommandError("PostgreSQLのDB一覧を確認できないため、テストを開始しません。") from None
        ensure_database_names_absent(source_name, test_name, existing_names)

    def _preflight(self):
        source_name, test_name = self._validated_names()
        self._check_database_names_absent(source_name, test_name)

    def setup_databases(self, **kwargs):
        self._preflight()
        # Django maps interactive=False (--noinput) to autoclobber=True. Force
        # the non-autoclobber path, and answer "no" if a DB appears after the
        # catalog preflight but before CREATE DATABASE.
        original_interactive = self.interactive
        self.interactive = True
        try:
            with patch.object(builtins, "input", return_value="no"):
                return super().setup_databases(**kwargs)
        finally:
            self.interactive = original_interactive
