import json
from datetime import date
from hashlib import sha256

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.assistant.runtime import verified_account


class Command(BaseCommand):
    help = "Print the Cloudflare verification JSON after an operator reviews the Workers Free account."

    def add_arguments(self, parser):
        parser.add_argument("--verified-on", type=date.fromisoformat, required=True, help="UTC date of the dashboard review.")

    def handle(self, *, verified_on, **options):
        account = settings.CLOUDFLARE_ACCOUNT_ID
        token = settings.CLOUDFLARE_API_TOKEN
        if not account or not token:
            raise CommandError("Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in your local environment first.")
        record = {
            "account": account,
            "plan": "workers-free",
            "verified_on": verified_on.isoformat(),
            "credential_sha256": sha256(token.encode()).hexdigest(),
        }
        if verified_account(record, provider="cloudflare", account=account, credential=token) is None:
            raise CommandError("Provide a valid account ID and a dashboard review date within the last seven UTC days.")
        self.stdout.write(json.dumps({"cloudflare": record}, separators=(",", ":")))
