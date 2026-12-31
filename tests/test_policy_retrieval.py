from datetime import date
from hashlib import sha256

import pytest
from django.core.exceptions import PermissionDenied

from apps.accounts.models import Membership
from apps.catalog.embeddings import CLOUDFLARE_NAMESPACE
from apps.commerce.demo.policy_sources import ELECTRONICS_RETURNS
from apps.knowledge.ingestion import POLICY_FAKE_NAMESPACE, ingest_policy_sources
from apps.knowledge.models import PolicyChunk, PolicyDocument, PolicyEmbedding
from apps.knowledge.retrieval import PolicyPassageUnavailable, get_citation, has_current_embeddings, search_documents

pytestmark = pytest.mark.django_db
NOVEMBER_DELIVERY = date(2025, 11, 24)
VECTOR = [1.0] + [0.0] * 767


def passage(
    workspace, document_id, text, *, version=1, visibility=PolicyDocument.Visibility.WORKSPACE,
    effective_from=date(2025, 1, 1), effective_to=None, area="returns",
):
    document = PolicyDocument.objects.create(
        workspace=workspace, document_id=document_id, version=version, title=document_id,
        area=area, effective_from=effective_from, effective_to=effective_to, visibility=visibility,
    )
    return PolicyChunk.objects.create(
        document=document, section="3. Standard window", position=0, text=text,
        content_hash=sha256(text.encode()).hexdigest(), search_text=text,
    )


def test_historical_electronics_versions_respect_inclusive_start_and_exclusive_end(demo):
    _, _, viewer, workspace, _ = demo
    ingest_policy_sources(workspace_id=workspace.pk, sources=ELECTRONICS_RETURNS)
    scope = dict(user_id=viewer.pk, workspace_id=workspace.pk)
    for when, expected_version in (
        (date(2025, 6, 30), 1), (date(2025, 7, 1), 2), (NOVEMBER_DELIVERY, 2),
        (date(2025, 12, 31), 2), (date(2026, 1, 1), 3),
    ):
        source = ELECTRONICS_RETURNS[expected_version - 1]
        result = search_documents(**scope, question="Electronics returns window", event_on=when, document_id="ret-elec")
        citation, = result.citations
        assert result.mode == "keyword_only"
        assert result.event_on == when
        assert result.conflicts == ()
        assert (citation.document_id, citation.version, citation.title, citation.section, citation.text) == (
            source.document_id, expected_version, source.title, source.section, source.text,
        )
        assert citation.source_revision == 1
        assert (citation.effective_from, citation.effective_to) == (source.effective_from, source.effective_to)
        assert get_citation(**scope, passage_id=citation.passage_id, event_on=when) == citation
    assert search_documents(**scope, question="Electronics returns", event_on=date(2024, 12, 31)).citations == ()
    with pytest.raises(PolicyPassageUnavailable):
        get_citation(**scope, passage_id=citation.passage_id, event_on=NOVEMBER_DELIVERY)


def test_conflicts_check_all_visible_versions_of_matched_document(demo):
    _, analyst, _, workspace, _ = demo
    matched = passage(workspace, "RET-ELEC", "Electronics return window: seven calendar days.")
    passage(workspace, "RET-ELEC", "Entirely different prose.", version=2, area="operations")
    independent = passage(workspace, "OTHER", "Electronics return inspections.")
    scope = dict(user_id=analyst.pk, workspace_id=workspace.pk, event_on=NOVEMBER_DELIVERY)
    result = search_documents(**scope, question="Electronics returns", area="returns")
    assert [citation.passage_id for citation in result.citations] == [independent.pk]
    assert [(conflict.document_id, conflict.versions) for conflict in result.conflicts] == [("RET-ELEC", (1, 2))]
    with pytest.raises(PolicyPassageUnavailable):
        get_citation(**scope, passage_id=matched.pk)


def test_role_scope_revocation_and_direct_citation_lookup(demo):
    admin, analyst, viewer, first, second = demo
    visible = passage(first, "RET-1", "Electronics return instructions.")
    private = passage(first, "RET-1", "Private electronics return instructions.", version=2, visibility="admin")
    other = passage(second, "RET-1", "Second workspace electronics return instructions.")
    queries = dict(question="Electronics returns", event_on=NOVEMBER_DELIVERY)
    analyst_scope = dict(user_id=analyst.pk, workspace_id=first.pk)
    analyst_result = search_documents(**analyst_scope, **queries)
    assert [citation.passage_id for citation in analyst_result.citations] == [visible.pk]
    assert analyst_result.conflicts == ()
    admin_result = search_documents(user_id=admin.pk, workspace_id=first.pk, **queries)
    assert admin_result.citations == ()
    assert admin_result.conflicts[0].versions == (1, 2)
    second_result = search_documents(user_id=analyst.pk, workspace_id=second.pk, **queries)
    assert [citation.passage_id for citation in second_result.citations] == [other.pk]
    with pytest.raises(PermissionDenied):
        search_documents(user_id=viewer.pk, workspace_id=second.pk, **queries)
    for blocked in (private, other):
        with pytest.raises(PolicyPassageUnavailable):
            get_citation(**analyst_scope, passage_id=blocked.pk)

    Membership.objects.filter(user=analyst, workspace=first).delete()
    with pytest.raises(PermissionDenied):
        search_documents(**analyst_scope, **queries)
    with pytest.raises(PermissionDenied):
        get_citation(**analyst_scope, passage_id=visible.pk)


def test_hybrid_search_and_vector_preflight_reject_stale_and_out_of_scope_embeddings(demo):
    _, analyst, _, first, second = demo
    lexical = passage(first, "LEXICAL", "Electronics returns handling instructions.")
    semantic = passage(first, "SEMANTIC", "Unrelated phrasing.")
    stale = passage(first, "STALE", "Obsolete procedure.")
    alternate = passage(first, "ALTERNATE", "Different provider vector.")
    private = passage(first, "PRIVATE", "Restricted procedure.", visibility="admin")
    other = passage(second, "OTHER", "Other workspace procedure.")
    future = passage(first, "FUTURE", "Pending procedure.", effective_from=date(2026, 1, 1))
    PolicyEmbedding.objects.bulk_create([
        PolicyEmbedding(chunk=chunk, namespace=POLICY_FAKE_NAMESPACE, content_hash=chunk.content_hash, vector=VECTOR)
        for chunk in (lexical, semantic, private, other, future)
    ] + [
        PolicyEmbedding(chunk=stale, namespace=POLICY_FAKE_NAMESPACE, content_hash="0" * 64, vector=VECTOR),
        PolicyEmbedding(chunk=alternate, namespace=CLOUDFLARE_NAMESPACE, content_hash=alternate.content_hash, vector=VECTOR),
    ])
    scope = dict(user_id=analyst.pk, workspace_id=first.pk, event_on=NOVEMBER_DELIVERY, namespace=POLICY_FAKE_NAMESPACE)
    assert has_current_embeddings(**scope)
    for document_id in ("STALE", "ALTERNATE", "PRIVATE", "OTHER", "FUTURE"):
        assert not has_current_embeddings(**scope, document_id=document_id)

    ranked = search_documents(**scope, question="Electronics returns", vector=VECTOR)
    assert ranked.mode == "hybrid"
    assert [citation.passage_id for citation in ranked.citations] == [lexical.pk, semantic.pk]
    for invalid_vector in (None, [1.0], [0.0] * len(VECTOR)):
        fallback = search_documents(**scope, question="Electronics returns", vector=invalid_vector)
        assert fallback.mode == "keyword_only"
        assert [citation.passage_id for citation in fallback.citations] == [lexical.pk]
