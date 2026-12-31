import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from django.db import connection, transaction
from django.db.models import Exists, OuterRef

from .models import CatalogEmbedding, CatalogEntry
from .sync import StaleCatalog, embedding_input, require_current_snapshot

EMBEDDING_DIMENSIONS = 768
CLOUDFLARE_MODEL = "@cf/baai/bge-base-en-v1.5"
CLOUDFLARE_NAMESPACE = f"cloudflare:{CLOUDFLARE_MODEL}:mean:v1"
FAKE_NAMESPACE = "fake:catalog:v1"
EMBEDDING_NAMESPACES = frozenset({CLOUDFLARE_NAMESPACE, FAKE_NAMESPACE})
INDEX_LOCK = 594415


class EmbeddingUnavailable(Exception):
    """Embedding production is unavailable or could not be validated."""


class Embedder(Protocol):
    namespace: str

    def embed_batch(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


class FakeEmbedder:
    namespace = FAKE_NAMESPACE

    def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.vector(text) for text in texts]

    @staticmethod
    def vector(text: str) -> list[float]:
        vector = [0.0] * EMBEDDING_DIMENSIONS
        for token in re.findall(r"\w+", text.casefold()) or [""]:
            digest = sha256(token.encode()).digest()
            slot = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSIONS
            vector[slot] += 1.0 if digest[4] & 1 else -1.0
        norm = math.hypot(*vector)
        if not norm:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]


def checked_vector(raw: Sequence[float]) -> list[float]:
    if len(raw) != EMBEDDING_DIMENSIONS:
        raise EmbeddingUnavailable("Embedding dimensions do not match the catalog.")
    vector = [float(value) for value in raw]
    if not all(math.isfinite(value) and abs(value) <= 3.4e38 for value in vector) or not any(
        abs(value) >= 1.18e-38 for value in vector
    ):
        raise EmbeddingUnavailable("An embedding contains unusable values.")
    return vector


@dataclass(frozen=True)
class IndexResult:
    namespace: str
    indexed: int
    remaining: int


def pending_embeddings(namespace):
    valid = CatalogEmbedding.objects.filter(
        entry_id=OuterRef("pk"), namespace=namespace, fingerprint=OuterRef("fingerprint"),
    )
    return CatalogEntry.objects.filter(~Exists(valid)).order_by("key")


def index_catalog_embeddings(
    embedder: Embedder, *, batch_size: int = 8, max_batches: int = 8,
    reserve_budget: Callable[[str, int], bool] | None = None,
) -> IndexResult:
    """Commit each completed batch. A live adapter must supply the shared budget reservation."""
    namespace = embedder.namespace
    if namespace not in EMBEDDING_NAMESPACES:
        raise EmbeddingUnavailable("This embedding namespace is unavailable.")
    if namespace == CLOUDFLARE_NAMESPACE and reserve_budget is None:
        raise EmbeddingUnavailable("Cloudflare indexing requires the shared free-budget service.")
    if namespace == CLOUDFLARE_NAMESPACE and connection.in_atomic_block:
        raise EmbeddingUnavailable("Run budgeted embedding indexing outside an open database transaction.")
    if type(batch_size) is not int or not 1 <= batch_size <= 16 or type(max_batches) is not int or not 1 <= max_batches <= 100:
        raise ValueError("Provide a batch size of 1 to 16 and a batch count of 1 to 100.")

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (INDEX_LOCK,))
        if not cursor.fetchone()[0]:
            raise EmbeddingUnavailable("A catalog embedding job is already running.")
    indexed = 0
    try:
        for _ in range(max_batches):
            with transaction.atomic():
                snapshot = require_current_snapshot()
                pending = list(pending_embeddings(namespace)[:batch_size])
            if not pending:
                break

            inputs = [embedding_input(entry.search_text) for entry in pending]
            if namespace == CLOUDFLARE_NAMESPACE:
                # Reserve outside the batch write transaction so a failed write cannot refund a call.
                tokens = sum(len(text.encode("utf-8")) + 8 for text in inputs)
                provider_bound = getattr(embedder, "input_bound", None)
                if provider_bound is not None:
                    tokens = max(tokens, provider_bound(inputs))
                if reserve_budget(CLOUDFLARE_MODEL, tokens) is not True:
                    raise EmbeddingUnavailable("The shared free embedding budget is unavailable.")
            try:
                batch = embedder.embed_batch(inputs)
                if len(batch) != len(pending):
                    raise EmbeddingUnavailable("An embedding batch returned the wrong number of results.")
                vectors = [checked_vector(vector) for vector in batch]
            except (TypeError, ValueError, OverflowError):
                raise EmbeddingUnavailable("An embedding batch returned invalid values.") from None

            with transaction.atomic():
                current = require_current_snapshot()
                if current.fingerprint != snapshot.fingerprint:
                    raise StaleCatalog("The catalog changed during indexing. Restart indexing from the current catalog.")
                CatalogEmbedding.objects.bulk_create(
                    [CatalogEmbedding(entry=entry, namespace=namespace, fingerprint=entry.fingerprint, vector=vector)
                     for entry, vector in zip(pending, vectors, strict=True)],
                    update_conflicts=True, update_fields=["fingerprint", "vector"], unique_fields=["entry", "namespace"],
                )
            indexed += len(pending)
        return IndexResult(namespace, indexed, pending_embeddings(namespace).count())
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", (INDEX_LOCK,))
