from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from apps.accounts.models import Workspace
from apps.analytics.metrics import compare_city_net_sales
from apps.commerce import models as m
from apps.commerce.demo.goldens import RANKED_ALL, RANKED_ELECTRONICS
from apps.commerce.demo.profiles import IST, SNAPSHOT, local_date
from apps.commerce.demo.scenarios import checkout, create_references, seed_primary
from apps.commerce.demo.service import seed_profile

OCTOBER = date(2025, 10, 1)
NOVEMBER = date(2025, 11, 1)

pytestmark = pytest.mark.django_db


def compare(workspace, **filters):
    options = {"prior_month": OCTOBER, "current_month": NOVEMBER, "snapshot": SNAPSHOT, **filters}
    return compare_city_net_sales(workspace_id=workspace.pk, **options)


def test_tiny_report_reconciles_refund_allocations_and_isolates_workspaces():
    datasets, _ = seed_profile("tiny", 42)
    primary, secondary = (dataset.workspace for dataset in datasets)
    result = compare(primary, category_slug="electronics")
    assert len(result.rows) == 1
    row = result.rows[0]
    assert row.city == "Mumbai"
    assert (row.prior_net_sales, row.current_net_sales) == (Decimal("10000"), Decimal("7200"))
    assert (row.prior_line_count, row.current_line_count) == (1, 2)
    assert (row.change, row.change_percent) == (Decimal("-2800"), Decimal("-28"))
    secondary_row, = compare(secondary, city="Mumbai").rows
    assert (secondary_row.prior_net_sales, secondary_row.current_net_sales) == (0, 48000)
    assert secondary_row.change_percent is None
    assert len(compare(primary, city="Delhi").rows) == 0


def test_category_filter_recomputes_the_three_largest_declines():
    workspace = Workspace.objects.create(slug="ranked-scenario", name="Ranked scenario")
    seed_primary(workspace, create_references(workspace), expanded=True)

    for category, expected in ((None, RANKED_ALL), ("electronics", RANKED_ELECTRONICS)):
        result = compare(workspace, category_slug=category)
        calculated = tuple(
            (row.city, row.prior_net_sales, row.current_net_sales, row.change)
            for row in result.ranked_declines()
        )
        assert calculated == expected


def test_missing_months_are_zero_and_equal_declines_sort_by_city():
    workspace = Workspace.objects.create(slug="attendance", name="Attendance")
    refs = create_references(workspace)
    for city in ("Pune", "Chennai"):
        checkout(workspace, refs, city=city, category="electronics", month=10, tag=city, prices=[1000])
    checkout(workspace, refs, city="Delhi", category="electronics", month=11, tag="Delhi", prices=[2000])

    result = compare(workspace)
    assert [row.city for row in result.ranked_declines()] == ["Chennai", "Pune"]
    for row in result.ranked_declines():
        assert (row.current_net_sales, row.current_line_count, row.change_percent) == (0, 0, -100)
    rising = next(row for row in result.rows if row.city == "Delhi")
    assert (rising.prior_line_count, rising.prior_net_sales, rising.change_percent) == (0, 0, None)


def test_discount_and_snapshot_preserve_true_zero_sales():
    workspace = Workspace.objects.create(slug="fully-refunded", name="Fully refunded")
    refs = create_references(workspace)
    order = m.Order.objects.create(
        workspace=workspace, customer=refs.customers["Mumbai"], shipping_address=refs.addresses["Mumbai"],
        shipping_city="Mumbai", reference="discount", placed_at=local_date(11, 20), status=m.Order.Status.COMPLETED,
    )
    line = m.OrderItem.objects.create(
        workspace=workspace, order=order, variant=refs.variants["electronics"],
        category_slug="electronics", category_name="Electronics",
        quantity=2, unit_price=500, line_discount=100,
    )
    payment = m.Payment.objects.create(
        workspace=workspace, order=order, reference="payment", amount=900,
        status=m.FinanceStatus.SUCCEEDED, recorded_at=order.placed_at,
    )
    m.Refund.objects.bulk_create([
        m.Refund(
            workspace=workspace, order=order, payment=payment, order_item=line, reference=reference, amount=amount,
            status=m.FinanceStatus.SUCCEEDED, recorded_at=timestamp,
        )
        for reference, amount, timestamp in (
            ("at-snapshot", 900, SNAPSHOT),
            ("after-snapshot", 50, SNAPSHOT + timedelta(seconds=1)),
        )
    ])

    before, = compare(workspace, snapshot=SNAPSHOT - timedelta(seconds=1)).rows
    assert before.current_net_sales == 900
    at_snapshot, = compare(workspace).rows
    assert at_snapshot.current_net_sales == 0
    assert at_snapshot.current_line_count == 1
    assert at_snapshot.change_percent is None


def test_calendar_month_boundary_is_in_kolkata_and_future_orders_are_excluded():
    workspace = Workspace.objects.create(slug="month-boundary", name="Month boundary")
    refs = create_references(workspace)
    boundary = datetime(2025, 11, 1, tzinfo=IST)
    for index, (placed, price) in enumerate((
        (boundary - timedelta(seconds=1), 400), (boundary, 500),
        (boundary + timedelta(seconds=1), 700),
    )):
        order = m.Order.objects.create(
            workspace=workspace, customer=refs.customers["Mumbai"], shipping_address=refs.addresses["Mumbai"],
            shipping_city="Mumbai", reference=f"boundary-{index}", placed_at=placed, status=m.Order.Status.COMPLETED,
        )
        m.OrderItem.objects.create(
            workspace=workspace, order=order, variant=refs.variants["electronics"],
            category_slug="electronics", category_name="Electronics", quantity=1, unit_price=price,
        )
    row, = compare(workspace, snapshot=boundary.astimezone(timezone.utc)).rows
    assert (row.prior_net_sales, row.current_net_sales) == (400, 500)


@pytest.mark.parametrize("filters", [
    {"prior_month": NOVEMBER},
    {"prior_month": date(2025, 10, 2)},
    {"snapshot": datetime(2025, 12, 1)},
])
def test_rejects_invalid_periods_and_naive_snapshot(filters):
    with pytest.raises(ValueError):
        compare_city_net_sales(
            workspace_id=1,
            **{"prior_month": OCTOBER, "current_month": NOVEMBER, "snapshot": SNAPSHOT, **filters},
        )
