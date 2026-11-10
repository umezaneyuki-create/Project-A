from django.core.management.base import BaseCommand, CommandError

from core.services.visit_schedule import log_recheck_failure, recheck_target_day


class Command(BaseCommand):
    help = "Recheck No.9 visit changes for the current Asia/Tokyo date only."

    def handle(self, *args, **options):
        try:
            changed = recheck_target_day()
        except Exception as exc:
            try:
                log_recheck_failure(exc)
            except Exception:
                pass
            raise CommandError("当日分の来所予定再判定に失敗しました。No.30を確認し、当日中に再実行してください。") from exc
        self.stdout.write(self.style.SUCCESS(f"当日分の再判定が完了しました。自動無効化: {changed}件"))
