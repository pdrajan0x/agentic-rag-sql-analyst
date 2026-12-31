import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.db.models import F, Q, QuerySet, Value
from pgvector.django import CosineDistance

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, allows, require_capability
from apps.catalog.embeddings import EmbeddingUnavailable, checked_vector

from .ingestion import POLICY_EMBEDDING_NAMESPACES
from .models import PolicyChunk, PolicyDocument, PolicyEmbedding

MAX_RESULTS = 12
MAX_CANDIDATES = 36
MAX_TERMS = 24
MAX_COSINE_DISTANCE = 0.65
RRF_CONSTANT = 60
SEARCH_CONFIG = "english"
WORDS = re.compile(r"[^\W_]+")


class PolicyPassageUnavailable(LookupError):
    """The passage is missing, unavailable for the event or outside the current scope."""


@dataclass(frozen=True)
class PolicyCitation:
    passage_id: int
    content_hash: str
    source_revision: int
    document_id: str
    version: int
    title: str
    area: str
    section: str
    position: int
    text: str
    effective_from: date
    effective_to: date | None
    visibility: str


@dataclass(frozen=True)
class PolicyVersionConflict:
    document_id: str
    versions: tuple[int, ...]


@dataclass(frozen=True)
class PolicySearchResult:
    citations: tuple[PolicyCitation, ...]
    mode: Literal["hybrid", "keyword_only"]
    event_on: date
    conflicts: tuple[PolicyVersionConflict, ...]


def citation_for_chunk(chunk: PolicyChunk) -> PolicyCitation:
    """Describe an already authorized passage for display as quoted evidence."""
    document = chunk.document
    return PolicyCitation(
        passage_id=chunk.pk, content_hash=chunk.content_hash, source_revision=chunk.revision, document_id=document.document_id,
        version=document.version, title=document.title, area=document.area, section=chunk.section,
        position=chunk.position, text=chunk.text, effective_from=document.effective_from,
        effective_to=document.effective_to, visibility=document.visibility,
    )


def effective_documents(
    *, workspace_id: int, membership: Membership, event_on: date | None,
) -> QuerySet[PolicyDocument]:
    """Limit documents to a verified member's workspace, role and relevant event."""
    require_capability(membership, Capability.READ_REPORTS)
    if membership.workspace_id != workspace_id:
        raise PermissionDenied
    visibility = [PolicyDocument.Visibility.WORKSPACE]
    if allows(membership, Capability.MANAGE_WORKSPACE):
        visibility.append(PolicyDocument.Visibility.ADMIN)
    documents = PolicyDocument.objects.filter(workspace_id=workspace_id, visibility__in=visibility)
    if event_on is not None:
        documents = documents.filter(effective_from__lte=event_on).filter(
            Q(effective_to__isnull=True) | Q(effective_to__gt=event_on),
        )
    return documents


def version_conflicts(
    documents: QuerySet[PolicyDocument], document_ids: Sequence[str],
) -> dict[str, tuple[int, ...]]:
    """Find overlapping versions among visible documents already scoped to an event."""
    versions_by_id = defaultdict(list)
    rows = documents.filter(document_id__in=document_ids).order_by("document_id", "version")
    for document_id, version in rows.values_list("document_id", "version"):
        versions_by_id[document_id].append(version)
    return {key: tuple(versions) for key, versions in versions_by_id.items() if len(versions) > 1}


def _policy_membership(user_id, workspace_id):
    # Hold the same lock as policy edits and membership changes across ranking and citation lookup.
    Workspace.objects.select_for_update(no_key=True).filter(pk=workspace_id).first()
    membership = Membership.objects.filter(
        user_id=user_id, workspace_id=workspace_id, user__is_active=True,
    ).first()
    require_capability(membership, Capability.READ_REPORTS)
    return membership


def _scope_chunks(documents, document_id, area):
    if document_id:
        documents = documents.filter(document_id__iexact=document_id)
    if area:
        documents = documents.filter(area__iexact=area)
    return PolicyChunk.objects.filter(document__in=documents)


def _keyword_passages(question, chunks):
    terms = tuple(dict.fromkeys(WORDS.findall(question[:1000].casefold())))[:MAX_TERMS]
    if not terms:
        return ()
    query = SearchQuery(
        " OR ".join(f'"{term}"' for term in terms), config=SEARCH_CONFIG, search_type="websearch",
    )
    searchable = SearchVector("search_text", config=SEARCH_CONFIG)
    return tuple(
        chunks.alias(searchable=searchable).filter(searchable=query)
        .alias(rank=SearchRank(searchable, query, normalization=Value(32)))
        .order_by("-rank", "pk").values_list("pk", flat=True)[:MAX_CANDIDATES]
    )


def _current_embeddings(chunks, namespace):
    return PolicyEmbedding.objects.filter(namespace=namespace, chunk__in=chunks, content_hash=F("chunk__content_hash"))


def _semantic_passages(chunks, namespace, vector):
    if namespace not in POLICY_EMBEDDING_NAMESPACES or vector is None:
        return ()
    try:
        vector = checked_vector(vector)
    except (EmbeddingUnavailable, TypeError, ValueError, OverflowError):
        return ()
    try:
        # A failed vector query leaves the outer transaction available for keyword results.
        with transaction.atomic():
            return tuple(
                _current_embeddings(chunks, namespace).alias(distance=CosineDistance("vector", vector))
                .filter(distance__lte=MAX_COSINE_DISTANCE).order_by("distance", "chunk_id")
                .values_list("chunk_id", flat=True)[:MAX_CANDIDATES]
            )
    except DatabaseError:
        return ()


def _fused_passages(keyword, semantic):
    scores = defaultdict(float)
    for passages in (keyword, semantic):
        for rank, passage_id in enumerate(passages, start=1):
            scores[passage_id] += 1 / (RRF_CONSTANT + rank)
    return sorted(scores, key=lambda passage_id: (-scores[passage_id], passage_id))


@transaction.atomic
def has_current_embeddings(
    *, user_id: int, workspace_id: int, event_on: date, namespace: str,
    document_id: str | None = None, area: str | None = None,
) -> bool:
    """Check whether the scoped corpus can use a query vector before requesting one."""
    membership = _policy_membership(user_id, workspace_id)
    documents = effective_documents(workspace_id=workspace_id, membership=membership, event_on=event_on)
    return namespace in POLICY_EMBEDDING_NAMESPACES and _current_embeddings(
        _scope_chunks(documents, document_id, area), namespace,
    ).exists()


@transaction.atomic
def search_documents(
    *, user_id: int, workspace_id: int, question: str, event_on: date, namespace: str | None = None,
    vector: Sequence[float] | None = None, limit: int = 5, document_id: str | None = None, area: str | None = None,
) -> PolicySearchResult:
    """Rank accessible policy passages and flag documents whose applicable versions conflict."""
    membership = _policy_membership(user_id, workspace_id)
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f"Return between 1 and {MAX_RESULTS} policy results.")
    documents = effective_documents(workspace_id=workspace_id, membership=membership, event_on=event_on)
    chunks = _scope_chunks(documents, document_id, area)
    keyword = _keyword_passages(question, chunks)
    semantic = _semantic_passages(chunks, namespace, vector)
    passage_ids = _fused_passages(keyword, semantic)
    by_id = chunks.select_related("document").in_bulk(passage_ids)
    matched = version_conflicts(documents, tuple({chunk.document.document_id for chunk in by_id.values()}))
    citations = []
    conflicts = {}
    for passage_id in passage_ids:
        chunk = by_id.get(passage_id)
        if chunk is None:
            continue
        source_id = chunk.document.document_id
        if source_id in matched:
            conflicts[source_id] = PolicyVersionConflict(source_id, matched[source_id])
        else:
            citations.append(citation_for_chunk(chunk))
        if len(citations) + len(conflicts) == limit:
            break
    return PolicySearchResult(tuple(citations), "hybrid" if semantic else "keyword_only", event_on, tuple(conflicts.values()))


@transaction.atomic
def get_citation(
    *, user_id: int, workspace_id: int, passage_id: int, event_on: date | None = None,
) -> PolicyCitation:
    """Recheck access and any provided effective date when opening an evidence link."""
    membership = _policy_membership(user_id, workspace_id)
    documents = effective_documents(workspace_id=workspace_id, membership=membership, event_on=event_on)
    chunk = PolicyChunk.objects.filter(pk=passage_id, document__in=documents).select_related("document").first()
    if chunk is None or (event_on is not None and version_conflicts(documents, (chunk.document.document_id,))):
        raise PolicyPassageUnavailable
    return citation_for_chunk(chunk)
