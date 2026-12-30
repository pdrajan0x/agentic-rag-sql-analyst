from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.commerce.demo.profiles import IST, PROFILES
from apps.commerce.demo.service import SeedError, seed_profile


class Command(BaseCommand):
    help = "Populate dedicated synthetic workspaces with a reproducible commerce dataset."

    def add_arguments(self, parser):
        parser.add_argument("--profile", choices=PROFILES, default="tiny")
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--admin", help="Grant an existing active user admin in newly assigned demo memberships.")

    def handle(self, *args, **options):
        username = options["admin"]
        admin = None
        if username:
            admin = get_user_model().objects.filter(username=username, is_active=True).first()
            if admin is None:
                raise CommandError("The requested admin user is unavailable.")
        try:
            datasets, created = seed_profile(options["profile"], options["seed"], admin=admin)
        except SeedError as error:
            raise CommandError(str(error)) from error

        for dataset in datasets:
            status = "Created" if created else "Already seeded"
            rows = sum(dataset.counts.values())
            self.stdout.write(
                f"{status}: {dataset.workspace.slug}, {rows:,} rows, "
                f"generator {dataset.generator_version}, snapshot {dataset.snapshot.astimezone(IST).isoformat()}"
            )
