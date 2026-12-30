from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction

from apps.accounts.models import Workspace
from apps.commerce import models as m
from apps.commerce.demo.profiles import local_date
from apps.commerce.demo.service import seed_profile, workspace_counts
from apps.commerce.demo.verification import reference_totals, verify_profile

pytestmark = pytest.mark.django_db


@pytest.fixture
def tiny():
    datasets, _ = seed_profile("tiny", 42)
    return tuple(dataset.workspace for dataset in datasets)


def test_same_seed_is_idempotent_and_totals_are_isolated(tiny):
    primary, secondary = tiny
    first_item_ids = list(m.OrderItem.objects.values_list("pk", flat=True))
    expected = workspace_counts(primary)
    datasets, created = seed_profile("tiny", 42)
    assert not created
    assert [dataset.workspace_id for dataset in datasets] == [primary.pk, secondary.pk]
    assert workspace_counts(primary) == expected
    assert list(m.OrderItem.objects.values_list("pk", flat=True)) == first_item_ids
    assert reference_totals(primary)["Mumbai"] == (Decimal("10000"), Decimal("7200"), Decimal("-2800"))
    assert reference_totals(secondary)["Mumbai"] == (0, 48000, 48000)


def test_command_rejects_workspace_collision_without_writing_data():
    existing = Workspace.objects.create(name="Human workspace", slug="seed-tiny-42-a")
    with pytest.raises(CommandError, match="slug is already in use"):
        call_command("seed_demo", profile="tiny", seed=42)
    assert Workspace.objects.get(pk=existing.pk).name == "Human workspace"
    assert not Workspace.objects.filter(slug="seed-tiny-42-b").exists()
    assert not m.Dataset.objects.exists()


def test_commands_seed_then_verify_tiny():
    seed_output = StringIO()
    call_command("seed_demo", profile="tiny", seed=42, stdout=seed_output)
    assert "Created: seed-tiny-42-a" in seed_output.getvalue()
    verify_output = StringIO()
    call_command("verify_demo", profile="tiny", seed=42, stdout=verify_output)
    assert "Verified seed-tiny-42-a" in verify_output.getvalue()


def test_workspace_foreign_key_rejects_cross_workspace_in_bulk(tiny):
    primary, secondary = tiny
    order = m.Order.objects.get(workspace=primary, reference="scenario-oct")
    variant = m.ProductVariant.objects.get(workspace=secondary, sku="scenario-electronics")
    with pytest.raises(IntegrityError, match="order_items_variant_workspace_fk"), transaction.atomic():
        m.OrderItem.objects.bulk_create([
            m.OrderItem(
                workspace=primary, order=order, variant=variant, category_slug="electronics",
                category_name="Electronics", quantity=1, unit_price=200,
            ),
        ])


def test_refund_cannot_cross_order_within_same_workspace(tiny):
    primary, _ = tiny
    payment = m.Payment.objects.get(workspace=primary, reference="scenario-payment")
    other_item = m.OrderItem.objects.get(workspace=primary, order__reference="scenario-oct")
    with pytest.raises(IntegrityError, match="refunds_order_item_workspace_fk"), transaction.atomic():
        m.Refund.objects.create(
            workspace=primary, order=payment.order, payment=payment, order_item=other_item,
            amount=100, status=m.FinanceStatus.SUCCEEDED, reference="wrong-order", recorded_at=local_date(12, 2),
        )


def test_order_cannot_reference_another_customers_address(tiny):
    primary, _ = tiny
    with pytest.raises(IntegrityError, match="orders_shipping_address_workspace_fk"), transaction.atomic():
        m.Order.objects.create(
            workspace=primary, customer=m.Customer.objects.get(workspace=primary, code="scenario-1"),
            shipping_address=m.Address.objects.get(workspace=primary, city="Delhi"), shipping_city="Delhi",
            reference="wrong-customer", placed_at=local_date(12, 2), status=m.Order.Status.COMPLETED,
        )


def test_order_and_line_snapshots_cannot_be_rewritten(tiny):
    primary, _ = tiny
    with pytest.raises(IntegrityError, match="snapshots are immutable"), transaction.atomic():
        m.Order.objects.filter(workspace=primary).update(shipping_city="Chennai")
    with pytest.raises(IntegrityError, match="snapshots are immutable"), transaction.atomic():
        m.OrderItem.objects.filter(workspace=primary).update(unit_price=0)


def test_verification_rejects_modified_refund_total(tiny):
    primary, _ = tiny
    m.Refund.objects.filter(workspace=primary, reference="scenario-refund-0").update(amount=10_000)
    with pytest.raises(CommandError, match="refunds exceed"):
        call_command("verify_demo", profile="tiny", seed=42)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("profile", "target"), [("demo", 25_000), ("full", 120_000)])
def test_expanded_profiles_populate_and_verify_all_tables(profile, target):
    datasets, created = seed_profile(profile, 42)
    assert created
    assert len(datasets[0].counts) == 35
    assert min(datasets[0].counts.values()) > 0
    total = sum(datasets[0].counts.values())
    assert 0.9 * target <= total <= 1.1 * target
    # Refresh planner statistics immediately after the test's full import.
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE")
    assert [dataset.pk for dataset in verify_profile(profile, 42)] == [dataset.pk for dataset in datasets]
    print(f"{profile}: {total:,} verified business rows in primary workspace")
