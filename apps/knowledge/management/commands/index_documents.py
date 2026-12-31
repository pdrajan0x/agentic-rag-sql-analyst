from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Workspace
from apps.assistant.runtime import cloudflare_catalog_embedder
from apps.catalog.embeddings import EmbeddingUnavailable
from apps.knowledge.ingestion import FakePolicyEmbedder, PolicyIngestionError, index_policy_embeddings, ingest_demo_policies


class Command(BaseCommand):
    help = "Import synthetic policy documents and optionally index their passage embeddings."

    def add_arguments(self, parser):
        parser.add_argument("--workspace", required=True, help="Slug of the seeded synthetic workspace.")
        parser.add_argument("--provider", choices=("keyword", "fake", "cloudflare"), default="keyword")
        parser.add_argument("--batch-size", type=int, default=8)
        parser.add_argument("--max-batches", type=int, default=16)

    def handle(self, *, workspace, provider, batch_size, max_batches, **options):
        if not 1 <= batch_size <= 16 or not 1 <= max_batches <= 100:
            raise CommandError("Use --batch-size 1 to 16 and --max-batches 1 to 100.")
        workspace_id = Workspace.objects.filter(slug=workspace).values_list("pk", flat=True).first()
        if workspace_id is None:
            raise CommandError("The selected workspace is unavailable.")
        try:
            summary = ingest_demo_policies(workspace_id=workspace_id)
            self.stdout.write(
                f"{summary.documents} policy documents, {summary.passages} passages in {workspace}. "
                f"Updated {summary.changed_documents} documents and {summary.changed_passages} passages, "
                f"removed {summary.removed_passages} passages."
            )
            if provider != "keyword":
                embedder = FakePolicyEmbedder() if provider == "fake" else cloudflare_catalog_embedder()
                result = index_policy_embeddings(
                    embedder, workspace_id=workspace_id, batch_size=batch_size, max_batches=max_batches,
                    reserve_budget=embedder.reserve_budget if provider == "cloudflare" else None,
                )
                self.stdout.write(f"{result.namespace} indexed {result.indexed}, {result.remaining} remaining.")
        except (EmbeddingUnavailable, PolicyIngestionError) as error:
            raise CommandError(str(error)) from None
