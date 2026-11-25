"""Explicit, one-time, isolated No.26 AI draft verification command."""

from datetime import date
from pathlib import Path
import os
from types import SimpleNamespace

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from core.models import FacilityUser, SystemUser
from core.services.notebook_ai import NotebookAIGenerationError, generate_notebook_draft_once
from core.services.staff_permissions import has_staff_permission


APPROVED_TEST_DATABASE = "project_a_synthetic_notebook_ai_test_20261124_r1"
STEP_F_DB = "project_a_synthetic_notebook_ai_test_20261125_r2"
STEP_F_PHOTOS = Path(r"C:\Project A Data\synthetic-work\notebook-ai-test-20261125-r2")
PROTECTED_DATABASES = {
    "project_a_dev", "project_a_demo", "project_a_synthetic_baseline_20261120",
    "project_a_synthetic_baseline_20261120_r2", "project_a_synthetic_restoretest_20261120_r1",
}


class Command(BaseCommand):
    help = "Generate one private notebook AI draft under the separately approved one-shot gate."

    def add_arguments(self, parser):
        parser.add_argument("--step-f", action="store_true")
        parser.add_argument("--execute", action="store_true")
        parser.add_argument("--confirm", action="store_true")
        parser.add_argument("--approval-id")
        parser.add_argument("--approved-project-id")
        parser.add_argument("--actor-id", type=int)
        parser.add_argument("--facility-user-id", type=int)
        parser.add_argument("--target-date")
        parser.add_argument("--platform-mtd-usd")
        parser.add_argument("--usage-checked-at")
        parser.add_argument("--hard-limit-verified", action="store_true")
        parser.add_argument("--model-access-verified", action="store_true")

    def handle(self, *args, **options):
        if not options["execute"] or not options["confirm"]:
            raise CommandError("--execute と --confirm の両方が必要です。")
        db_name = str(settings.DATABASES["default"].get("NAME", ""))
        step_f = options.get("step_f", False)
        expected_db = STEP_F_DB if step_f else APPROVED_TEST_DATABASE
        if db_name in PROTECTED_DATABASES or db_name != expected_db:
            raise CommandError("接続先は承認済みの専用テストDBではありません。送信しません。")
        if step_f and (os.environ.get("PROJECT_A_DB_NAME") != expected_db
                       or not os.environ.get("PROJECT_A_PRIVATE_PHOTO_ROOT")
                       or Path(os.environ["PROJECT_A_PRIVATE_PHOTO_ROOT"]).resolve() != STEP_F_PHOTOS.resolve()
                       or Path(settings.PROJECT_A_PRIVATE_PHOTO_ROOT).resolve() != STEP_F_PHOTOS.resolve()
                       or not STEP_F_PHOTOS.is_dir()):
            raise CommandError("STEP FのDB・写真領域を確認できません。")
        if connection.vendor != "postgresql":
            raise CommandError("PostgreSQL以外の接続先では実行できません。")
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_database()")
                current_db = cursor.fetchone()[0]
        except Exception:
            raise CommandError("現在の接続先DBを確認できません。") from None
        if current_db != db_name:
            raise CommandError("Django設定と実接続DBが一致しません。")

        approved_project_id = options["approved_project_id"]
        if (not approved_project_id or not settings.OPENAI_API_KEY
                or approved_project_id != __import__("os").environ.get("OPENAI_PROJECT_ID")):
            raise CommandError("API認証設定と承認済みProject IDを照合できません。")
        try:
            actor = SystemUser.objects.get(pk=options["actor_id"])
            target = FacilityUser.objects.get(pk=options["facility_user_id"])
            target_date = date.fromisoformat(options["target_date"])
        except (SystemUser.DoesNotExist, FacilityUser.DoesNotExist, TypeError, ValueError):
            raise CommandError("職員・架空利用者・対象日を確認できません。") from None
        if step_f and (actor.pk != 2 or target.pk != 6 or target_date != date(2026, 11, 25)):
            raise CommandError("STEP Fの承認済み対象と一致しません。")
        if not step_f and (target_date < date(2026, 11, 7) or target_date > date(2026, 11, 20)):
            raise CommandError("対象日は承認済みデモ期間外です。")
        request = SimpleNamespace(user=actor)
        if not has_staff_permission(request, "NOTEBOOK_MANAGE", "create"):
            raise CommandError("指定職員に連絡帳作成権限がありません。")

        context = {
            "step_f": step_f,
            "approval_id": options["approval_id"],
            "approved_project_id": approved_project_id,
            "project_id_match": True,
            "actor_id": actor.pk,
            "facility_user_id": target.pk,
            "target_date": target_date.isoformat(),
            "platform_mtd_usd": options["platform_mtd_usd"],
            "usage_checked_at": options["usage_checked_at"],
            "hard_limit_verified": options["hard_limit_verified"],
            "model_access_verified": options["model_access_verified"],
            "model": "gpt-6-luna",
        }
        try:
            notebook = generate_notebook_draft_once(
                request, facility_user_id=target.pk, target_date=target_date, context=context,
            )
        except NotebookAIGenerationError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(self.style.SUCCESS(f"Private AI draft created for notebook record {notebook.pk}.") )
