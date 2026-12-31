from collections.abc import Sequence
from dataclasses import dataclass

from django.db import transaction
from django.utils.timezone import localdate

from apps.accounts.models import Membership
from apps.accounts.permissions import Capability, require_capability

from .embeddings import EMBEDDING_NAMESPACES, EmbeddingUnavailable, checked_vector
from .glossary import METRICS, GlossaryMetric, ReviewedExample, reviewed_examples
from .retrieval import CatalogContext, CatalogStrategy, retrieve_ranked_context
from .sync import require_current_snapshot


@dataclass(frozen=True)
class QuestionContext:
    schema_fingerprint: str
    embedding_namespace: str | None
    catalog: CatalogContext
    metrics: tuple[GlossaryMetric, ...]
    examples: tuple[ReviewedExample, ...]


@transaction.atomic
def search_catalog(
    *, user_id: int, workspace_id: int, question: str, namespace: str | None = None,
    query_vector: Sequence[float] | None = None, seeds: Sequence[str] = (), executable_only: bool = False,
    strategy: CatalogStrategy = CatalogStrategy.HYBRID_JOIN,
) -> QuestionContext:
    membership = Membership.objects.filter(user_id=user_id, workspace_id=workspace_id).first()
    require_capability(membership, Capability.ASK)
    snapshot = require_current_snapshot()
    vector = None
    if namespace in EMBEDDING_NAMESPACES and query_vector is not None:
        try:
            vector = checked_vector(query_vector)
        except (EmbeddingUnavailable, TypeError, ValueError, OverflowError):
            pass
    ranked = retrieve_ranked_context(
        question, namespace=namespace if vector is not None else None, query_vector=vector,
        seeds=seeds, executable_only=executable_only, strategy=strategy,
    )
    keys = {entry.key for entry in ranked.entries}
    effective_on = localdate()
    metrics = tuple(metric for metric in METRICS if metric.effective_from <= effective_on and keys.intersection(metric.entry_keys))
    examples = tuple(example for example in reviewed_examples(snapshot, effective_on=effective_on) if keys.issuperset(example.entry_keys))
    return QuestionContext(
        snapshot.fingerprint, namespace if vector is not None and ranked.mode in {"hybrid", "vector"} else None,
        ranked, metrics, examples,
    )
