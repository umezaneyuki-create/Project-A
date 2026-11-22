"""Prepare and validate isolated synthetic-facility demo data.

This command is restricted to a named synthetic database. Initial administrator
preparation uses the existing credential services; generated demo accounts get
a shared password hash only through the synthetic initial-generation path.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path

from django.contrib.auth import authenticate
from django import get_version as django_version
from django.conf import settings
from django.contrib.sessions.middleware import SessionMiddleware
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import get_connection
from django.core.management import BaseCommand, CommandError, call_command
from django.core.validators import validate_email
from django.db import connection, transaction
from django.test import override_settings
from django.test.client import RequestFactory
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone
from PIL import Image

from core.models import (
    ActivityMaster,
    ActivityPlan,
    ActivityRecord,
    FacilityOperationVersion,
    FacilityUser,
    HealthRecord,
    MealMenu,
    MealRecord,
    Notebook,
    OtherRecord,
    OperationHistory,
    PermissionRole,
    Photo,
    SystemLog,
    SystemSetting,
    SystemUser,
    WaterRecord,
    WeeklyPlanVersion,
)
from core.services.credential_issuance import (
    VerificationEvidence,
    initial_admin_status,
    issue_initial_admin_credentials,
)
from core.services.temporary_password_change import (
    PasswordChangeOutcome,
    change_temporary_password,
)
from core.services.activity_master import create_activity, issue_create_token as issue_activity_token
from core.services.bath_slots import confirm_settings as confirm_bath_slots, create_preview_token as preview_bath_slots
from core.services.facility_operations import (
    OPERATION_FIELDS,
    OPERATION_SETTING_LOCK_ID,
    import_initial_holidays_after_operation_registration,
    register_initial_operation_version,
    register_weekly_plan,
    save_water_cup_ml,
)
from core.services.water_records import issue_water_cup_token, register_water_cup
from core.services.insight_records import (
    confirm_insight,
    create_insight,
    issue_insight_create_token,
    issue_insight_record_token,
)
from core.services.facility_operations import evaluate_facility_opening
from core.services.facility_user_management import create_facility_user, register_facility_user_start_date
from core.services.facility_user_management import derive_facility_user_status
from core.services.family_accounts import register_family_account
from core.services.record_publication_defaults import (
    ACTIVITY_OBSERVATION_PUBLISH_CODE,
    BATH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    OTHER_RECORD_PUBLISH_CODE,
    PUBLICATION_DEFAULTS_LOCK_ID,
    PUBLICATION_SETTING_CATEGORY,
    WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    initialize_missing_publication_defaults,
)
from core.services.staff_account_management import (
    create_staff_account,
    set_staff_role_status,
    set_staff_status,
)
from core.services.staff_permissions import has_staff_permission
from core.services.health_records import issue_health_measurement_token, register_health_measurement
from core.services.meal_menus import create_meal_menu, issue_meal_menu_create_token
from core.services.meal_records import create_meal_record, issue_meal_record_token
from core.services.activity_plans import create_activity_plan, issue_create_token as issue_activity_plan_create_token
from core.services.activity_records import create_activity_records, issue_batch_token as issue_activity_record_batch_token
from core.services.notebooks import create_notebook
from core.services.photos import create_photo, issue_photo_create_token
from core.services.record_publication_defaults import (
    HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
    HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
    MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE as MEAL_RECORD_NOTE_PUBLISH_CODE,
    PublicationDefaultsError,
    read_publication_default,
)


SYNTHETIC_DATABASE_PREFIX = "project_a_synthetic_"
SYNTHETIC_ADMIN_EMAIL = "synthetic-admin@project-a.invalid"
MEMORY_EMAIL_SETTINGS = {
    "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    "EMAIL_HOST": "memory.invalid",
    "EMAIL_PORT": 0,
    "EMAIL_HOST_USER": "",
    "EMAIL_HOST_PASSWORD": "",
    "EMAIL_USE_TLS": True,
    "EMAIL_USE_SSL": False,
    "DEFAULT_FROM_EMAIL": "no-reply@project-a.invalid",
    "PROJECT_A_LOGIN_URL": "http://127.0.0.1:8000/staff/login/",
    "PROJECT_A_SUPPORT_CONTACT": "synthetic-support@project-a.invalid",
}
TEMPORARY_PASSWORD_PATTERN = re.compile(r"^一時パスワード: ([A-Za-z0-9]+)$", re.MULTILINE)


@dataclass(frozen=True)
class AdminCredentialPreparation:
    system_user_id: int
    login_identifier: str
    credential_status: str
    issuance_history_count: int
    password_change_history_count: int
    authenticated: bool


@dataclass(frozen=True)
class SyntheticFoundationResult:
    facility_users: int
    family_accounts: int
    staff_accounts: int
    weekly_plan_versions: int
    generated_date: str
    historical_start_date: str
    seed: int


@dataclass(frozen=True)
class SyntheticDailyResult:
    eligible_dates: tuple[str, ...]
    health_measurements: int
    meal_menus: int
    meal_records: int
    activity_plans: int
    activity_records: int
    photos: int
    notebooks: int
    water_records: int
    confirmed_insights: int
    excluded_past_dates: tuple[str, ...]
    not_generated: tuple[str, ...]


ROLE_GENERAL = "一般職員"
ROLE_REVIEWER = "記録確認担当"
ROLE_MANAGER = "施設管理者"
ROLE_ASSIGNMENTS = (ROLE_GENERAL,) * 4 + (ROLE_REVIEWER,) * 4
WEEKDAY_FIELDS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
IDENTITY_GENERATION_VERSION = "synthetic-facility-v1"


def validate_synthetic_database_name(database_name: str) -> None:
    """Reject every configured database except the explicit synthetic namespace."""
    if (
        not isinstance(database_name, str)
        or not database_name.startswith(SYNTHETIC_DATABASE_PREFIX)
        or len(database_name) <= len(SYNTHETIC_DATABASE_PREFIX)
        or not re.fullmatch(r"[a-z0-9_]+", database_name)
    ):
        raise CommandError(
            f"架空データ生成は {SYNTHETIC_DATABASE_PREFIX}<識別子> のDBだけで実行できます。"
        )


BASELINE_FORMAT_VERSION = 1
AUTHENTICATION_MODE_STANDARD = "standard"
AUTHENTICATION_MODE_DEMO = "demo_shared_password"
BASELINE_PAYLOADS = (
    "database/baseline.dump",
    "media/private_photos.tar",
    "validation-result.json",
)
BASELINE_HASHED_FILES = (*BASELINE_PAYLOADS, "manifest.json")


def parse_reference_date(value: str) -> date:
    """Parse a strict ISO calendar date for reproducible synthetic data."""
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("基準日はYYYY-MM-DD形式の正しい日付で指定してください。") from exc
    if parsed.isoformat() != value:
        raise argparse.ArgumentTypeError("基準日はYYYY-MM-DD形式の正しい日付で指定してください。")
    return parsed


def resolve_reference_date(reference_date: date | str | None = None) -> date:
    if reference_date is None:
        return timezone.localdate()
    if isinstance(reference_date, datetime) or not isinstance(reference_date, (date, str)):
        raise CommandError("基準日は日付またはYYYY-MM-DD形式で指定してください。")
    return parse_reference_date(reference_date) if isinstance(reference_date, str) else reference_date


def history_date_window(reference_date: date | str | None, history_days: int) -> tuple[date, date]:
    if not isinstance(history_days, int) or isinstance(history_days, bool) or not 1 <= history_days <= 14:
        raise CommandError("生成期間は1〜14日で指定してください。")
    end_date = resolve_reference_date(reference_date)
    return end_date - timedelta(days=history_days - 1), end_date


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_root() -> Path:
    return Path(settings.BASE_DIR).resolve().parents[1]


def _require_external_path(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(_project_root())
    except ValueError:
        return resolved
    raise CommandError(f"{label}はGit作業領域の外を指定してください。")


def _postgres_process_environment() -> dict[str, str]:
    """Pass configured libpq settings to PostgreSQL tools without printing them."""
    database = connection.settings_dict
    env = os.environ.copy()
    for source, target in (("HOST", "PGHOST"), ("PORT", "PGPORT"), ("USER", "PGUSER"),
                           ("PASSWORD", "PGPASSWORD")):
        value = database.get(source)
        if value:
            env[target] = str(value)
    options = database.get("OPTIONS") or {}
    if options.get("sslmode"):
        env["PGSSLMODE"] = str(options["sslmode"])
    return env


def _run_postgres_tool(command, *, runner=subprocess.run):
    try:
        completed = runner(
            command, env=_postgres_process_environment(), capture_output=True,
            check=False, text=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise CommandError("PostgreSQLバックアップ／復元ツールを実行できませんでした。") from exc
    if completed.returncode:
        # Never surface tool output: it can include connection details.
        raise CommandError(f"PostgreSQLツールが失敗しました（終了コード {completed.returncode}）。")
    return completed


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _assert_safe_media_tree(media_root: Path) -> Path:
    if media_root.is_symlink():
        raise CommandError("メディア元にシンボリックリンクは使用できません。")
    resolved = media_root.expanduser().resolve()
    configured = Path(settings.PROJECT_A_PRIVATE_PHOTO_ROOT).expanduser().resolve()
    if resolved != configured:
        raise CommandError("メディア元は現在の専用架空施設メディアルートと一致する必要があります。")
    if not resolved.is_dir():
        raise CommandError("写真メディアの保存元ディレクトリがありません。")
    for item in resolved.rglob("*"):
        if item.is_symlink() or not (item.is_dir() or item.is_file()):
            raise CommandError("メディア領域にシンボリックリンクまたは未対応ファイルがあります。")
    return resolved


def create_baseline_package(*, destination: Path, media_root: Path, seed: int,
                            reference_date: date | None = None,
                            demo_credentials: bool = False,
                            runner=subprocess.run) -> dict:
    """Create an atomic, checksummed package in a new path outside the repository."""
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("基準データ保存にはPostgreSQLが必要です。")
    from core.management.commands.validate_synthetic_facility import validate_foundation

    validation = validate_foundation(demo_credentials=demo_credentials)
    if validation["status"] != "valid" or not validation.get("baseline_ready", False):
        raise CommandError("基礎データまたはNo.32等の運用前提が未準備のため、基準データ保存を拒否しました。")
    destination = _require_external_path(Path(destination), "基準データ保存先")
    source_media = _assert_safe_media_tree(Path(media_root))
    if destination.exists():
        raise CommandError("既存の保存先は上書きしません。新しい保存先を指定してください。")
    destination.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(prefix="project-a-baseline-", dir=destination.parent))
    try:
        (staging / "database").mkdir()
        (staging / "media").mkdir()
        dump_path = staging / "database" / "baseline.dump"
        _run_postgres_tool([
            "pg_dump", "--format=custom", "--no-owner", "--no-privileges",
            "--file", str(dump_path), "--dbname", connection.settings_dict["NAME"],
        ], runner=runner)
        if not dump_path.is_file() or dump_path.stat().st_size == 0:
            raise CommandError("DBバックアップが作成されませんでした。")

        media_archive = staging / "media" / "private_photos.tar"
        with tarfile.open(media_archive, "w") as archive:
            for item in sorted(source_media.rglob("*")):
                if item.is_file():
                    archive.add(item, arcname=item.relative_to(source_media).as_posix(), recursive=False)
        _write_json(staging / "validation-result.json", validation)

        try:
            git_commit = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=_project_root(), capture_output=True,
                check=True, text=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            git_commit = None
        from django.db.migrations.executor import MigrationExecutor
        migration_leaves = sorted(f"{app}:{name}" for app, name in MigrationExecutor(connection).loader.graph.leaf_nodes())
        with connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            postgres_version = cursor.fetchone()[0]
        manifest = {
            "format_version": BASELINE_FORMAT_VERSION,
            "data_specification": IDENTITY_GENERATION_VERSION,
            "authentication_mode": (
                AUTHENTICATION_MODE_DEMO if demo_credentials else AUTHENTICATION_MODE_STANDARD
            ),
            "source_database": connection.settings_dict["NAME"],
            "created_at": timezone.now().isoformat(),
            "baseline_date": resolve_reference_date(reference_date).isoformat(),
            "runtime": {"python": platform.python_version(), "django": django_version()},
            "postgresql_server_version": postgres_version,
            "seed": seed,
            "git_commit": git_commit,
            "migration_leaves": migration_leaves,
            "counts": validation["counts"],
            "date_generation_classification": validation["date_generation_classification"],
            "media_files": {
                item.relative_to(source_media).as_posix(): _sha256(item)
                for item in sorted(source_media.rglob("*")) if item.is_file()
            },
            "payloads": list(BASELINE_PAYLOADS),
        }
        _write_json(staging / "manifest.json", manifest)
        checksums = "".join(f"{_sha256(staging / item)}  {item}\n" for item in BASELINE_HASHED_FILES)
        (staging / "SHA256SUMS").write_text(checksums, encoding="ascii")
        if destination.exists():
            raise CommandError("保存処理中に保存先が作成されたため、中断しました。")
        staging.rename(destination)
        return manifest
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def verify_baseline_package(package_path: Path) -> dict:
    original_package = Path(package_path).expanduser()
    if original_package.is_symlink():
        raise CommandError("基準データパッケージのルートにシンボリックリンクは使用できません。")
    package = original_package.resolve()
    manifest_path = package / "manifest.json"
    checksum_path = package / "SHA256SUMS"
    if (not package.is_dir() or (package / "database").is_symlink()
            or (package / "media").is_symlink()
            or manifest_path.is_symlink() or checksum_path.is_symlink()):
        raise CommandError("基準データパッケージの構成を確認できません。")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest.get("format_version") != BASELINE_FORMAT_VERSION
                or manifest.get("payloads") != list(BASELINE_PAYLOADS)):
            raise ValueError("unsupported manifest")
        if manifest.get("authentication_mode", AUTHENTICATION_MODE_STANDARD) not in (
                AUTHENTICATION_MODE_STANDARD, AUTHENTICATION_MODE_DEMO):
            raise ValueError("unsupported authentication mode")
        listed = {}
        for line in checksum_path.read_text(encoding="ascii").splitlines():
            digest, relative = line.split("  ", 1)
            if relative in listed or relative not in BASELINE_HASHED_FILES or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("invalid checksum entry")
            listed[relative] = digest
        if set(listed) != set(BASELINE_HASHED_FILES):
            raise ValueError("missing checksum")
        for relative, expected in listed.items():
            path = package.joinpath(*Path(relative).parts)
            try:
                path.resolve().relative_to(package)
            except ValueError as exc:
                raise ValueError("payload escaped package") from exc
            if path.is_symlink() or not path.is_file() or _sha256(path) != expected:
                raise ValueError("payload checksum mismatch")
        validation_result = json.loads((package / "validation-result.json").read_text(encoding="utf-8"))
        if not isinstance(validation_result, dict):
            raise ValueError("invalid validation result")
        expected_authentication_mode = manifest.get(
            "authentication_mode", AUTHENTICATION_MODE_STANDARD,
        )
        if validation_result.get("authentication_mode", AUTHENTICATION_MODE_STANDARD) != expected_authentication_mode:
            raise ValueError("authentication mode mismatch")
        media_manifest = manifest.get("media_files")
        if not isinstance(media_manifest, dict):
            raise ValueError("invalid media manifest")
        for relative, digest in media_manifest.items():
            relative_path = Path(relative)
            if (relative_path.is_absolute() or ".." in relative_path.parts
                    or not re.fullmatch(r"[0-9a-f]{64}", str(digest))):
                raise ValueError("unsafe media manifest entry")
        media_hashes = {}
        with tarfile.open(package / "media" / "private_photos.tar", "r") as archive:
            seen_members = set()
            for member in archive.getmembers():
                member_path = Path(member.name)
                if (member_path.is_absolute() or ".." in member_path.parts
                        or member.name in seen_members
                        or not (member.isfile() or member.isdir())):
                    raise ValueError("unsafe media archive")
                seen_members.add(member.name)
                if member.isfile():
                    source = archive.extractfile(member)
                    if source is None:
                        raise ValueError("unreadable media payload")
                    digest = hashlib.sha256()
                    with source:
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            digest.update(chunk)
                    media_hashes[member.name] = digest.hexdigest()
        if media_hashes != media_manifest:
            raise ValueError("media manifest mismatch")
        validate_synthetic_database_name(manifest["source_database"])
        return manifest
    except (OSError, ValueError, KeyError, json.JSONDecodeError, tarfile.TarError) as exc:
        raise CommandError("基準データのマニフェスト・ハッシュ・メディア構成が不正です。") from exc


def restore_baseline_package(*, package_path: Path, media_destination: Path,
                             runner=subprocess.run) -> dict:
    """Restore only into the currently configured, empty synthetic DB and a new media path."""
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("基準データ復元にはPostgreSQLが必要です。")
    manifest = verify_baseline_package(package_path)
    target_db = connection.settings_dict["NAME"]
    if target_db == manifest["source_database"]:
        raise CommandError("復元元と復元先DBが同一のため拒否しました。")
    host = str(connection.settings_dict.get("HOST") or "")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise CommandError("復元先はローカル隔離PostgreSQLに限定されます。")
    with connection.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')")
        if cursor.fetchall():
            raise CommandError("復元先DBに既存テーブルがあるため、上書き復元を拒否しました。")

    media_destination = _require_external_path(Path(media_destination), "復元メディアルート")
    if media_destination.exists():
        raise CommandError("既存メディアルートは上書きしません。")
    source_media = Path(settings.PROJECT_A_PRIVATE_PHOTO_ROOT).expanduser().resolve()
    if media_destination == source_media:
        raise CommandError("復元先メディアルートが現在のメディア元と同一です。")
    media_destination.parent.mkdir(parents=True, exist_ok=True)
    package = Path(package_path).expanduser().resolve()
    stage = Path(tempfile.mkdtemp(prefix="project-a-media-restore-", dir=media_destination.parent))
    moved_media = False
    database_restored = False
    try:
        with tarfile.open(package / "media" / "private_photos.tar", "r") as archive:
            for member in archive.getmembers():
                target = (stage / Path(member.name)).resolve()
                target.relative_to(stage.resolve())
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source = archive.extractfile(member)
                    if source is None:
                        raise CommandError("メディア復元対象を読み出せません。")
                    with source, target.open("xb") as output:
                        shutil.copyfileobj(source, output)
        if media_destination.exists():
            raise CommandError("復元中にメディアルートが作成されたため中断しました。")
        stage.rename(media_destination)
        moved_media = True
        _run_postgres_tool([
            "pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
            "--single-transaction", "--dbname", target_db,
            str(package / "database" / "baseline.dump"),
        ], runner=runner)
        database_restored = True
        from core.management.commands.validate_synthetic_facility import validate_foundation
        photo_storage = Photo._meta.get_field("file_reference").storage
        original_photo_location = photo_storage.location
        photo_storage.location = str(media_destination)
        try:
            with override_settings(PROJECT_A_PRIVATE_PHOTO_ROOT=media_destination):
                validation = validate_foundation(
                    demo_credentials=(manifest.get("authentication_mode", AUTHENTICATION_MODE_STANDARD)
                                      == AUTHENTICATION_MODE_DEMO),
                )
        finally:
            photo_storage.location = original_photo_location
        if (validation["status"] != "valid"
                or validation["counts"] != manifest.get("counts")
                or validation.get("authentication_mode", AUTHENTICATION_MODE_STANDARD)
                != manifest.get("authentication_mode", AUTHENTICATION_MODE_STANDARD)):
            raise CommandError("復元後のDB整合性検証に失敗しました。復元先を利用せず、内容を保全して確認してください。")
        restored_files = {
            item.relative_to(media_destination).as_posix(): _sha256(item)
            for item in sorted(media_destination.rglob("*")) if item.is_file()
        }
        if restored_files != manifest.get("media_files"):
            raise CommandError("復元後の写真メディア照合に失敗しました。復元先を利用しないでください。")
        return manifest
    except BaseException:
        if moved_media and not database_restored and media_destination.exists():
            shutil.rmtree(media_destination)
        raise
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def _extract_temporary_password(message) -> str:
    matches = TEMPORARY_PASSWORD_PATTERN.findall(message.body or "")
    if len(matches) != 1:
        raise CommandError("模擬メールから一時認証情報を一意に取得できませんでした。")
    return matches[0]


_SAFE_AUDIT_STATUS_KEYS = {
    "credential_status",
    "password_changed",
    "password_change_status",
}
_SENSITIVE_AUDIT_KEY_PARTS = {
    "password", "passwd", "pwd", "secret", "token", "apikey",
    "authorization", "authheader", "bearer",
}
_SENSITIVE_AUDIT_KEY_PAIRS = {
    ("api", "key"), ("access", "key"), ("private", "key"),
    ("signing", "key"), ("client", "key"), ("smtp", "credential"),
}


def _audit_key_holds_secret(key: str) -> bool:
    """Return whether an audit field name denotes secret material, not status."""
    normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
    if normalized in {re.sub(r"[^a-z0-9]", "", item) for item in _SAFE_AUDIT_STATUS_KEYS}:
        return False
    # Camel case and common separators are normalized without using substring
    # matches such as ``credential_status`` -> ``credential``.
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    words = re.sub(r"[^A-Za-z0-9]+", " ", words).casefold().split()
    compact_words = {re.sub(r"[^a-z0-9]", "", word) for word in words}
    return (bool(compact_words & _SENSITIVE_AUDIT_KEY_PARTS)
            or any(left in compact_words and right in compact_words
                   for left, right in _SENSITIVE_AUDIT_KEY_PAIRS)
            or normalized in {
        "passwordhash", "passwordvalue", "temporarypassword", "newpassword",
        "rawpassword", "clientsecret", "accesstoken", "refreshtoken",
        "apikey", "accesskey", "privatekey", "signingkey", "clientkey",
        "smtpcredential", "smtpcredentials",
    })


def assert_audit_data_has_no_plaintext_credentials(audit_data, credentials) -> None:
    """Fail closed on secret-bearing audit keys, values, or unsupported shapes.

    Only structured JSON-like data is accepted. Secret values are compared in
    memory and never included in the exception text.
    """
    secrets_to_check = tuple(
        value for value in credentials if isinstance(value, str) and value
    )

    def inspect(value) -> None:
        if isinstance(value, dict):
            for key, nested in value.items():
                if not isinstance(key, str):
                    raise CommandError("監査記録の形式を安全に確認できないため、処理を停止しました。")
                if _audit_key_holds_secret(key):
                    raise CommandError("監査記録に機密情報用の項目があるため、処理を停止しました。")
                inspect(nested)
        elif isinstance(value, (list, tuple)):
            for nested in value:
                inspect(nested)
        elif isinstance(value, str):
            if any(secret in value for secret in secrets_to_check):
                raise CommandError("監査記録に平文認証情報が含まれるため、処理を停止しました。")
        elif value is None or isinstance(value, (bool, int, float)):
            return
        else:
            raise CommandError("監査記録の形式を安全に確認できないため、処理を停止しました。")

    inspect(audit_data)


def _assert_empty_core_database() -> None:
    for model in apps.get_app_config("core").get_models():
        if model._meta.abstract or model._meta.proxy:
            continue
        if model._base_manager.exists():
            raise CommandError(
                "初回セットアップ前のcoreデータが空ではありません。既存DBを初期化・上書きしません。"
            )


def prepare_initial_admin_credentials(
    *,
    admin_name: str,
    new_password: str,
    password_confirmation: str,
    evidence: VerificationEvidence,
) -> AdminCredentialPreparation:
    """Run existing issuance/change flows with a process-local mail backend.

    Plaintext values are accepted only as in-memory function arguments (the
    CLI obtains the new password via getpass). They are never emitted or saved.
    """
    if connection.vendor != "postgresql":
        raise CommandError("架空施設の認証準備にはPostgreSQLが必要です。")
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if not isinstance(admin_name, str) or not admin_name.strip():
        raise CommandError("初回管理者名を入力してください。")
    if not isinstance(new_password, str) or new_password != password_confirmation:
        raise CommandError("新しいパスワードの確認入力が一致しません。")

    email = SYNTHETIC_ADMIN_EMAIL
    validate_email(email)
    if not SystemUser.objects.exists():
        _assert_empty_core_database()
        call_command(
            "initialize_facility",
            admin_name=admin_name.strip(),
            admin_name_kana="",
            admin_email=email,
            stdout=_NullOutput(),
        )

    try:
        status = initial_admin_status()
    except Exception as exc:
        raise CommandError("既存の初回管理者状態を安全に確認できません。") from exc
    admin = SystemUser.objects.get(pk=status["system_user_id"])
    if admin.email != email:
        raise CommandError("初回管理者が架空用メールアドレスではないため、模擬発行を拒否しました。")
    if admin.credential_status != SystemUser.CredentialStatus.NOT_ISSUED:
        raise CommandError("初回管理者が未発行状態ではありません。自動再発行は行いません。")
    try:
        validate_password(new_password, user=admin)
    except ValidationError as exc:
        raise CommandError("新しいパスワードが既存の強度条件を満たしません。") from exc

    outbox = None
    captured_message = None
    temporary_password = None
    try:
        with override_settings(**MEMORY_EMAIL_SETTINGS):
            backend = get_connection()
            with backend:
                # Access the backend's in-memory outbox only in this process.
                outbox = mail.outbox
                outbox_count_before = len(outbox)
                result = issue_initial_admin_credentials(evidence)
                if result["credential_status"] != SystemUser.CredentialStatus.TEMPORARY:
                    raise CommandError("初回発行が一時認証可能状態になりませんでした。")
                if len(outbox) != outbox_count_before + 1:
                    raise CommandError("隔離メールボックスの送信件数が1件ではありません。")
                captured_message = outbox[-1]
                temporary_password = _extract_temporary_password(captured_message)

            request = RequestFactory().post("/staff/change-temporary-password/")
            request.META["REMOTE_ADDR"] = "127.0.0.1"
            SessionMiddleware(lambda _request: None).process_request(request)
            request.session.save()
            changed = change_temporary_password(
                request,
                admin.login_identifier,
                temporary_password,
                new_password,
            )
            if changed.outcome != PasswordChangeOutcome.COMPLETED:
                raise CommandError(
                    f"既存の一時パスワード変更処理が完了しませんでした（結果: {changed.outcome}）。"
                )

        admin.refresh_from_db()
        authenticated = authenticate(
            login_identifier=admin.login_identifier,
            password=new_password,
        )
        if (
            admin.credential_status != SystemUser.CredentialStatus.REGULAR
            or admin.temporary_expires_at is not None
            or not admin.check_password(new_password)
            or authenticated is None
            or authenticated.pk != admin.pk
        ):
            raise CommandError("通常認証可能状態への移行を確認できませんでした。")

        history_rows = list(
            OperationHistory.objects.filter(
                target_entity="No.1", target_record_id=str(admin.pk)
            ).values_list("change_details", flat=True)
        )
        logs = list(SystemLog.objects.filter(
            source__in=("core.credential_issuance", "core.temporary_password_change")
        ).values_list("event_details", "related_info", "error_info"))
        # Inspect structured persisted audit values in memory without emitting them.
        assert_audit_data_has_no_plaintext_credentials(
            (history_rows, logs), (temporary_password, new_password),
        )

        return AdminCredentialPreparation(
            system_user_id=admin.pk,
            login_identifier=admin.login_identifier,
            credential_status=admin.credential_status,
            issuance_history_count=len(history_rows),
            password_change_history_count=sum(
                isinstance(row, dict) and row.get("action") == "temporary_password_changed"
                for row in history_rows
            ),
            authenticated=True,
        )
    finally:
        # Drop all references to the captured email and its plaintext body.
        if captured_message is not None:
            if outbox is not None and captured_message in outbox:
                outbox.remove(captured_message)
            captured_message.body = ""
            captured_message.subject = ""
            captured_message.to = []
        del temporary_password
        del captured_message
        del outbox


def _set_synthetic_demo_credentials(*, manager: SystemUser, manager_request,
                                    generated_accounts: list[SystemUser],
                                    demo_password: str) -> None:
    """Set a shared password only for the 38 accounts created in this run."""
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("デモ認証情報の初期設定には隔離PostgreSQLが必要です。")
    if (manager_request.user.pk != manager.pk
            or manager.credential_status != SystemUser.CredentialStatus.REGULAR
            or not has_staff_permission(manager_request, "STAFF_ACCOUNT", "manage")):
        raise CommandError("既存の通常認証済み施設管理者を確認できません。")
    if len(generated_accounts) != 38 or len({user.pk for user in generated_accounts}) != 38:
        raise CommandError("生成対象アカウントの件数または一意性が不整合です。")
    if any(user.pk == manager.pk for user in generated_accounts):
        raise CommandError("初回管理者はデモ用認証情報の対象外です。")
    if SystemUser.objects.exclude(pk=manager.pk).count() != 38:
        raise CommandError("初回管理者以外に既存アカウントがあるため、デモ認証設定を拒否しました。")

    expected_counts = {
        SystemUser.AccountType.STAFF: 8,
        SystemUser.AccountType.FAMILY: 27,
        SystemUser.AccountType.PERSON: 3,
    }
    actual_counts = {
        kind: sum(user.account_type == kind for user in generated_accounts)
        for kind in expected_counts
    }
    if actual_counts != expected_counts:
        raise CommandError("職員・家族・本人のデモアカウント構成が不整合です。")

    manager = SystemUser.objects.select_for_update().select_related("permission_role").get(pk=manager.pk)
    if (manager.account_type != SystemUser.AccountType.STAFF
            or manager.account_status != SystemUser.AccountStatus.ENABLED
            or manager.credential_status != SystemUser.CredentialStatus.REGULAR
            or manager.permission_role.role_name != ROLE_MANAGER
            or manager.permission_role.target_account_group != PermissionRole.AccountGroup.STAFF
            or manager.facility_user_id is not None):
        raise CommandError("初回管理者の既存保護条件を確認できません。")
    try:
        validate_password(demo_password, user=manager)
    except ValidationError as exc:
        raise CommandError("デモ用パスワードが既存の強度条件を満たしません。") from exc

    locked_accounts = []
    for generated in generated_accounts:
        user = SystemUser.objects.select_for_update(of=("self",)).select_related(
            "permission_role", "facility_user"
        ).get(pk=generated.pk)
        if (user.pk == manager.pk
                or user.account_status != SystemUser.AccountStatus.ENABLED
                or user.credential_status != SystemUser.CredentialStatus.NOT_ISSUED
                or user.has_usable_password()
                or user.temporary_expires_at is not None
                or user.issuance_id is not None):
            raise CommandError("生成対象アカウントの初期認証状態が不整合です。")
        role = user.permission_role
        if user.account_type == SystemUser.AccountType.STAFF:
            if (user.facility_user_id is not None
                    or role.target_account_group != PermissionRole.AccountGroup.STAFF
                    or role.role_name not in (ROLE_GENERAL, ROLE_REVIEWER)):
                raise CommandError("生成職員の既存ロール構成が不整合です。")
        elif (user.facility_user_id is None
                or role.target_account_group != PermissionRole.AccountGroup.FAMILY_AND_PERSON):
            raise CommandError("家族・本人アカウントの利用者紐づけまたは固定ロールが不整合です。")
        try:
            validate_password(demo_password, user=user)
        except ValidationError as exc:
            raise CommandError("デモ用パスワードが既存の強度条件を満たしません。") from exc
        locked_accounts.append(user)

    # The initial manager remains enabled, regular, and in its protected role;
    # only its synthetic-demo password hash is aligned with the other accounts.
    manager.set_password(demo_password)
    manager.save(update_fields=("password", "updated_at"))
    OperationHistory.objects.create(
        target_entity="No.1",
        target_record_id=str(manager.pk),
        operation_type=OperationHistory.OperationType.UPDATE,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=manager,
        operated_at=timezone.now(),
        change_details={
            "before": {"credential_status": SystemUser.CredentialStatus.REGULAR},
            "after": {
                "credential_status": SystemUser.CredentialStatus.REGULAR,
                "source": "synthetic_demo_initial_setup",
            },
        },
    )
    for user in locked_accounts:
        user.set_password(demo_password)
        user.credential_status = SystemUser.CredentialStatus.REGULAR
        user.temporary_expires_at = None
        user.save(update_fields=("password", "credential_status", "temporary_expires_at", "updated_at"))
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id=str(user.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=manager,
            operated_at=timezone.now(),
            change_details={
                "before": {"credential_status": SystemUser.CredentialStatus.NOT_ISSUED},
                "after": {
                    "credential_status": SystemUser.CredentialStatus.REGULAR,
                    "source": "synthetic_demo_initial_setup",
                },
            },
        )


def _authenticated_operator(login_identifier: str, password: str):
    user = authenticate(login_identifier=login_identifier, password=password)
    if (
        user is None
        or user.account_type != SystemUser.AccountType.STAFF
        or user.account_status != SystemUser.AccountStatus.ENABLED
        or user.credential_status != SystemUser.CredentialStatus.REGULAR
        or not user.permission_role_id
        or not PermissionRole.objects.filter(
            pk=user.permission_role_id,
            role_name=ROLE_MANAGER,
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).exists()
    ):
        raise CommandError("通常認証可能な施設管理者を確認できません。")
    request = RequestFactory().post("/synthetic-data-generation/")
    request.META["REMOTE_ADDR"] = "127.0.0.1"
    request.user = user
    SessionMiddleware(lambda _request: None).process_request(request)
    request.session.save()
    return user, request


def _authenticated_synthetic_recorder(login_identifier: str, password: str):
    user = authenticate(login_identifier=login_identifier, password=password)
    if (user is None or user.account_type != SystemUser.AccountType.STAFF
            or user.account_status != SystemUser.AccountStatus.ENABLED
            or user.credential_status != SystemUser.CredentialStatus.REGULAR
            or not user.permission_role_id
            or not PermissionRole.objects.filter(
                pk=user.permission_role_id,
                role_name__in=(ROLE_GENERAL, ROLE_REVIEWER),
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            ).exists()):
        raise CommandError("通常認証可能な架空施設の記録担当職員を確認できません。")
    request = RequestFactory().post("/synthetic-data-generation/")
    request.META["REMOTE_ADDR"] = "127.0.0.1"
    request.user = user
    SessionMiddleware(lambda _request: None).process_request(request)
    request.session.save()
    return user, request


def _assert_generation_state_is_empty(manager: SystemUser) -> None:
    if manager.credential_status != SystemUser.CredentialStatus.REGULAR:
        raise CommandError("生成操作者は通常認証可能である必要があります。")
    if SystemUser.objects.exclude(pk=manager.pk).exists():
        raise CommandError("初回管理者以外のNo.1があるため、新規生成を拒否しました。")
    if FacilityUser.objects.exists() or WeeklyPlanVersion.objects.exists():
        raise CommandError("施設利用者またはNo.37が既にあるため、重複生成を拒否しました。")
    if FacilityOperationVersion.objects.exists():
        raise CommandError("施設営業設定が既にあるため、上書き生成を拒否しました。")
    if SystemSetting.objects.exists():
        raise CommandError("No.32設定が既にあるため、上書き生成を拒否しました。")


def _weekly_values(index: int, seed: int, effective_date: date) -> dict[str, str | date]:
    if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= 35:
        raise CommandError("架空利用者番号を確認できません。")
    assignments = (
        (frozenset((1, 9, 15, 21, 27, 33)), {"wed", "sat"}, {"sat"}),
        (frozenset((2, 8, 14, 20, 26, 32)), {"tue", "fri"}, {"fri"}),
        (frozenset((3, 7, 13, 19, 25, 31)), {"mon", "thu"}, {"thu"}),
        (frozenset((4, 10, 16, 22, 28, 34)), {"mon", "thu"}, {"mon"}),
        (frozenset((5, 11, 17, 23, 29, 35)), {"tue", "fri"}, {"tue"}),
        (frozenset((6, 12, 18, 24, 30)), {"wed", "sat"}, {"wed"}),
    )
    attendance_days, bathing_days = next(
        (attendance, bathing) for members, attendance, bathing in assignments if index in members
    )
    values: dict[str, str | date] = {"effective_date": effective_date}
    for field in WEEKDAY_FIELDS:
        values[f"attendance_{field}"] = (
            WeeklyPlanVersion.DayValue.YES if field in attendance_days else WeeklyPlanVersion.DayValue.NO
        )
        values[f"bathing_{field}"] = (
            WeeklyPlanVersion.DayValue.YES if field in bathing_days else WeeklyPlanVersion.DayValue.NO
        )
    return values


SYNTHETIC_RESIDENT_SURNAMES = (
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
)


def synthetic_facility_user_identity(index: int, gender: str) -> tuple[str, str]:
    """Build deterministic sort-test names for the approved synthetic residents."""
    if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= len(SYNTHETIC_RESIDENT_SURNAMES):
        raise CommandError("架空利用者番号を確認できません。")
    surname, surname_kana = SYNTHETIC_RESIDENT_SURNAMES[index - 1]
    if gender == "男性":
        given_name, given_kana = "デモ男", "デモオ"
    elif gender == "女性":
        given_name, given_kana = "デモ子", "デモコ"
    else:
        raise CommandError("架空利用者の性別値が未設定または未対応です。")
    return f"{surname}　{given_name}", f"{surname_kana}　{given_kana}"


def _initialize_synthetic_publication_defaults(*, manager: SystemUser, request) -> dict[str, int]:
    """Create only the five No.32 rows unsupported by existing setup services.

    This is an initial synthetic-database bootstrap step, called before any
    facility users or operational records are generated. The two rows created
    by the existing initializer are validated and preserved.
    """
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("No.32公開初期値の架空初期登録にはPostgreSQLが必要です。")
    if (request.user.pk != manager.pk
            or manager.credential_status != SystemUser.CredentialStatus.REGULAR
            or not has_staff_permission(request, "NOTEBOOK_SYSTEM_SETTING", "manage")):
        raise CommandError("No.32公開初期値の架空初期登録には通常認証済みの設定管理者が必要です。")
    if (SystemUser.objects.exclude(pk=manager.pk).exists()
            or FacilityUser.objects.exists() or WeeklyPlanVersion.objects.exists()
            or HealthRecord.objects.exists() or MealMenu.objects.exists()
            or ActivityPlan.objects.exists() or Photo.objects.exists() or Notebook.objects.exists()):
        raise CommandError("No.32初期登録は架空施設の初期生成段階に限定されています。")

    specs = (
        (HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE, "健康記録特記事項公開初期値", "区分"),
        (BATH_RECORD_SPECIAL_NOTE_PUBLISH_CODE, "入浴特記事項公開初期値", "選択"),
        (MEAL_RECORD_SPECIAL_NOTE_PUBLISH_CODE, "食事記録特記事項公開初期値", "区分"),
        (ACTIVITY_OBSERVATION_PUBLISH_CODE, "活動観察記録公開初期値", "区分"),
        (OTHER_RECORD_PUBLISH_CODE, "気づき記録公開初期値", "区分"),
    )
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [PUBLICATION_DEFAULTS_LOCK_ID])
            base_codes = (
                HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE,
                WATER_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
            )
            base_rows = {row.setting_code: row for row in SystemSetting.objects.select_for_update().filter(
                setting_code__in=base_codes,
            )}
            if set(base_rows) != set(base_codes) or any(
                    not row.is_active or row.setting_category != PUBLICATION_SETTING_CATEGORY
                    or row.setting_value != "非公開"
                    or row.value_type not in {"区分", "選択"}
                    for row in base_rows.values()):
                raise CommandError("既存サービスが登録したNo.32初期値2件が不正です。")

            existing = {row.setting_code: row for row in SystemSetting.objects.select_for_update().filter(
                setting_code__in=[spec[0] for spec in specs],
            )}
            if existing:
                raise CommandError("No.32の不足設定が既に存在するため、重複登録を拒否しました。")
            created = 0
            for code, name, value_type in specs:
                setting = SystemSetting.objects.create(
                    setting_code=code,
                    setting_name=name,
                    setting_category=PUBLICATION_SETTING_CATEGORY,
                    setting_value="非公開",
                    value_type=value_type,
                    unit="",
                    display_order=None,
                    description="架空施設の初期生成専用。承認済みNo.32公開初期値。",
                    is_active=True,
                )
                OperationHistory.objects.create(
                    target_entity="No.32",
                    target_record_id=str(setting.pk),
                    operation_type=OperationHistory.OperationType.CREATE,
                    actor_type=OperationHistory.ActorType.SYSTEM_USER,
                    actor=manager,
                    operated_at=timezone.now(),
                    change_details={
                        "before": None,
                        "after": {
                            "setting_code": setting.setting_code,
                            "setting_name": setting.setting_name,
                            "setting_category": setting.setting_category,
                            "setting_value": setting.setting_value,
                            "value_type": setting.value_type,
                            "is_active": setting.is_active,
                        },
                        "source": "synthetic_facility_initial_setup",
                    },
                )
                created += 1
            return {"created": created, "preserved": len(base_rows)}
    except CommandError:
        raise
    except Exception as exc:
        raise CommandError("No.32公開初期値の初期登録とNo.29履歴を一体保存できませんでした。") from exc


def _register_synthetic_initial_weekly_plan(*, manager: SystemUser, request, resident: FacilityUser,
                                            values: dict[str, str | date], reference_date: date,
                                            history_days: int) -> WeeklyPlanVersion:
    """Create the synthetic-only historical No.37 initial version.

    This is the sole date-policy exception: new resident, no start date, no
    existing No.37, explicit approved manager, PostgreSQL, and synthetic DB.
    No.29 records the real preparation time and the system-user actor.
    """
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("No.37初期生成にはPostgreSQLが必要です。")
    if (request.user.pk != manager.pk
            or not PermissionRole.objects.filter(
                pk=manager.permission_role_id,
                role_name=ROLE_MANAGER,
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            ).exists()
            or not has_staff_permission(request, "BASIC_WEEKLY_PLAN", "create")):
        raise CommandError("No.37初期生成には通常のNo.37登録権限を持つ管理者が必要です。")
    if resident.start_date is not None or WeeklyPlanVersion.objects.filter(facility_user=resident).exists():
        raise CommandError("No.37初期生成の対象は利用開始日前・設定未登録の利用者に限ります。")
    expected_fields = {"effective_date", *(f"{kind}_{day}" for kind in ("attendance", "bathing") for day in WEEKDAY_FIELDS)}
    if set(values) != expected_fields or not isinstance(values.get("effective_date"), date):
        raise CommandError("No.37の適用日または14曜日項目を確認してください。")
    first_date, end_date = history_date_window(reference_date, history_days)
    if not first_date <= values["effective_date"] <= end_date:
        raise CommandError("No.37初期生成日は指定基準日の対象期間内に限られます。")
    if any(values[field] not in WeeklyPlanVersion.DayValue.values for field in expected_fields - {"effective_date"}):
        raise CommandError("No.37の14曜日値を確認してください。")

    before = None
    after = {
        "facility_user_id": resident.pk,
        **{key: value.isoformat() if isinstance(value, date) else value for key, value in values.items()},
        "version_status": WeeklyPlanVersion.VersionStatus.REGISTERED,
        "source": "synthetic_facility_initial_setup",
    }
    plan = WeeklyPlanVersion.objects.create(
        facility_user=resident,
        version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
        **values,
    )
    OperationHistory.objects.create(
        target_entity="No.37",
        target_record_id=str(plan.pk),
        operation_type=OperationHistory.OperationType.CREATE,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=manager,
        operated_at=timezone.now(),
        change_details={"before": before, "after": after},
    )
    return plan


def _register_synthetic_initial_operation_version(*, manager: SystemUser, request,
                                                   values: dict[str, str | date],
                                                   reference_date: date, history_days: int) -> FacilityOperationVersion:
    """Create only the first synthetic No.38 version with a historical start.

    This is limited to an empty synthetic PostgreSQL database and the initial
    facility setup. The ordinary No.38 registration service remains unchanged.
    """
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("No.38初期生成にはPostgreSQLが必要です。")
    if (request.user.pk != manager.pk
            or not PermissionRole.objects.filter(
                pk=manager.permission_role_id,
                role_name=ROLE_MANAGER,
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            ).exists()
            or not has_staff_permission(request, "FACILITY_OPERATION_SETTING", "manage")):
        raise CommandError("No.38初期生成には通常の施設営業設定管理権限を持つ管理者が必要です。")
    expected_fields = {"effective_date", "holiday_policy", *OPERATION_FIELDS}
    if set(values) != expected_fields or not isinstance(values.get("effective_date"), date):
        raise CommandError("No.38の適用日、営業曜日7項目、祝日営業区分を確認してください。")
    effective_date = values["effective_date"]
    first_date, end_date = history_date_window(reference_date, history_days)
    if not first_date <= effective_date <= end_date:
        raise CommandError("No.38初回生成日は指定基準日の対象期間内に限られます。")
    if any(values[field] not in FacilityOperationVersion.DayValue.values for field in OPERATION_FIELDS):
        raise CommandError("No.38の営業曜日7項目を確認してください。")
    if values["holiday_policy"] not in FacilityOperationVersion.HolidayPolicy.values:
        raise CommandError("No.38の祝日営業区分を確認してください。")
    if FacilityOperationVersion.objects.exists():
        raise CommandError("No.38初回生成は未登録DBに限ります。既存版を変更しません。")
    _assert_generation_state_is_empty(manager)

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [OPERATION_SETTING_LOCK_ID])
        if FacilityOperationVersion.objects.select_for_update().exists():
            raise CommandError("No.38初回生成中に既存版が検出されたため中断しました。")
        version = FacilityOperationVersion.objects.create(
            version_status=FacilityOperationVersion.VersionStatus.REGISTERED,
            **values,
        )
        after = {
            **{key: value.isoformat() if isinstance(value, date) else value for key, value in values.items()},
            "version_status": version.version_status,
            "source": "synthetic_facility_initial_setup",
        }
        OperationHistory.objects.create(
            target_entity="No.38",
            target_record_id=str(version.pk),
            operation_type=OperationHistory.OperationType.CREATE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=manager,
            operated_at=timezone.now(),
            change_details={"before": None, "after": after},
        )
        return version


def generate_synthetic_foundation(*, manager: SystemUser, request, demo_password: str,
                                  seed: int = 20261120,
                                  history_days: int = 14,
                                  reference_date: date | None = None) -> SyntheticFoundationResult:
    """Create synthetic foundation with an isolated No.4/37 historical start."""
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise CommandError("固定シードは整数で指定してください。")
    _assert_generation_state_is_empty(manager)
    historical_start_date, resolved_reference_date = history_date_window(reference_date, history_days)

    try:
        with transaction.atomic():
            generated_accounts: list[SystemUser] = []
            role_map = {
                role.role_name: role
                for role in PermissionRole.objects.select_for_update().filter(
                    role_name__in=(ROLE_GENERAL, ROLE_REVIEWER, ROLE_MANAGER),
                    target_account_group=PermissionRole.AccountGroup.STAFF,
                )
            }
            if set(role_map) != {ROLE_GENERAL, ROLE_REVIEWER, ROLE_MANAGER}:
                raise CommandError("初回セットアップ済みの承認済み職員ロールが不足しています。")
            for role_name in (ROLE_GENERAL, ROLE_REVIEWER):
                role = role_map[role_name]
                if role.status != PermissionRole.Status.ENABLED:
                    set_staff_role_status(
                        request, role.pk, enabled=True,
                        expected_updated_at=role.updated_at.isoformat(),
                    )

            operation_values = {
                "effective_date": historical_start_date,
                "holiday_policy": FacilityOperationVersion.HolidayPolicy.GENERALLY_CLOSED,
                "sunday": FacilityOperationVersion.DayValue.CLOSED,
                "monday": FacilityOperationVersion.DayValue.OPEN,
                "tuesday": FacilityOperationVersion.DayValue.OPEN,
                "wednesday": FacilityOperationVersion.DayValue.OPEN,
                "thursday": FacilityOperationVersion.DayValue.OPEN,
                "friday": FacilityOperationVersion.DayValue.OPEN,
                "saturday": FacilityOperationVersion.DayValue.OPEN,
            }
            if historical_start_date < resolved_reference_date:
                _register_synthetic_initial_operation_version(
                    manager=manager, request=request, values=operation_values,
                    reference_date=resolved_reference_date, history_days=history_days,
                )
            else:
                register_initial_operation_version(request, operation_values)
            save_water_cup_ml(request, "200")
            initialize_missing_publication_defaults()
            _initialize_synthetic_publication_defaults(manager=manager, request=request)

            bath_values = {
                "overall_start": "09:00", "overall_end": "16:00",
                "break_enabled": True, "break_start": "12:00", "break_end": "13:00",
                "standard_minutes": "40",
            }
            _normalized, _slots, preview = preview_bath_slots(actor_id=manager.pk, values=bath_values)
            confirm_bath_slots(request, bath_values, preview)

            activity = create_activity(
                request,
                token=issue_activity_token(actor_id=manager.pk),
                activity_name="季節の制作活動",
                activity_category="創作",
                activity_description="架空施設データ用の活動マスタ",
            )

            for index, role_name in enumerate(ROLE_ASSIGNMENTS, start=1):
                staff = create_staff_account(
                    request,
                    {
                        "permission_role": role_map[role_name],
                        "full_name": f"架空職員{index:02d}",
                        "name_kana": f"カクウショクイン{index:02d}",
                        "position": ("看護職員" if index == 1 else "介護職員"),
                        "email": f"staff{index:02d}@synthetic.project-a.invalid",
                        "phone": "",
                    },
                )
                set_staff_status(
                    request, staff.pk, enabled=True,
                    reason="架空施設基準データの準備",
                    expected_updated_at=staff.updated_at.isoformat(),
                )
                generated_accounts.append(staff)

            for index in range(1, 36):
                gender = "女性" if index % 2 else "男性"
                full_name, name_kana = synthetic_facility_user_identity(index, gender)
                resident = create_facility_user(
                    request,
                    {
                        "full_name": full_name,
                        "name_kana": name_kana,
                        "date_of_birth": date(1938 + index % 20, 1 + index % 12, 1 + index % 27),
                        "gender": gender,
                        "care_level": FacilityUser.CareLevel.values[(index - 1) % len(FacilityUser.CareLevel.values)],
                        "contact_name": f"架空連絡窓口{index:02d}",
                        "contact_relationship": "家族",
                        "contact_phone": f"000-0000-{index:04d}",
                        "contact_email": f"contact{index:02d}@synthetic.project-a.invalid",
                        "resident_address": f"架空県架空市テスト町{index:02d}番地",
                        "contact_address": f"架空県架空市テスト町{index:02d}番地",
                        "body_condition": "架空データ",
                        "cognitive_condition": "架空データ",
                        "health_notes": "架空データ。実在利用者情報ではありません。",
                        "care_notes": "架空データ。",
                        "remarks": "合成受入データ",
                    },
                )
                weekly_values = _weekly_values(index, seed, historical_start_date)
                if historical_start_date < resolved_reference_date:
                    _register_synthetic_initial_weekly_plan(
                        manager=manager, request=request, resident=resident, values=weekly_values,
                        reference_date=resolved_reference_date, history_days=history_days,
                    )
                else:
                    register_weekly_plan(request, resident, weekly_values, initial_only=True)
                register_facility_user_start_date(request, resident.pk, historical_start_date)
                if index <= 30:
                    family_account = register_family_account(
                        request,
                        resident.pk,
                        {
                            "account_type": (
                                SystemUser.AccountType.PERSON
                                if index % 10 == 0
                                else SystemUser.AccountType.FAMILY
                            ),
                            "full_name": (
                                f"架空利用者{index:02d}"
                                if index % 10 == 0
                                else f"架空家族{index:02d}"
                            ),
                            "name_kana": f"カクウアカウント{index:02d}",
                            "user_relationship": "本人" if index % 10 == 0 else "子",
                            "email": f"family{index:02d}@synthetic.project-a.invalid",
                            "phone": "",
                        },
                    )
                    generated_accounts.append(family_account)

            _set_synthetic_demo_credentials(
                manager=manager,
                manager_request=request,
                generated_accounts=generated_accounts,
                demo_password=demo_password,
            )
            from core.management.commands.validate_synthetic_facility import validate_foundation
            validation = validate_foundation(demo_credentials=True)
            if validation["status"] != "valid" or not validation.get("baseline_ready", False):
                raise CommandError("デモ認証状態を含む架空施設の検証に失敗しました。生成を取り消します。")

    except CommandError:
        raise
    except Exception as exc:
        raise CommandError(
            "架空データの生成に失敗しました。DBトランザクションをロールバックしました。"
        ) from exc

    return SyntheticFoundationResult(
        facility_users=FacilityUser.objects.count(),
        family_accounts=SystemUser.objects.filter(
            account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            facility_user__isnull=False,
        ).count(),
        staff_accounts=SystemUser.objects.filter(account_type=SystemUser.AccountType.STAFF).count(),
        weekly_plan_versions=WeeklyPlanVersion.objects.filter(
            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED
        ).count(),
        generated_date=resolved_reference_date.isoformat(),
        historical_start_date=historical_start_date.isoformat(),
        seed=seed,
    )


def _synthetic_png() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (96, 96), color=(245, 220, 120)).save(stream, format="PNG")
    return stream.getvalue()


def generate_synthetic_daily_records(*, manager: SystemUser, request, seed: int = 20261120,
                                     history_days: int = 14,
                                     reference_date: date | None = None,
                                     confirmation_request=None) -> SyntheticDailyResult:
    """Generate service-permitted A-class examples only on known open days.

    This does not backdate No.38 or bypass any business-service date checks.
    Historical No.4/37 applicability alone is not enough to assert that the
    facility was open.
    """
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    if connection.vendor != "postgresql":
        raise CommandError("架空日別データ生成にはPostgreSQLが必要です。")
    if request.user.pk != manager.pk or manager.credential_status != SystemUser.CredentialStatus.REGULAR:
        raise CommandError("通常認証済みの生成管理者を確認できません。")
    media_root = _require_external_path(Path(settings.PROJECT_A_PRIVATE_PHOTO_ROOT), "架空写真保存先")
    first_date, today = history_date_window(reference_date, history_days)
    target_dates = []
    excluded = []
    residents = list(FacilityUser.objects.order_by("pk"))
    for target_date in (first_date + timedelta(days=offset) for offset in range(history_days)):
        active = [resident for resident in residents
                  if derive_facility_user_status(resident, target_date) == "利用中"
                  and WeeklyPlanVersion.objects.filter(
                      facility_user=resident, effective_date__lte=target_date,
                      version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
                  ).exists()]
        opening = evaluate_facility_opening(target_date)
        if (len(active) != len(residents) or not residents
                or not opening.in_scope or opening.operating is not True):
            excluded.append(target_date.isoformat())
            continue
        target_dates.append(target_date)
    if not target_dates:
        raise CommandError("営業日・利用状態が確認できる生成対象日がありません。No.38を過去日へ変更しません。")
    for target_date in target_dates:
        if (HealthRecord.objects.filter(target_date=target_date).exists()
                or MealMenu.objects.filter(target_date=target_date).exists()
                or ActivityPlan.objects.filter(target_date=target_date).exists()
                or Photo.objects.filter(captured_at__date=target_date).exists()
                or Notebook.objects.filter(target_date=target_date).exists()
                or WaterRecord.objects.filter(created_at__date=target_date).exists()
                or OtherRecord.objects.filter(created_at__date=target_date).exists()):
            raise CommandError(f"既存の日別データがあるため、重複生成を拒否しました（{target_date.isoformat()}）。")

    saved_photo_names = []
    health_count = meal_menu_count = meal_record_count = 0
    activity_plan_count = activity_record_count = photo_count = notebook_count = 0
    water_record_count = confirmed_insight_count = 0
    not_generated = []
    weekly_plans = {
        plan.facility_user_id: plan
        for plan in WeeklyPlanVersion.objects.filter(
            facility_user_id__in=[resident.pk for resident in residents],
            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
            effective_date__lte=max(target_dates),
        ).order_by("facility_user_id", "effective_date", "pk")
    }
    try:
        for code in (HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_CODE,
                     HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_CODE):
            read_publication_default(code)
        health_ready = True
    except PublicationDefaultsError:
        health_ready = False
        not_generated.append("健康測定：既存No.32公開初期値が未登録または不正")
    try:
        read_publication_default(MEAL_RECORD_NOTE_PUBLISH_CODE)
        meal_record_ready = True
    except PublicationDefaultsError:
        meal_record_ready = False
        not_generated.append("食事記録：既存No.32公開初期値が未登録または不正")
    try:
        with transaction.atomic():
            for target_date in target_dates:
                residents = list(FacilityUser.objects.order_by("pk"))
                weekday_field = WEEKDAY_FIELDS[(target_date.weekday() + 1) % 7]
                scheduled_residents = [
                    resident for resident in residents
                    if (resident_plan := weekly_plans.get(resident.pk)) is not None
                    and getattr(resident_plan, f"attendance_{weekday_field}") == WeeklyPlanVersion.DayValue.YES
                ]
                if health_ready:
                    for index, resident in enumerate(scheduled_residents, start=1):
                        measured_at = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
                        if target_date == today and measured_at > timezone.now():
                            measured_at = timezone.now()
                        register_health_measurement(
                            request, resident.pk, target_date,
                            {
                                "measured_at": measured_at,
                                "temperature": f"{36 + (index % 5) / 10:.1f}",
                                "systolic_blood_pressure": 110 + index % 20,
                                "diastolic_blood_pressure": 65 + index % 12,
                                "pulse": 65 + index % 18,
                                "oxygen_saturation": 96 + index % 4,
                                "weight": None,
                                "height": None,
                            },
                            issue_health_measurement_token(
                                actor_id=manager.pk, facility_user_id=resident.pk, target_date=target_date,
                            ),
                        )
                        health_count += 1

                menu = create_meal_menu(
                    request,
                    token=issue_meal_menu_create_token(actor_id=manager.pk, target_date=target_date),
                    meal_type=MealMenu.MealType.LUNCH,
                    menu_content="架空データ：季節の主菜・副菜",
                    notes="生成された架空施設データ",
                ).meal_menu
                meal_menu_count += 1
                if meal_record_ready:
                    for index, resident in enumerate(scheduled_residents, start=1):
                        create_meal_record(
                            request,
                            token=issue_meal_record_token(
                                actor_id=manager.pk, facility_user_id=resident.pk, meal_menu_id=menu.pk,
                            ),
                            main_portion=(MealRecord.Portion.NINE_TENTHS if (index + seed) % 3 else MealRecord.Portion.FULL),
                            side_portion=(MealRecord.Portion.EIGHT_TENTHS if (index + seed) % 4 else MealRecord.Portion.FULL),
                        )
                        meal_record_count += 1

                activity_master = ActivityMaster.objects.filter(
                    is_active=ActivityMaster.Status.ACTIVE,
                ).order_by("pk").first()
                if activity_master is None:
                    raise CommandError("有効な活動マスタがありません。活動記録は生成できません。")
                activity_plan = create_activity_plan(
                    request,
                    token=issue_activity_plan_create_token(actor_id=manager.pk),
                    activity_master_id=activity_master.pk,
                    target_date=target_date,
                    start_time="14:00", end_time="14:45",
                    plan_description="架空データ：季節の制作活動",
                    place="施設内", notes="架空施設統合データ",
                )
                activity_plan_count += 1
                participating_ids = [resident.pk for index, resident in enumerate(residents, start=1)
                                     if (index + seed) % 5 != 0 and resident in scheduled_residents]
                absent_ids = [resident.pk for index, resident in enumerate(residents, start=1)
                              if (index + seed) % 5 == 0 and resident in scheduled_residents]
                for facility_user_ids, attendance in (
                    (participating_ids, ActivityRecord.Attendance.PARTICIPATED),
                    (absent_ids, ActivityRecord.Attendance.ABSENT),
                ):
                    if facility_user_ids:
                        records = create_activity_records(
                            request,
                            token=issue_activity_record_batch_token(
                                actor_id=manager.pk, facility_user_ids=facility_user_ids,
                                planned=True, activity_id=activity_plan.pk,
                                attendance=attendance, supplement="架空施設の生成データ",
                            ),
                        )
                        activity_record_count += len(records)

                if scheduled_residents:
                    resident = scheduled_residents[(seed + target_date.toordinal()) % len(scheduled_residents)]
                    uploaded = SimpleUploadedFile(
                        "synthetic.png", _synthetic_png(), content_type="image/png",
                    )
                    photo = create_photo(
                        request, token=issue_photo_create_token(actor_id=manager.pk),
                        uploaded=uploaded, facility_users=[resident],
                        comment="架空施設の合成画像", captured_at=timezone.make_aware(
                            datetime.combine(target_date, time(11, 0))),
                    )
                    saved_photo_names.append(photo.file_reference.name)
                    photo_count += 1
                    create_notebook(
                        request, facility_user_id=resident.pk, target_date=target_date,
                        body="架空データによる連絡帳下書きです。実際の職員確認・公開は行っていません。",
                    )
                    notebook_count += 1
                if target_date == timezone.localdate():
                    user_one = FacilityUser.objects.order_by("pk").first()
                    if user_one is not None and user_one in scheduled_residents:
                        water_result = register_water_cup(
                            request, user_one.pk,
                            issue_water_cup_token(actor_id=manager.pk, facility_user_id=user_one.pk),
                        )
                        if water_result.record is None:
                            raise CommandError("当日の架空水分記録を確認できません。")
                        water_record_count += int(water_result.created)

                        insight_token = issue_insight_create_token(
                            actor_id=manager.pk, facility_user_id=user_one.pk,
                            categories=(OtherRecord.RecordCategory.HEALTH,),
                        )
                        insight = create_insight(
                            request, token=insight_token,
                            record_category=OtherRecord.RecordCategory.HEALTH,
                            meal_menu_id=None,
                            content="午後の休憩時、職員の声かけに笑顔で応じ、落ち着いて過ごされた。",
                        )
                        confirmer_request = confirmation_request or request
                        confirm_insight(
                            confirmer_request, record_id=insight.pk,
                            token=issue_insight_record_token(
                                actor_id=confirmer_request.user.pk, record=insight, operation="confirm",
                            ),
                        )
                        confirmed_insight_count += 1
    except Exception as exc:
        storage = Photo._meta.get_field("file_reference").storage
        for name in saved_photo_names:
            try:
                storage.delete(name)
            except OSError:
                pass
        if isinstance(exc, CommandError):
            raise
        raise CommandError("日別架空データ生成に失敗しました。DB処理はロールバックしました。") from exc

    return SyntheticDailyResult(
        eligible_dates=tuple(day.isoformat() for day in target_dates),
        health_measurements=health_count, meal_menus=meal_menu_count,
        meal_records=meal_record_count, activity_plans=activity_plan_count,
        activity_records=activity_record_count, photos=photo_count, notebooks=notebook_count,
        water_records=water_record_count, confirmed_insights=confirmed_insight_count,
        excluded_past_dates=tuple(excluded), not_generated=tuple(not_generated),
    )


class _NullOutput:
    """Discard nested setup text so no issuance material can leak to output."""

    def write(self, *args, **kwargs):
        return None


class Command(BaseCommand):
    help = "Prepare an initial operator or generate synthetic-facility foundation data in an isolated database."

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument("--prepare-admin", action="store_true")
        modes.add_argument("--generate", action="store_true")
        modes.add_argument("--generate-daily", action="store_true")
        modes.add_argument("--save-baseline", metavar="PACKAGE_PATH")
        modes.add_argument("--restore-baseline", metavar="PACKAGE_PATH")
        parser.add_argument("--admin-name", default="")
        parser.add_argument("--operator-login-id", default="")
        parser.add_argument("--seed", type=int, default=20261120)
        parser.add_argument("--history-days", type=int, default=14)
        parser.add_argument("--reference-date", type=parse_reference_date, default=None,
                            help="架空データの対象期間末日（YYYY-MM-DD）。省略時は日本時間の当日")
        parser.add_argument("--media-root", default="")
        parser.add_argument("--restore-media-root", default="")
        parser.add_argument("--confirm", action="store_true")
        parser.add_argument(
            "--demo-credentials", action="store_true",
            help="デモ共通パスワード認証状態として検証・保存する",
        )

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError("明示的な --confirm が必要です。")
        validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise CommandError("非表示パスワード入力が可能なローカル端末から実行してください。")

        if options["prepare_admin"]:
            self._prepare_admin(options)
            return
        if options["generate"]:
            self._generate(options)
            return
        if options["generate_daily"]:
            self._generate_daily(options)
            return
        if options["save_baseline"]:
            self._save_baseline(options)
            return
        self._restore_baseline(options)

    def _prepare_admin(self, options):
        if not options["admin_name"].strip():
            raise CommandError("--admin-name を指定してください。")
        new_password = getpass.getpass("新しい管理者パスワード: ")
        password_confirmation = getpass.getpass("新しい管理者パスワード（確認）: ")
        evidence = VerificationEvidence(
            verification_method="架空施設データ作成者による隔離環境内の本人確認",
            verification_result="一致",
            recipient_category="本人",
            recipient_authority_result="確認済み",
            identity_confirmation_reference="synthetic-admin-local-confirmation",
            maintenance_record_reference="synthetic-facility-local-preparation",
            facility_approval_reference="synthetic-facility-setup-approval",
            operator_reference=options["admin_name"].strip(),
            reason="架空施設統合データの隔離準備",
        )
        try:
            result = prepare_initial_admin_credentials(
                admin_name=options["admin_name"],
                new_password=new_password,
                password_confirmation=password_confirmation,
                evidence=evidence,
            )
        finally:
            del new_password
            del password_confirmation
        self.stdout.write(self.style.SUCCESS(
            "初回管理者の通常認証可能状態を確認しました。認証情報の詳細は表示していません。"
        ))
        self.stdout.write(
            f"確認結果: login_identifier={result.login_identifier}, "
            f"credential_status={result.credential_status}, authenticated={result.authenticated}"
        )

    def _generate(self, options):
        login_identifier = options["operator_login_id"].strip()
        if not login_identifier:
            raise CommandError("--operator-login-id を指定してください。")
        password = getpass.getpass("施設管理者パスワード: ")
        demo_password = getpass.getpass("全デモアカウント共通パスワード: ")
        demo_password_confirmation = getpass.getpass("全デモアカウント共通パスワード（確認）: ")
        try:
            if demo_password != demo_password_confirmation:
                raise CommandError("デモ用パスワードの確認入力が一致しません。")
            manager, request = _authenticated_operator(login_identifier, password)
            result = generate_synthetic_foundation(
                manager=manager, request=request, demo_password=demo_password,
                seed=options["seed"],
                history_days=options["history_days"],
                reference_date=options["reference_date"],
            )
            from core.services.holiday_import import HolidayImportError
            try:
                holiday_result = import_initial_holidays_after_operation_registration(request)
                holiday_status = (
                    f"成功（対象年={holiday_result['years']}年、追加={holiday_result['changes']['追加']}件）"
                    if holiday_result["years"] else "対象年未公開のため未確認"
                )
            except HolidayImportError as exc:
                holiday_status = f"取得失敗（No.38は維持。手動再取得が必要：{exc}）"
        finally:
            del password, demo_password, demo_password_confirmation
        self.stdout.write(self.style.SUCCESS("架空施設の基礎データを生成しました。"))
        self.stdout.write(f"公式祝日CSV初回取得: {holiday_status}")
        self.stdout.write(
            f"利用者={result.facility_users}, 家族・本人={result.family_accounts}, "
            f"職員={result.staff_accounts}, No.37={result.weekly_plan_versions}, "
            f"基準日={result.generated_date}, 履歴開始日={result.historical_start_date}, seed={result.seed}"
        )

    def _save_baseline(self, options):
        if not options["media_root"]:
            raise CommandError("--media-root を指定してください。")
        if not options["operator_login_id"]:
            raise CommandError("基準データ保存には --operator-login-id が必要です。")
        password = getpass.getpass("施設管理者パスワード: ")
        try:
            _authenticated_operator(options["operator_login_id"].strip(), password)
            manifest = create_baseline_package(
                destination=Path(options["save_baseline"]),
                media_root=Path(options["media_root"]), seed=options["seed"],
                reference_date=options["reference_date"],
                demo_credentials=options["demo_credentials"],
            )
        finally:
            del password
        self.stdout.write(self.style.SUCCESS(
            f"基準データパッケージを新規保存しました（形式={manifest['format_version']}）。"
        ))

    def _generate_daily(self, options):
        if not options["operator_login_id"].strip():
            raise CommandError("日別データ生成には --operator-login-id（施設管理者）が必要です。")
        manager_password = getpass.getpass("施設管理者パスワード: ")
        demo_password = getpass.getpass("生成用職員のデモパスワード: ")
        try:
            _authenticated_operator(options["operator_login_id"].strip(), manager_password)
            recorder = SystemUser.objects.filter(
                account_type=SystemUser.AccountType.STAFF,
                permission_role__role_name=ROLE_GENERAL,
                account_status=SystemUser.AccountStatus.ENABLED,
                credential_status=SystemUser.CredentialStatus.REGULAR,
            ).order_by("pk").first()
            if recorder is None:
                raise CommandError("通常認証可能な生成用一般職員がいません。")
            recorder, recorder_request = _authenticated_synthetic_recorder(
                recorder.login_identifier, demo_password,
            )
            reviewer = SystemUser.objects.filter(
                account_type=SystemUser.AccountType.STAFF,
                permission_role__role_name=ROLE_REVIEWER,
                account_status=SystemUser.AccountStatus.ENABLED,
                credential_status=SystemUser.CredentialStatus.REGULAR,
            ).order_by("pk").first()
            if reviewer is None:
                raise CommandError("通常認証可能な確認担当職員がいません。")
            _reviewer, reviewer_request = _authenticated_synthetic_recorder(
                reviewer.login_identifier, demo_password,
            )
            result = generate_synthetic_daily_records(
                manager=recorder, request=recorder_request, seed=options["seed"],
                history_days=options["history_days"],
                reference_date=options["reference_date"],
                confirmation_request=reviewer_request,
            )
        finally:
            del manager_password, demo_password
        self.stdout.write(self.style.SUCCESS("営業状態と利用状態を確認できる日だけ、架空記録を生成しました。"))
        self.stdout.write(
            f"対象日={','.join(result.eligible_dates)} / 除外日数={len(result.excluded_past_dates)} / "
            f"健康測定={result.health_measurements} / 食事メニュー={result.meal_menus} / "
            f"食事記録={result.meal_records} / 活動予定={result.activity_plans} / 活動記録={result.activity_records} / "
            f"写真={result.photos} / 下書き連絡帳={result.notebooks} / "
            f"水分記録={result.water_records} / 確認済み気づき={result.confirmed_insights} / "
            f"未生成理由={'; '.join(result.not_generated)}"
        )

    def _restore_baseline(self, options):
        if not options["restore_media_root"]:
            raise CommandError("--restore-media-root を指定してください。")
        manifest = restore_baseline_package(
            package_path=Path(options["restore_baseline"]),
            media_destination=Path(options["restore_media_root"]),
        )
        self.stdout.write(self.style.SUCCESS(
            f"新規隔離DBへの復元を実行しました（基準日={manifest['baseline_date']}）。"
        ))
