"""Run due No.26 automation once; schedule this command every minute."""

from django.core.management.base import BaseCommand, CommandError

from core.services.notebook_automation import run_due_automation


class Command(BaseCommand):
    help = "Run due No.26 AI-draft or publication automation (Asia/Tokyo)."

    def handle(self, *args, **options):
        try:
            result = run_due_automation()
        except Exception as exc:
            # Details can include database or provider information; keep console output generic.
            raise CommandError("連絡帳自動処理を安全に完了できませんでした。No.30の開始記録を確認してください。") from exc
        self.stdout.write(self.style.SUCCESS(
            "連絡帳自動処理確認完了："
            f"生成={result['generate']['reason'] if not result['generate'].get('started') else result['generate']['counts']}、"
            f"公開={result['publish']['reason'] if not result['publish'].get('started') else result['publish']['counts']}"
        ))
