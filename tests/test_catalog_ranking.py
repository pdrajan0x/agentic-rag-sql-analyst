import pytest

from apps.catalog.models import CatalogEmbedding, CatalogEntry, CatalogJoin
from apps.catalog.retrieval import retrieve_ranked_context


pytestmark = pytest.mark.django_db


def relation(key, searchable, *, executable=False):
    return CatalogEntry.objects.create(
        key=key, title=key.replace("_", " "), section="commerce", description=searchable,
        grain="One record per entry.", fingerprint="e" * 64, search_text=searchable,
        reporting_name=f"reporting.{key}" if executable else "",
    )


def link(source, target, *, executable=False):
    return CatalogJoin.objects.create(
        source=source,
        target=target,
        pairs=[["workspace_id", "workspace_id"], [f"{target.key}_id", "id"]],
        reporting_pairs=[[f"{target.key}_id", "id"]] if executable else [],
        executable=executable,
        fingerprint="a" * 64,
    )


def test_hybrid_rank_uses_namespace_and_current_fingerprint():
    text_best = relation("city_sales", "City sales by city, completed sales revenue", executable=True)
    semantic_best = relation("refunds", "Financial adjustments", executable=True)
    stale = relation("stale", "Old table")
    alternate_namespace = relation("other_namespace", "Unrelated topic")
    query_vector = [1.0] + [0.0] * 767
    CatalogEmbedding.objects.bulk_create([
        CatalogEmbedding(entry=text_best, namespace="fake:v1", fingerprint=text_best.fingerprint,
                         vector=[0.8, 0.6] + [0.0] * 766),
        CatalogEmbedding(entry=semantic_best, namespace="fake:v1", fingerprint=semantic_best.fingerprint,
                         vector=query_vector),
        CatalogEmbedding(entry=stale, namespace="fake:v1", fingerprint="b" * 64, vector=query_vector),
        CatalogEmbedding(entry=alternate_namespace, namespace="bge:v1", fingerprint=alternate_namespace.fingerprint,
                         vector=query_vector),
    ])

    hybrid = retrieve_ranked_context("How did city sales perform?", namespace="fake:v1", query_vector=query_vector)
    assert hybrid.mode == "hybrid"
    assert [entry.key for entry in hybrid.entries] == ["city_sales", "refunds"]
    keyword = retrieve_ranked_context("How did city sales perform?", namespace="missing", query_vector=query_vector)
    assert keyword.mode == "keyword_only"
    assert [entry.key for entry in keyword.entries] == ["city_sales"]


def test_join_expansion_retains_actual_scope_keys_and_metadata_access():
    supplier = relation("suppliers", "Supplier directory")
    ordering = relation("purchase_orders", "Supplier orders")
    lines = relation("purchase_order_items", "Ordered unit count")
    variants = relation("product_variants", "SKU data")
    link(ordering, supplier)
    link(lines, ordering)
    link(lines, variants)

    context = retrieve_ranked_context("", seeds=("suppliers", "product_variants"), limit=2)
    assert [entry.key for entry in context.entries] == [
        "suppliers", "product_variants", "purchase_orders", "purchase_order_items",
    ]
    assert [(join.source, join.target) for join in context.joins] == [
        ("purchase_orders", "suppliers"),
        ("purchase_order_items", "purchase_orders"),
        ("purchase_order_items", "product_variants"),
    ]
    assert context.joins[0].pairs == (("workspace_id", "workspace_id"), ("suppliers_id", "id"))
    assert all(join.cardinality == "many_to_one" and not join.executable for join in context.joins)
    assert context.clarifications == ()


def test_executable_preference_and_ambiguous_paths_are_explicit():
    entry = relation("entry", "Starting point", executable=True)
    left = relation("left_route", "First path", executable=True)
    right = relation("right_route", "Second path", executable=True)
    target = relation("target", "Destination", executable=True)
    link(entry, target)
    link(entry, left, executable=True)
    link(left, target, executable=True)

    context = retrieve_ranked_context("", seeds=("entry", "target"))
    assert [(edge.source, edge.target) for edge in context.joins] == [("entry", "left_route"), ("left_route", "target")]
    assert context.joins[0].reporting_pairs == (("left_route_id", "id"),)
    assert all(edge.executable for edge in context.joins)

    link(entry, right, executable=True)
    link(right, target, executable=True)
    context = retrieve_ranked_context("", seeds=("entry", "target"), executable_only=True)
    assert context.joins == ()
    assert len(context.clarifications) == 1
    assert {option.relations for option in context.clarifications[0].options} == {
        ("entry", "left_route", "target"), ("entry", "right_route", "target"),
    }
