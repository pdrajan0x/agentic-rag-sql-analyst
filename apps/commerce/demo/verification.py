from collections import defaultdict
from decimal import Decimal

from django.db.models import F, Sum

from apps.commerce import models as m

from .goldens import (
    EXPANDED_LATE_APPROVALS, RANKED_ALL, RANKED_ELECTRONICS, TINY_LATE_APPROVALS, TINY_MUMBAI,
)
from .policy_sources import policy_sources
from .profiles import GENERATOR_VERSION, IST, PROFILES, SNAPSHOT, local_date
from .service import SeedError, validate_seed, workspace_counts


def verify_profile(profile_name, seed):
    validate_seed(seed)
    profile = PROFILES[profile_name]
    slugs = [profile.workspace_slug(seed, which) for which in ("a", "b")]
    datasets = {
        row.workspace.slug: row
        for row in m.Dataset.objects.select_related("workspace").filter(workspace__slug__in=slugs)
    }
    if set(datasets) != set(slugs):
        raise SeedError("Seed both synthetic workspaces before verification.")

    for slug in slugs:
        dataset = datasets[slug]
        if not dataset.workspace.is_synthetic or (
            dataset.profile, dataset.seed, dataset.generator_version, dataset.snapshot
        ) != (profile_name, seed, GENERATOR_VERSION, SNAPSHOT):
            raise SeedError(f"{slug}: dataset provenance mismatch.")
        actual_counts = workspace_counts(dataset.workspace)
        if actual_counts != dataset.counts:
            raise SeedError(f"{slug}: business counts do not match the seed manifest.")
        verify_relationships(dataset.workspace)
        verify_chronology(dataset.workspace)
        verify_finance(dataset.workspace)

    primary, secondary = (datasets[slug].workspace for slug in slugs)
    verify_scenarios(primary, secondary, profile.business_row_target > 0)
    if profile.business_row_target:
        counts = datasets[slugs[0]].counts
        if not all(counts.values()):
            raise SeedError("The primary workspace must populate every business table.")
        count = sum(counts.values())
        if not profile.business_row_target * 0.9 <= count <= profile.business_row_target * 1.1:
            raise SeedError("Total business row count is outside the expected profile range.")
    return [datasets[slug] for slug in slugs]


def verify_relationships(workspace):
    for model in m.BUSINESS_MODELS:
        rows = model.objects.filter(workspace=workspace)
        for field in model._meta.local_fields:
            target = field.related_model
            if target not in m.BUSINESS_MODELS:
                continue
            own_reference = target.objects.filter(workspace=workspace).values("pk")
            if rows.filter(**{f"{field.name}__isnull": False}).exclude(
                **{f"{field.name}__in": own_reference},
            ).exists():
                raise SeedError(f"{model._meta.db_table}.{field.name} has an out-of-scope or missing reference.")

    if m.Order.objects.filter(workspace=workspace).exclude(
        customer_id=F("shipping_address__customer_id"),
    ).exists():
        raise SeedError("Order shipping address belongs to another customer.")


def verify_chronology(workspace):
    checks = {
        "Order precedes account creation": m.Order.objects.filter(placed_at__lt=F("customer__joined_at")),
        "Payment precedes the order": m.Payment.objects.filter(recorded_at__lt=F("order__placed_at")),
        "Invoice precedes the order": m.Invoice.objects.filter(issued_at__lt=F("order__placed_at")),
        "Transaction precedes its payment": m.Transaction.objects.filter(recorded_at__lt=F("payment__recorded_at")),
        "Shipment precedes the order": m.Shipment.objects.filter(shipped_at__lt=F("order__placed_at")),
        "Tracking event outside shipment period": m.ShipmentTracking.objects.filter(
            occurred_at__gt=F("shipment__delivered_at"),
        ) | m.ShipmentTracking.objects.filter(occurred_at__lt=F("shipment__shipped_at")),
        "Return precedes delivery": m.ReturnRequest.objects.filter(
            submitted_at__lt=F("order_item__order__shipment__delivered_at"),
        ),
        "Ticket message precedes its ticket": m.TicketMessage.objects.filter(sent_at__lt=F("ticket__opened_at")),
    }
    for reason, rows in checks.items():
        if rows.filter(workspace=workspace).exists():
            raise SeedError(f"{reason}.")


def verify_finance(workspace):
    refunds = m.Refund.objects.filter(workspace=workspace)
    if refunds.exclude(order_id=F("payment__order_id")).exists() or refunds.exclude(
        order_id=F("order_item__order_id"),
    ).exists():
        raise SeedError("Refund references a payment and line from different orders.")
    if refunds.filter(recorded_at__lt=F("payment__recorded_at")).exists():
        raise SeedError("Refund precedes payment.")
    successful = refunds.filter(status=m.FinanceStatus.SUCCEEDED)
    if successful.exclude(payment__status=m.FinanceStatus.SUCCEEDED).exists():
        raise SeedError("Successful refund has no successful payment.")
    over_line = (
        successful.values("order_item_id", "order_item__quantity", "order_item__unit_price", "order_item__line_discount")
        .annotate(total=Sum("amount"))
        .filter(total__gt=F("order_item__quantity") * F("order_item__unit_price") - F("order_item__line_discount"))
    )
    over_payment = successful.values("payment_id", "payment__amount").annotate(total=Sum("amount")).filter(
        total__gt=F("payment__amount"),
    )
    if over_line.exists() or over_payment.exists():
        raise SeedError("Successful refunds exceed the associated line or payment amount.")


def reference_totals(workspace, category=None):
    lines = m.OrderItem.objects.filter(
        workspace=workspace, order__status=m.Order.Status.COMPLETED,
        order__placed_at__gte=local_date(10, 1, 0), order__placed_at__lt=local_date(12, 1, 0),
    )
    if category is not None:
        lines = lines.filter(category_slug=category)
    refund_amount = dict(
        m.Refund.objects.filter(
            workspace=workspace, order_item__in=lines, status=m.FinanceStatus.SUCCEEDED,
            recorded_at__lte=SNAPSHOT,
        ).values_list("order_item_id").annotate(total=Sum("amount"))
    )
    totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for line in lines.select_related("order"):
        month_index = line.order.placed_at.astimezone(IST).month - 10
        net_line = line.quantity * line.unit_price - line.line_discount - refund_amount.get(line.pk, 0)
        totals[line.order.shipping_city][month_index] += net_line
    return {
        city: (october, november, november - october)
        for city, (october, november) in totals.items()
    }


def ranked(totals):
    return tuple(sorted(
        ((city, *values) for city, values in totals.items() if values[2] < 0),
        key=lambda row: (row[3], row[0]),
    )[:3])


def verify_scenarios(primary, secondary, expanded):
    electronics = reference_totals(primary, "electronics")
    if electronics.get("Mumbai") != TINY_MUMBAI or reference_totals(secondary, "electronics").get("Mumbai") != (
        0, 48_000, 48_000,
    ):
        raise SeedError("Mumbai fixture does not match the independent workspace totals.")

    if expanded:
        if ranked(electronics) != RANKED_ELECTRONICS or ranked(reference_totals(primary)) != RANKED_ALL:
            raise SeedError("City rankings do not match the reviewed results.")
        months = set(m.Order.objects.filter(workspace=primary).dates("placed_at", "month"))
        if {month.month for month in months} != set(range(1, 13)):
            raise SeedError("Profile does not have orders in every month.")
        if not m.Shipment.objects.filter(workspace=primary, delivered_at__gt=F("promised_at")).exists():
            raise SeedError("Profile lacks a delayed delivery.")
        if not m.StockAlert.objects.filter(workspace=primary, inventory__on_hand=0, resolved_at__isnull=True).exists():
            raise SeedError("Profile lacks an open stock shortage.")

    if not m.Order.objects.filter(workspace=primary, status=m.Order.Status.CANCELLED).exists():
        raise SeedError("Profile lacks a cancelled order.")

    sources = list(policy_sources())
    delivery_day = local_date(11, 24).date()
    historical = [
        source for source in sources if source.document_id == "RET-ELEC" and source.effective_to
        and source.effective_from <= delivery_day < source.effective_to
    ]
    if len(sources) != 100 or [source.version for source in historical] != [2] or not any(
        source.document_id == "RET-ELEC" and source.effective_to and source.effective_to <= delivery_day
        for source in sources
    ):
        raise SeedError("Policy sources lack the expected historical coverage.")

    scenario_returns = m.ReturnRequest.objects.filter(
        workspace=primary, reference__startswith="scenario-", status=m.ReturnStatus.APPROVED,
    ).select_related("order_item__order__shipment")
    days = [
        (retrn.submitted_at.astimezone(IST).date()
         - retrn.order_item.order.shipment.delivered_at.astimezone(IST).date()).days
        for retrn in scenario_returns
    ]
    expected = EXPANDED_LATE_APPROVALS if expanded else TINY_LATE_APPROVALS
    if (sum(value > 7 for value in days), len(days)) != expected:
        raise SeedError("Approved electronics return fixture does not reconcile.")
