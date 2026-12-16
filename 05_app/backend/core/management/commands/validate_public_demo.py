from django.core.management.base import BaseCommand
from core.public_demo.commands import execute


class Command(BaseCommand):
    requires_system_checks = []

    def handle(self, **options):
        return execute("validate")
