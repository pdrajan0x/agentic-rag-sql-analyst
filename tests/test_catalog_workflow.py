from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection

from apps.catalog.embeddings import (
    CLOUDFLARE_MODEL, CLOUDFLARE_NAMESPACE, FAKE_NAMESPACE, EmbeddingUnavailable, FakeEmbedder,
    index_catalog_embeddings,
)
from apps.catalog.models import CatalogEmbedding, CatalogEntry, CatalogJoin
from apps.catalog.services import search_catalog
from apps.catalog.sync import StaleCatalog, sync_catalog
from deploy.database import VIEW_SQL


@pytest.fixture
def report_views(db):
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA reporting")
        cursor.execute("CREATE SCHEMA reporting_private")
        cursor.execute("CREATE TABLE reporting_private.reader_scope (role_oid oid, active_workspace_id bigint)")
        cursor.execute(VIEW_SQL)


def search(demo, question, **options):
    return search_catalog(user_id=demo[1].pk, workspace_id=demo[3].pk, question=question, **options)


def test_normal_catalog_sync_and_approved_context(report_views, demo):
    output = StringIO()
    call_command("sync_catalog", stdout=output)
    assert "Catalog updated, 6 entries, 4 joins" in output.getvalue()
    assert not sync_catalog().updated

    supplier = search(demo, "How many units did we purchase from each supplier by product variant?")
    assert supplier.catalog.mode == "keyword_only"
    assert {entry.key for entry in supplier.catalog.entries} == {
        "suppliers", "purchase_orders", "purchase_order_items", "product_variants",
    }
    assert all(not entry.reporting_name for entry in supplier.catalog.entries)
    assert len(supplier.catalog.joins) == 3
    assert all(("workspace_id", "workspace_id") in map(tuple, edge.pairs) for edge in supplier.catalog.joins)
    assert not supplier.examples

    sales = search(demo, "Net sales by city and the value of successful refunds", executable_only=True)
    assert {entry.key for entry in sales.catalog.entries} == {"order_lines", "refund_allocations"}
    assert {metric.id for metric in sales.metrics} >= {"net_sales", "city_sales_change"}
    assert any(example.id == "net_sales_by_checkout_category" for example in sales.examples)
    assert [edge.executable for edge in sales.catalog.joins] == [True]
    assert not CatalogEntry.objects.filter(key__in=["tickets", "ticket_messages", "payments", "accounts_user"]).exists()

    with pytest.raises(PermissionDenied):
        search_catalog(user_id=demo[2].pk, workspace_id=demo[3].pk, question="Net sales by city")
    with pytest.raises(PermissionDenied):
        search_catalog(user_id=demo[0].pk, workspace_id=demo[4].pk, question="Net sales by city")


def test_changed_schema_invalidates_context_and_refreshes_only_affected_entries(report_views, demo):
    initial = sync_catalog()
    cards = dict(CatalogEntry.objects.values_list("key", "fingerprint"))
    index_catalog_embeddings(FakeEmbedder())
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE public.suppliers ALTER COLUMN code TYPE varchar(87)")
        cursor.execute("ALTER VIEW reporting.order_lines SET (security_barrier = false)")

    question = "Net sales by city and the value of successful refunds"
    with pytest.raises(StaleCatalog):
        search(demo, question)
    changed = sync_catalog()
    assert changed.updated and changed.fingerprint != initial.fingerprint
    now = dict(CatalogEntry.objects.values_list("key", "fingerprint"))
    assert now["suppliers"] != cards["suppliers"] and now["order_lines"] != cards["order_lines"]
    assert now["purchase_orders"] == cards["purchase_orders"]
    assert not CatalogJoin.objects.filter(executable=True).exists()
    fallback = search(demo, question, executable_only=True)
    assert {example.id for example in fallback.examples} <= {"successful_refunds_recorded_in_period"}
    assert "order_lines" not in {entry.key for entry in fallback.catalog.entries}


def test_embedding_batches_resume_and_remain_namespace_scoped(report_views, demo):
    output = StringIO()
    call_command("sync_catalog", provider="fake", batch_size=2, max_batches=1, stdout=output)
    assert "indexed 2, 4 remaining" in output.getvalue()
    original_ids = set(CatalogEmbedding.objects.values_list("pk", flat=True))

    class InvalidBatch(FakeEmbedder):
        def embed_batch(self, texts):
            return [[0.1] for _ in texts]

    with pytest.raises(EmbeddingUnavailable, match="dimensions"):
        index_catalog_embeddings(InvalidBatch(), batch_size=2, max_batches=1)
    assert set(CatalogEmbedding.objects.values_list("pk", flat=True)) == original_ids

    result = index_catalog_embeddings(FakeEmbedder(), batch_size=2)
    assert (result.indexed, result.remaining) == (4, 0)
    assert set(CatalogEmbedding.objects.values_list("namespace", flat=True)) == {FAKE_NAMESPACE}
    assert original_ids.issubset(CatalogEmbedding.objects.values_list("pk", flat=True))
    question = "Net sales by city and successful refund allocations"
    vector = FakeEmbedder.vector(question)
    hybrid = search(demo, question, namespace=FAKE_NAMESPACE, query_vector=vector)
    assert hybrid.catalog.mode == "hybrid" and hybrid.embedding_namespace == FAKE_NAMESPACE
    assert search(demo, question, namespace=CLOUDFLARE_NAMESPACE, query_vector=vector).catalog.mode == "keyword_only"
    assert search(demo, question, namespace=FAKE_NAMESPACE, query_vector=[0.0]).catalog.mode == "keyword_only"
    assert index_catalog_embeddings(FakeEmbedder()).indexed == 0


def test_cloudflare_indexing_requires_budget_before_provider_call():
    class UnbudgetedProvider:
        namespace = CLOUDFLARE_NAMESPACE

        def embed_batch(self, texts):
            pytest.fail("A provider call was attempted without a shared free budget.")

    with pytest.raises(EmbeddingUnavailable, match="shared free-budget service"):
        index_catalog_embeddings(UnbudgetedProvider())


@pytest.mark.django_db(transaction=True)
def test_batch_reserves_shared_budget_before_invoking_an_adapter():
    sync_catalog()
    events = []

    class StubEmbedder(FakeEmbedder):
        namespace = CLOUDFLARE_NAMESPACE

        def embed_batch(self, texts):
            events.append(("adapter", sum(len(text.encode("utf-8")) + 8 for text in texts)))
            return super().embed_batch(texts)

    def permit(model, tokens):
        assert model == CLOUDFLARE_MODEL and not connection.in_atomic_block
        events.append(("reserve", tokens))
        return True

    with pytest.raises(EmbeddingUnavailable, match="budget is unavailable"):
        index_catalog_embeddings(StubEmbedder(), batch_size=2, max_batches=1, reserve_budget=lambda *_: False)
    assert not events and not CatalogEmbedding.objects.exists()

    result = index_catalog_embeddings(StubEmbedder(), batch_size=2, max_batches=1, reserve_budget=permit)
    assert (result.indexed, result.remaining) == (2, 4)
    assert [event for event, _ in events] == ["reserve", "adapter"]
    assert events[0][1] == events[1][1] <= 2 * 512
