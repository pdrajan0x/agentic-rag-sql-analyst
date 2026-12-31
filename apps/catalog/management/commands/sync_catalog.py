from django.core.management.base import BaseCommand, CommandError

from apps.assistant.runtime import cloudflare_catalog_embedder
from apps.catalog.embeddings import EmbeddingUnavailable, FakeEmbedder, index_catalog_embeddings
from apps.catalog.sync import StaleCatalog, sync_catalog


class Command(BaseCommand):
    help = "Sync approved metadata and optionally build catalog embeddings."

    def add_arguments(self, parser):
        parser.add_argument("--provider", choices=("keyword", "fake", "cloudflare"), default="keyword")
        parser.add_argument("--batch-size", type=int, default=8)
        parser.add_argument("--max-batches", type=int, default=8)

    def handle(self, *, provider, batch_size, max_batches, **options):
        if not 1 <= batch_size <= 16 or not 1 <= max_batches <= 100:
            raise CommandError("Use --batch-size 1 to 16 and --max-batches 1 to 100.")
        summary = sync_catalog()
        change = "updated" if summary.updated else "current"
        self.stdout.write(f"Catalog {change}, {summary.entries} entries, {summary.joins} joins ({summary.fingerprint}).")
        if provider != "keyword":
            try:
                embedder = FakeEmbedder() if provider == "fake" else cloudflare_catalog_embedder()
                result = index_catalog_embeddings(
                    embedder, batch_size=batch_size, max_batches=max_batches,
                    reserve_budget=embedder.reserve_budget if provider == "cloudflare" else None,
                )
            except (EmbeddingUnavailable, StaleCatalog) as exc:
                raise CommandError(str(exc)) from None
            self.stdout.write(f"{result.namespace} indexed {result.indexed}, {result.remaining} remaining.")
