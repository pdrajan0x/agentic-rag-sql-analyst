from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Exists, OuterRef, Q

from apps.commerce.models import Order, OrderItem, StockAlert

from .metrics import month_bounds


@dataclass(frozen=True)
class SalesChange:
    gross: Decimal
    discounts: Decimal
    refunds: Decimal
    net: Decimal

    @property
    def unexplained(self):
        return self.net - (self.gross - self.discounts - self.refunds)


def reconcile_sales(rows):
    return SalesChange(
        sum((row.current_gross - row.prior_gross for row in rows), Decimal(0)),
        sum((row.current_discounts - row.prior_discounts for row in rows), Decimal(0)),
        sum((row.current_refunds - row.prior_refunds for row in rows), Decimal(0)),
        sum((row.change for row in rows), Decimal(0)),
    )


def count_stock_alerts(*, workspace_id, prior_month, current_month, snapshot, category_slug, cities):
    prior_start, prior_end = month_bounds(prior_month)
    current_start, current_end = month_bounds(current_month)
    sold = OrderItem.objects.filter(
        workspace_id=workspace_id, variant_id=OuterRef("inventory__variant_id"),
        order__shipping_city=OuterRef("inventory__warehouse__city"), order__workspace_id=workspace_id,
        order__status=Order.Status.COMPLETED, order__placed_at__lte=snapshot,
    ).filter(
        Q(order__placed_at__gte=prior_start, order__placed_at__lt=prior_end)
        | Q(order__placed_at__gte=current_start, order__placed_at__lt=current_end)
    )
    if category_slug:
        sold = sold.filter(category_slug=category_slug)
    return StockAlert.objects.filter(
        workspace_id=workspace_id, inventory__workspace_id=workspace_id,
        inventory__warehouse__workspace_id=workspace_id, inventory__warehouse__city__in=cities,
        opened_at__lt=current_end, opened_at__lte=snapshot,
    ).filter(Q(resolved_at__isnull=True) | Q(resolved_at__gt=current_start)).filter(Exists(sold)).count()
