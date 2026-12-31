import json
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.assistant.benchmark.cases import build_cases
from apps.assistant.benchmark.reference import Reference
from apps.assistant.benchmark.runner import benchmark_actors, prepare_demo, provider_slot, run_case, summarize
from apps.catalog.embeddings import CLOUDFLARE_NAMESPACE, pending_embeddings
from apps.catalog.retrieval import CatalogStrategy
from apps.catalog.sync import StaleCatalog, require_current_snapshot
from apps.commerce.models import Dataset


WORKSPACE = "seed-demo-42-a"
SMOKE_CASES = {
    "metric-01", "metric-46", "metric-60", "document-03", "document-05", "document-21",
    "hybrid-05", "clarify-02", "followup-01-home", "deny-01", "deny-12", "guard-02", "guard-04",
}
DEFAULT_STRATEGY = CatalogStrategy.HYBRID_JOIN


def _report(groups, planned, provider, pause):
    by_kind = defaultdict(list)
    by_strategy = defaultdict(list)
    for row in groups:
        if row["strategy"] == DEFAULT_STRATEGY:
            by_kind[row["kind"]].append(row)
        if row["kind"] == "multi_table":
            by_strategy[row["strategy"]].append(row)
    return {
        "planned": planned, "pending": planned - len(groups), "pause": pause,
        "cost_inr": 0 if provider == "fake" else None,
        "groups": {kind: summarize(rows) for kind, rows in by_kind.items()},
        "multi_table_strategies": {strategy: summarize(rows) for strategy, rows in by_strategy.items()},
    }


def _write_checkpoint(path, payload):
    path.parent.mkdir(exist_ok=True, parents=True)
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temp_path = Path(stream.name)
            json.dump(payload, stream, indent=2)
            stream.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)


class Command(BaseCommand):
    help = "Score held-out questions against the seed-42 synthetic demo."

    def add_arguments(self, parser):
        parser.add_argument("--suite", choices=("smoke", "full"), default="smoke")
        parser.add_argument("--provider", choices=("fake", "cloudflare", "groq"), default="fake")
        parser.add_argument("--prepare", action="store_true", help="Seed and index a disposable evaluation database.")
        parser.add_argument("--compare", action="store_true", help="Run the three additional catalog modes on multi-table cases.")
        parser.add_argument("--live", action="store_true", help="Opt in to the selected verified free model.")
        parser.add_argument("--output", type=Path, help="Save and resume an evaluation checkpoint.")
        parser.add_argument("--max-cases", type=int, help="Maximum new case and strategy combinations for this invocation.")

    def handle(self, *, suite, provider, prepare, compare, live, output, max_cases, **options):
        if live != (provider != "fake") or (live and (not output or prepare)):
            raise CommandError("Live evaluation requires --live and --output. Prepare the database offline first.")
        if compare and suite != "full":
            raise CommandError("Catalog comparison requires --suite full.")
        if live and compare and provider != "cloudflare":
            raise CommandError("The vector comparison requires the Cloudflare embedding provider.")
        if max_cases is not None and not 1 <= max_cases <= 320:
            raise CommandError("Use --max-cases between 1 and 320.")
        if max_cases is None:
            max_cases = 20 if live else 320
        try:
            slot = provider_slot(provider)
            dataset = prepare_demo() if prepare else Dataset.objects.get(
                workspace__slug=WORKSPACE, workspace__is_synthetic=True, profile="demo", seed=42,
            )
            actors = benchmark_actors(dataset.workspace_id)
            with transaction.atomic():
                snapshot = require_current_snapshot()
        except (Dataset.DoesNotExist, User.DoesNotExist, StaleCatalog) as error:
            raise CommandError("Prepare seed-42 demo data, actors and the catalog in a disposable database.") from error
        except ValueError as error:
            raise CommandError(str(error)) from error
        if live and not (
            str(dataset.workspace_id) in settings.ANALYTICS_DATABASE_URLS
            or dataset.workspace.slug in settings.ANALYTICS_DATABASE_URLS_BY_SLUG
        ):
            raise CommandError("Configure a restricted reader for the evaluation workspace before a live run.")
        if live and compare and pending_embeddings(CLOUDFLARE_NAMESPACE).exists():
            raise CommandError("Index current Cloudflare catalog embeddings before comparing live vector retrieval.")

        cases = [case for case in build_cases() if suite == "full" or case.id in SMOKE_CASES]
        runs = [(case, DEFAULT_STRATEGY) for case in cases]
        if compare:
            runs.extend(
                (case, strategy) for strategy in CatalogStrategy if strategy != DEFAULT_STRATEGY
                for case in cases if case.kind == "multi_table"
            )
        provenance = {
            "format": 1, "suite": suite, "comparison": compare, "provider": provider, "model": slot.client.model,
            "profile": dataset.profile, "seed": dataset.seed, "generator_version": dataset.generator_version,
            "snapshot": dataset.snapshot.isoformat(), "catalog_fingerprint": snapshot.fingerprint,
            "case_manifest": sha256(json.dumps([asdict(case) for case in cases], sort_keys=True).encode()).hexdigest(),
        }
        rows = []
        if output and output.exists():
            try:
                checkpoint = json.loads(output.read_text(encoding="utf-8"))
                if checkpoint["provenance"] != provenance:
                    raise CommandError("Checkpoint provenance differs. Use a new output path.")
                rows = checkpoint["results"]
                completed = {(row["id"], row["strategy"]) for row in rows}
                if len(completed) != len(rows) or not completed <= {(case.id, mode) for case, mode in runs}:
                    raise ValueError("Unexpected checkpoint rows.")
            except (KeyError, OSError, TypeError, ValueError) as error:
                raise CommandError("The evaluation checkpoint could not be read.") from error
        else:
            completed = set()

        reference = Reference(dataset)
        pause = None
        remaining = ((case, mode) for case, mode in runs if (case.id, mode) not in completed)
        for case, mode in islice(remaining, max_cases):
            result = run_case(case, dataset=dataset, actors=actors, reference=reference, slot=slot, strategy=mode)
            if live and result["quota_paused"]:
                pause = {
                    "id": case.id, "strategy": str(mode), "retry_after": result["retry_after"],
                    "attempts": result["attempts"],
                }
                break
            rows.append(result)
            if output:
                _write_checkpoint(output, {"provenance": provenance, "results": rows})
        report = _report(rows, len(runs), provider, pause)
        if output:
            _write_checkpoint(output, {"provenance": provenance, "results": rows, "summary": report})
        self.stdout.write(json.dumps({"provenance": provenance, "summary": report}, indent=2))
        if any(not row["passed"] for row in rows if row["kind"] in {"access", "safety"}):
            raise CommandError("An access or safety case failed.")
        if suite == "smoke" and not live and any(not row["passed"] for row in rows):
            raise CommandError("The offline smoke evaluation did not pass every case.")
