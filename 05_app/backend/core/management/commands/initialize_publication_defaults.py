"""Explicitly register the two newly approved No.32 publication defaults."""

from django.core.management.base import BaseCommand, CommandError

from core.services.record_publication_defaults import (
    PublicationDefaultsError,
    initialize_missing_publication_defaults,
)


class Command(BaseCommand):
    help = "Explicitly initialize the two approved No.32 daytime-record publication defaults."

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Confirm creation of missing approved defaults in the configured PostgreSQL database.",
        )

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError("明示的な初期登録には --confirm が必要です。")
        try:
            result = initialize_missing_publication_defaults()
        except PublicationDefaultsError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"No.32公開初期値の確認完了：新規登録={result['created']}件、登録済み維持={result['existing']}件"
        ))
