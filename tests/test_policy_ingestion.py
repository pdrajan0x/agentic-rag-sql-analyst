from dataclasses import replace
from hashlib import sha256
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from apps.accounts.models import Workspace
from apps.catalog.embeddings import CLOUDFLARE_MODEL, CLOUDFLARE_NAMESPACE, EmbeddingUnavailable
from apps.commerce.demo.policy_sources import ELECTRONICS_RETURNS
from apps.commerce.demo.service import seed_profile
from apps.knowledge.ingestion import (
    MAX_PASSAGE_BYTES, POLICY_FAKE_NAMESPACE, FakePolicyEmbedder, PolicyIngestionError,
    index_policy_embeddings, ingest_policy_sources,
)
from apps.knowledge.models import PolicyChunk, PolicyDocument, PolicyEmbedding


def test_demo_index_command_requires_explicit_dataset_workspace_and_resumes(db):
    first, second = seed_profile("tiny", 42)[0]
    regular = Workspace.objects.create(slug="regular", name="Regular")
    unsupported = Workspace.objects.create(slug="no-dataset", name="Without dataset", is_synthetic=True)
    for workspace in (regular, unsupported):
        with pytest.raises(CommandError, match="synthetic Dataset"):
            call_command("index_documents", workspace=workspace.slug)

    output = StringIO()
    call_command("index_documents", workspace=first.workspace.slug, stdout=output)
    assert "100 policy documents, 100 passages" in output.getvalue()
    assert PolicyDocument.objects.filter(workspace=first.workspace).count() == 100
    assert not PolicyDocument.objects.exclude(workspace=first.workspace).exists()
    assert not PolicyEmbedding.objects.exists()

    output = StringIO()
    call_command(
        "index_documents", workspace=first.workspace.slug, provider="fake", batch_size=2, max_batches=1, stdout=output,
    )
    assert "Updated 0 documents and 0 passages" in output.getvalue()
    assert f"{POLICY_FAKE_NAMESPACE} indexed 2, 98 remaining" in output.getvalue()
    indexed_ids = set(PolicyEmbedding.objects.values_list("pk", flat=True))
    output = StringIO()
    call_command("index_documents", workspace=first.workspace.slug, provider="fake", stdout=output)
    assert f"{POLICY_FAKE_NAMESPACE} indexed 98, 0 remaining" in output.getvalue()
    assert indexed_ids.issubset(PolicyEmbedding.objects.values_list("pk", flat=True))

    call_command("index_documents", workspace=second.workspace.slug, stdout=StringIO())
    assert PolicyDocument.objects.filter(workspace=second.workspace).count() == 100
    assert not PolicyEmbedding.objects.exclude(chunk__document__workspace=first.workspace).exists()


def test_import_preserves_exact_section_text_and_order_across_utf8_splits(demo):
    workspace = demo[3]
    text = "  " + ("माल भेजें।\n  " * 40) + ("📦" * 230) + "\n"
    first = replace(ELECTRONICS_RETURNS[1], text=text)
    second = replace(first, section="4. Evidence", text=" Preserve the signed receipt.\n")
    ingest = ingest_policy_sources(workspace_id=workspace.pk, sources=(first, second))
    chunks = list(PolicyChunk.objects.filter(document__workspace=workspace).order_by("position"))
    assert ingest.documents == ingest.changed_documents == 1
    assert ingest.passages == ingest.changed_passages == len(chunks)
    assert [chunk.position for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.section == first.section for chunk in chunks[:-1])
    assert "".join(chunk.text for chunk in chunks[:-1]) == first.text
    assert (chunks[-1].section, chunks[-1].text) == (second.section, second.text)
    assert all(len(chunk.text.encode("utf-8")) <= MAX_PASSAGE_BYTES for chunk in chunks)
    assert all(chunk.content_hash == sha256(chunk.text.encode("utf-8")).hexdigest() for chunk in chunks)


def test_import_revisions_and_namespace_vectors_follow_changes_only(demo):
    workspace = demo[3]
    original = ELECTRONICS_RETURNS[1]
    extra = replace(original, section="4. Evidence", text="Preserve the signed receipt.")
    sources = (*ELECTRONICS_RETURNS, extra)
    ingest_policy_sources(workspace_id=workspace.pk, sources=sources)
    ingest_policy_sources(workspace_id=demo[4].pk, sources=sources)
    job = FakePolicyEmbedder()
    assert index_policy_embeddings(job, workspace_id=workspace.pk).indexed == 4
    assert index_policy_embeddings(job, workspace_id=demo[4].pk).indexed == 4

    chunks = PolicyChunk.objects.filter(document__workspace=workspace, document__version=2)
    passage = chunks.get(position=0)
    vector = PolicyEmbedding.objects.get(chunk=passage, namespace=job.namespace)
    vector.pk = None
    vector.namespace = CLOUDFLARE_NAMESPACE
    vector.save()
    repeated = ingest_policy_sources(workspace_id=workspace.pk, sources=sources)
    assert repeated.changed_documents == repeated.changed_passages == repeated.removed_passages == 0
    assert chunks.get(position=0).revision == 1
    assert chunks.get(position=0).embeddings.count() == 2

    changed = ingest_policy_sources(workspace_id=workspace.pk, sources=(replace(original, text="Submit within 9 days."),))
    assert (changed.changed_documents, changed.changed_passages, changed.removed_passages) == (1, 1, 1)
    assert set(PolicyDocument.objects.filter(workspace=workspace).values_list("version", flat=True)) == {1, 2, 3}
    current = chunks.get()
    assert (current.pk, current.revision) == (passage.pk, 2)
    assert not current.embeddings.exists()
    assert PolicyEmbedding.objects.filter(chunk__document__workspace=demo[4]).count() == 4

    ingest_policy_sources(workspace_id=workspace.pk, sources=(original,))
    restored = chunks.get()
    assert restored.content_hash == passage.content_hash and restored.revision == 3
    assert index_policy_embeddings(job, workspace_id=workspace.pk).indexed == 1

    metadata = ingest_policy_sources(workspace_id=workspace.pk, sources=(replace(original, visibility="admin"),))
    assert metadata.changed_passages == 1 and chunks.get().revision == 4
    assert index_policy_embeddings(job, workspace_id=workspace.pk).indexed == 0


def test_invalid_document_metadata_leaves_existing_policy_intact(demo):
    workspace_id = demo[3].pk
    source = ELECTRONICS_RETURNS[1]
    ingest_policy_sources(workspace_id=workspace_id, sources=(source,))
    changed = replace(source, text="Submit within 9 days.")
    with pytest.raises(PolicyIngestionError, match="same document metadata"):
        ingest_policy_sources(workspace_id=workspace_id, sources=(changed, replace(source, title="Different")))
    assert PolicyChunk.objects.get(document__workspace_id=workspace_id).text == source.text


def test_embedding_write_skips_content_changed_during_provider_call(demo):
    workspace_id = demo[3].pk
    source = ELECTRONICS_RETURNS[1]
    ingest_policy_sources(workspace_id=workspace_id, sources=(source,))

    class ConcurrentImport(FakePolicyEmbedder):
        def embed_batch(self, texts):
            ingest_policy_sources(workspace_id=workspace_id, sources=(replace(source, text="Updated return policy."),))
            return super().embed_batch(texts)

    result = index_policy_embeddings(ConcurrentImport(), workspace_id=workspace_id, max_batches=1)
    assert (result.indexed, result.remaining) == (0, 1)
    assert not PolicyEmbedding.objects.exists()
    assert index_policy_embeddings(FakePolicyEmbedder(), workspace_id=workspace_id).indexed == 1


@pytest.mark.django_db(transaction=True)
def test_live_policy_index_reserves_budget_outside_the_write_transaction():
    workspace = Workspace.objects.create(slug="policy-budget", name="Policy budget", is_synthetic=True)
    ingest_policy_sources(workspace_id=workspace.pk, sources=(ELECTRONICS_RETURNS[1],))
    events = []

    class StubCloudflare(FakePolicyEmbedder):
        namespace = CLOUDFLARE_NAMESPACE

        def embed_batch(self, texts):
            events.append(("provider", sum(len(text.encode("utf-8")) + 8 for text in texts)))
            return super().embed_batch(texts)

    def reserve(model, tokens):
        assert model == CLOUDFLARE_MODEL and not connection.in_atomic_block
        events.append(("budget", tokens))
        return True

    job = StubCloudflare()
    with pytest.raises(EmbeddingUnavailable, match="shared free-budget service"):
        index_policy_embeddings(job, workspace_id=workspace.pk)
    with pytest.raises(EmbeddingUnavailable, match="budget is unavailable"):
        index_policy_embeddings(job, workspace_id=workspace.pk, reserve_budget=lambda *_: False)
    assert not events and not PolicyEmbedding.objects.exists()
    assert index_policy_embeddings(job, workspace_id=workspace.pk, reserve_budget=reserve).indexed == 1
    assert [event for event, _ in events] == ["budget", "provider"]
    assert events[0][1] == events[1][1] <= 512
