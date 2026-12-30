from django.core.management.base import BaseCommand, CommandError

from apps.commerce.demo.profiles import PROFILES
from apps.commerce.demo.service import SeedError
from apps.commerce.demo.verification import verify_profile


class Command(BaseCommand):
    help = "Verify seeded commerce counts, integrity, chronology and independent reference totals."

    def add_arguments(self, parser):
        parser.add_argument("--profile", choices=PROFILES, default="tiny")
        parser.add_argument("--seed", type=int, default=42)

    def handle(self, *args, **options):
        try:
            datasets = verify_profile(options["profile"], options["seed"])
        except SeedError as error:
            raise CommandError(str(error)) from error
        for dataset in datasets:
            self.stdout.write(self.style.SUCCESS(
                f"Verified {dataset.workspace.slug}: {sum(dataset.counts.values()):,} business rows"
            ))
