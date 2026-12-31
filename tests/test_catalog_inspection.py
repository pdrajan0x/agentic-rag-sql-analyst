import pytest
from django.db import connection

from apps.catalog.inspection import inspect_catalog


@pytest.mark.django_db
def test_catalog_records_approved_metadata_and_validated_workspace_joins():
    snapshot = inspect_catalog()
    entries = {entry["key"]: entry for entry in snapshot.entries}
    assert set(entries) == {
        "order_lines", "refund_allocations", "suppliers", "purchase_orders", "purchase_order_items", "product_variants",
    }
    order_columns = {column["name"]: column for column in entries["order_lines"]["columns"]}
    assert order_columns["id"]["primary_key"]
    assert order_columns["shipping_city"]["table"] == "orders"
    assert order_columns["status"]["values"] == ["pending", "completed", "cancelled"]
    assert "customer_id" not in order_columns
    assert entries["order_lines"]["reporting_name"] == ""
    refund_columns = {column["name"] for column in entries["refund_allocations"]["columns"]}
    assert refund_columns == {"order_item_id", "amount", "recorded_at"}
    joins = {(join["source_key"], join["target_key"]): join for join in snapshot.joins}
    assert joins["refund_allocations", "order_lines"]["pairs"] == [
        ["workspace_id", "workspace_id"], ["order_id", "order_id"], ["order_item_id", "id"],
    ]
    assert joins["refund_allocations", "order_lines"]["executable"] is False
    assert joins["purchase_orders", "suppliers"]["pairs"] == [["workspace_id", "workspace_id"], ["supplier_id", "id"]]
    assert inspect_catalog().fingerprint == snapshot.fingerprint


@pytest.mark.django_db
def test_catalog_invalidates_changed_columns_and_removed_scoped_keys():
    def state(snapshot):
        return {entry["key"]: entry for entry in snapshot.entries}

    initial = inspect_catalog()
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE public.suppliers ADD COLUMN private_notes text")
    assert inspect_catalog().fingerprint == initial.fingerprint

    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE public.suppliers ALTER COLUMN name TYPE varchar(121)")
        cursor.execute("ALTER TABLE public.purchase_orders DROP CONSTRAINT purchase_orders_supplier_workspace_fk")
    changed = inspect_catalog()
    assert initial.fingerprint != changed.fingerprint
    old_entries, new_entries = state(initial), state(changed)
    assert old_entries["suppliers"]["fingerprint"] != new_entries["suppliers"]["fingerprint"]
    assert old_entries["order_lines"]["fingerprint"] == new_entries["order_lines"]["fingerprint"]
    assert "character varying(121)" in {column["type"] for column in new_entries["suppliers"]["columns"]}
    assert not any(join["source_key"] == "purchase_orders" and join["target_key"] == "suppliers" for join in changed.joins)
