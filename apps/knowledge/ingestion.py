import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef

from apps.accounts.models import Workspace
from apps.catalog.embeddings import (
    CLOUDFLARE_MODEL, CLOUDFLARE_NAMESPACE, Embedder, EmbeddingUnavailable, FakeEmbedder, IndexResult, checked_vector,
)
from apps.commerce.demo.policy_sources import PolicySource, policy_sources
from apps.commerce.models import Dataset

from .models import PolicyChunk, PolicyDocument, PolicyEmbedding

POLICY_FAKE_NAMESPACE = "fake:policy:v1"
POLICY_EMBEDDING_NAMESPACES = frozenset({POLICY_FAKE_NAMESPACE, CLOUDFLARE_NAMESPACE})
MAX_PASSAGE_BYTES = 480
DOCUMENT_METADATA = ("title", "area", "effective_from", "effective_to", "visibility")


class PolicyIngestionError(ValueError):
    pass


class FakePolicyEmbedder(FakeEmbedder):
    namespace = POLICY_FAKE_NAMESPACE


@dataclass(frozen=True)
class IngestResult:
    documents: int
    passages: int
    changed_documents: int
    changed_passages: int
    removed_passages: int


def _split_section(text):
    if not text.strip() or "\x00" in text:
        raise PolicyIngestionError("Policy sections require nonempty text without NUL characters.")
    encoded = text.encode("utf-8")
    start = 0
    while len(encoded) - start > MAX_PASSAGE_BYTES:
        prefix = encoded[start:start + MAX_PASSAGE_BYTES].decode("utf-8", errors="ignore")
        # Prefer a word boundary in the second half of the passage when one is available.
        boundary = max((match.end() for match in re.finditer(r"\s+", prefix)), default=0)
        passage = prefix[:boundary] if boundary > len(prefix) // 2 else prefix
        yield passage
        start += len(passage.encode("utf-8"))
    yield encoded[start:].decode("utf-8")


def _prepare_import(workspace_id, sources):
    documents = {}
    for source in sources:
        key = source.document_id, source.version
        metadata = {field: getattr(source, field) for field in DOCUMENT_METADATA}
        if key not in documents:
            document = PolicyDocument(workspace_id=workspace_id, document_id=key[0], version=key[1], **metadata)
            try:
                document.clean_fields(exclude={"workspace"})
            except ValidationError:
                raise PolicyIngestionError("Policy document metadata is invalid.") from None
            if (
                not document.document_id.strip() or not document.title.strip() or not document.area.strip()
                or not 1 <= document.version <= 32767
                or document.effective_to is not None and document.effective_to <= document.effective_from
            ):
                raise PolicyIngestionError("Policy document metadata is invalid.")
            documents[key] = (document, [])
        document, chunks = documents[key]
        if any(getattr(document, field) != value for field, value in metadata.items()):
            raise PolicyIngestionError("Sections of a policy version must share the same document metadata.")
        if not source.section.strip() or len(source.section) > 200 or "\x00" in source.section:
            raise PolicyIngestionError("A policy section heading must contain 1 to 200 characters.")
        for text in _split_section(source.text):
            chunks.append(PolicyChunk(
                section=source.section, position=len(chunks), text=text,
                content_hash=sha256(text.encode("utf-8")).hexdigest(),
                search_text="\n".join((document.document_id, document.title, document.area, source.section, text)),
            ))
    return documents


def _lock_workspace(workspace_id):
    workspace = Workspace.objects.select_for_update(no_key=True).filter(pk=workspace_id).first()
    if workspace is None:
        raise PolicyIngestionError("The selected workspace is unavailable.")
    return workspace


def _sync_passages(document, passages, *, metadata_changed):
    existing = {chunk.position: chunk for chunk in document.chunks.all()}
    created, updated, stale_vectors = [], [], []
    for passage in passages:
        current = existing.pop(passage.position, None)
        if current is None:
            passage.document_id = document.pk
            created.append(passage)
        elif metadata_changed or (current.section, current.text) != (passage.section, passage.text):
            if current.content_hash != passage.content_hash:
                stale_vectors.append(current.pk)
            current.section = passage.section
            current.text = passage.text
            current.content_hash = passage.content_hash
            current.search_text = passage.search_text
            current.revision += 1
            updated.append(current)
    if stale_vectors:
        PolicyEmbedding.objects.filter(chunk_id__in=stale_vectors).delete()
    if existing:
        PolicyChunk.objects.filter(pk__in=[chunk.pk for chunk in existing.values()]).delete()
    PolicyChunk.objects.bulk_create(created)
    PolicyChunk.objects.bulk_update(updated, ("section", "text", "content_hash", "search_text", "revision"))
    return len(created) + len(updated), len(existing)


@transaction.atomic
def _ingest(workspace_id, sources, *, synthetic):
    documents = _prepare_import(workspace_id, sources)
    workspace = _lock_workspace(workspace_id)
    if synthetic and (not workspace.is_synthetic or not Dataset.objects.filter(workspace=workspace).exists()):
        raise PolicyIngestionError("Choose a workspace with a synthetic Dataset.")
    existing = {
        (document.document_id, document.version): document
        for document in PolicyDocument.objects.filter(
            workspace=workspace, document_id__in={document_id for document_id, _version in documents},
        ).prefetch_related("chunks")
    }
    passages_total = changed_documents = changed_passages = removed_passages = 0
    for key, (incoming, passages) in documents.items():
        document = existing.get(key)
        metadata_changed = document is not None and any(
            getattr(document, field) != getattr(incoming, field) for field in DOCUMENT_METADATA
        )
        if document is None:
            document = incoming
            document.save(force_insert=True)
        elif metadata_changed:
            for field in DOCUMENT_METADATA:
                setattr(document, field, getattr(incoming, field))
            document.save(update_fields=DOCUMENT_METADATA)
        changed, removed = _sync_passages(document, passages, metadata_changed=metadata_changed)
        changed_documents += bool(changed or removed or metadata_changed)
        changed_passages += changed
        removed_passages += removed
        passages_total += len(passages)
    return IngestResult(len(documents), passages_total, changed_documents, changed_passages, removed_passages)


def ingest_policy_sources(*, workspace_id: int, sources: Iterable[PolicySource]) -> IngestResult:
    """Import complete policy versions from a trusted source. Preserve versions omitted from this import."""
    return _ingest(workspace_id, sources, synthetic=False)


def ingest_demo_policies(*, workspace_id: int) -> IngestResult:
    return _ingest(workspace_id, policy_sources(), synthetic=True)


def _pending_embeddings(workspace_id, namespace):
    current = PolicyEmbedding.objects.filter(
        chunk_id=OuterRef("pk"), namespace=namespace, content_hash=OuterRef("content_hash"),
    )
    return PolicyChunk.objects.filter(document__workspace_id=workspace_id).filter(~Exists(current)).order_by("pk")


def _embed_passages(embedder, pending, reserve_budget):
    texts = [chunk.text.strip() or "Whitespace" for chunk in pending]
    if embedder.namespace == CLOUDFLARE_NAMESPACE:
        tokens = sum(len(text.encode("utf-8")) + 8 for text in texts)
        provider_bound = getattr(embedder, "input_bound", None)
        if provider_bound is not None:
            tokens = max(tokens, provider_bound(texts))
        if reserve_budget(CLOUDFLARE_MODEL, tokens) is not True:
            raise EmbeddingUnavailable("The shared free embedding budget is unavailable.")
    try:
        batch = embedder.embed_batch(texts)
        if len(batch) != len(pending):
            raise EmbeddingUnavailable("An embedding batch returned the wrong number of results.")
        return [checked_vector(vector) for vector in batch]
    except (TypeError, ValueError, OverflowError):
        raise EmbeddingUnavailable("An embedding batch returned invalid values.") from None


@transaction.atomic
def _write_embeddings(workspace_id, namespace, pending, vectors):
    _lock_workspace(workspace_id)
    hashes = dict(PolicyChunk.objects.filter(
        document__workspace_id=workspace_id, pk__in=[chunk.pk for chunk in pending],
    ).values_list("pk", "content_hash"))
    embeddings = [
        PolicyEmbedding(chunk=chunk, namespace=namespace, content_hash=chunk.content_hash, vector=vector)
        for chunk, vector in zip(pending, vectors, strict=True)
        if hashes.get(chunk.pk) == chunk.content_hash
    ]
    PolicyEmbedding.objects.bulk_create(
        embeddings, update_conflicts=True, update_fields=("content_hash", "vector"), unique_fields=("chunk", "namespace"),
    )
    return len(embeddings)


def index_policy_embeddings(
    embedder: Embedder, *, workspace_id: int, batch_size: int = 8, max_batches: int = 16,
    reserve_budget: Callable[[str, int], bool] | None = None,
) -> IndexResult:
    """Commit each completed workspace batch and resume from missing or stale vectors."""
    namespace = embedder.namespace
    if namespace not in POLICY_EMBEDDING_NAMESPACES:
        raise EmbeddingUnavailable("This policy embedding namespace is unavailable.")
    if namespace == CLOUDFLARE_NAMESPACE and (reserve_budget is None or connection.in_atomic_block):
        raise EmbeddingUnavailable("Use the shared free-budget service outside an open transaction for Cloudflare indexing.")
    if type(batch_size) is not int or not 1 <= batch_size <= 16 or type(max_batches) is not int or not 1 <= max_batches <= 100:
        raise ValueError("Provide a batch size of 1 to 16 and a batch count of 1 to 100.")
    if not Workspace.objects.filter(pk=workspace_id).exists():
        raise PolicyIngestionError("The selected workspace is unavailable.")

    lock_key = f"policy-embeddings:{workspace_id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (lock_key,))
        if not cursor.fetchone()[0]:
            raise EmbeddingUnavailable("A policy embedding job is already running for this workspace.")
    indexed = 0
    try:
        for _ in range(max_batches):
            pending = list(_pending_embeddings(workspace_id, namespace)[:batch_size])
            if not pending:
                break
            vectors = _embed_passages(embedder, pending, reserve_budget)
            indexed += _write_embeddings(workspace_id, namespace, pending, vectors)
        return IndexResult(namespace, indexed, _pending_embeddings(workspace_id, namespace).count())
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (lock_key,))
