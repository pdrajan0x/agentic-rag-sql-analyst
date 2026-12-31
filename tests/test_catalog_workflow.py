from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection
from django.urls import reverse

from apps.accounts.models import Membership
from apps.accounts.permissions import WORKSPACE_SESSION_KEY
from apps.catalog.embeddings import (
    CLOUDFLARE_MODEL, CLOUDFLARE_NAMESPACE, FAKE_NAMESPACE, EmbeddingUnavailable, FakeEmbedder,
    index_catalog_embeddings,
)
from apps.catalog.models import CatalogEmbedding, CatalogEntry, CatalogJoin, CatalogState
from apps.catalog.services import search_catalog
from apps.catalog.sync import StaleCatalog, embedding_input, sync_catalog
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
    indexed = embedding_input(CatalogEntry.objects.get(key="order_lines").search_text)
    assert "order status pending completed cancelled" in indexed and "SUM(quantity)" in indexed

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
    assert {example.id for example in fallback.examples} <= {"successful_refunds_recorded_in_period", "refund_amount"}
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


def test_catalog_filters_and_opens_only_direct_neighbors(report_views, demo, client):
    sync_catalog()
    client.force_login(demo[1])
    url = reverse("workspace:catalog")
    query = {"q": "vendor orders", "area": "suppliers"}
    full = client.get(url, query)
    assert full.status_code == 200
    assert b'<h1>Data catalog</h1>' in full.content
    assert b"Purchase orders</a>" in full.content
    assert b"Order lines</a>" not in full.content
    part = client.get(url, query, HTTP_HX_REQUEST="true")
    assert part.status_code == 200
    assert b"<h1>" not in part.content and b"Purchase orders</a>" in part.content
    assert "no-store" in part.headers["Cache-Control"]
    assert "HX-History-Restore-Request" in part.headers["Vary"]
    restore = client.get(url, query, HTTP_HX_REQUEST="true", HTTP_HX_HISTORY_RESTORE_REQUEST="true")
    assert b'<h1>Data catalog</h1>' in restore.content

    detail = client.get(url, {**query, "entry": "purchase_orders"})
    assert detail.status_code == 200
    assert b"Placement and receiving state." in detail.content
    assert b"Verified relationships" in detail.content
    assert b"Suppliers</a>" in detail.content
    assert b"Purchase order lines</a>" in detail.content
    assert b"Product variants</a>" not in detail.content
    assert client.get(url, {"entry": "customers"}).status_code == 404


def test_catalog_enforces_active_membership_and_technical_access(report_views, demo, client):
    sync_catalog()
    url = reverse("workspace:catalog")
    assert client.get(url).status_code == 302
    viewer, first, second = demo[2:]
    client.force_login(viewer)
    request = {"entry": "order_lines"}
    allowed = client.get(url, request)
    assert allowed.status_code == 200
    assert b"Metric definitions" in allowed.content and b"City net sales change" in allowed.content
    assert b"Example questions" in allowed.content
    assert b"reporting.order_lines" not in allowed.content and b"line_id" not in allowed.content
    assert b"SELECT " not in allowed.content

    session = client.session
    session[WORKSPACE_SESSION_KEY] = second.pk
    session.save()
    assert client.get(url, request, HTTP_HX_REQUEST="true").status_code == 403
    session[WORKSPACE_SESSION_KEY] = first.pk
    session.save()
    Membership.objects.filter(user=viewer, workspace=first).update(role=Membership.Role.ANALYST)
    approved = client.get(url, request)
    assert b"reporting.order_lines" in approved.content and b"line_id" in approved.content
    assert b"SELECT " not in approved.content
    Membership.objects.filter(user=viewer, workspace=first).delete()
    assert client.get(url, request).status_code == 403


def test_stale_catalog_is_withheld_from_the_view(report_views, demo, client):
    sync_catalog()
    CatalogState.objects.filter(pk=1).update(fingerprint="stale")
    client.force_login(demo[1])
    response = client.get(reverse("workspace:catalog"), {"entry": "order_lines"})
    assert response.status_code == 200
    assert b"Catalog unavailable" in response.content
    assert b"reporting.order_lines" not in response.content
