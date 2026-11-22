"""Protect the standard Django test command from runner replacement."""

from django.core.management import CommandError
from django.core.management.commands.test import Command as DjangoTestCommand


class Command(DjangoTestCommand):
    test_runner = "core.safe_test_runner.SafeDiscoverRunner"

    def handle(self, *test_labels, **options):
        if options.get("testrunner") is not None:
            raise CommandError("--testrunnerによる安全ランナーの差し替えは禁止されています。")
        return super().handle(*test_labels, **options)
