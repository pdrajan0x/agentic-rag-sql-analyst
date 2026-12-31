from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.db import connection
from django.utils.formats import number_format
from django.utils.timezone import is_aware

REPORT_TIME_ZONE = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class MetricDefinition:
    id: str
    version: int
    name: str
    currency: str
    description: str


NET_SALES = MetricDefinition(
    id="net_sales",
    version=1,
    name="Net sales",
    currency="INR",
    description=(
        "Completed order item sales, less line discounts and successful refunds recorded by the "
        "snapshot. Tax and shipping are excluded. Refunds belong to the original order month."
    ),
)


@dataclass(frozen=True)
class CityNetSalesRow:
    city: str
    prior_net_sales: Decimal
    current_net_sales: Decimal
    prior_line_count: int
    current_line_count: int
    prior_gross: Decimal
    current_gross: Decimal
    prior_discounts: Decimal
    current_discounts: Decimal
    prior_refunds: Decimal
    current_refunds: Decimal

    @property
    def change(self) -> Decimal:
        return self.current_net_sales - self.prior_net_sales

    @property
    def change_percent(self) -> Decimal | None:
        if self.prior_net_sales == 0:
            return None
        return ((self.change * 100) / self.prior_net_sales).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CityNetSalesComparison:
    metric: MetricDefinition
    prior_month: date
    current_month: date
    snapshot: datetime
    category_slug: str | None
    city: str | None
    rows: tuple[CityNetSalesRow, ...]

    def ranked_declines(self) -> tuple[CityNetSalesRow, ...]:
        return tuple(sorted(
            (row for row in self.rows if row.change < 0),
            key=lambda row: (row.change, row.city),
        )[:3])


NET_SALES_BY_CITY_SQL = """
WITH report AS (
    SELECT
        %s::bigint AS workspace_id,
        %s::timestamptz AS prior_start,
        %s::timestamptz AS prior_end,
        %s::timestamptz AS current_start,
        %s::timestamptz AS current_end,
        %s::timestamptz AS snapshot,
        %s::text AS category_slug,
        %s::text AS city
),
lines AS MATERIALIZED (
    SELECT
        item.id,
        sale.shipping_city AS city,
        sale.placed_at >= report.current_start AS is_current,
        item.quantity * item.unit_price AS gross,
        item.line_discount AS discounts
    FROM report
    JOIN orders AS sale ON sale.workspace_id = report.workspace_id
    JOIN order_items AS item ON item.order_id = sale.id AND item.workspace_id = report.workspace_id
    WHERE sale.status = 'completed'
      AND sale.placed_at <= report.snapshot
      AND (
        (sale.placed_at >= report.prior_start AND sale.placed_at < report.prior_end)
        OR (sale.placed_at >= report.current_start AND sale.placed_at < report.current_end)
      )
      AND (report.category_slug IS NULL OR item.category_slug = report.category_slug)
      AND (report.city IS NULL OR sale.shipping_city = report.city)
),
line_refunds AS (
    SELECT refund.order_item_id, SUM(refund.amount) AS amount
    FROM report
    JOIN refunds AS refund ON refund.workspace_id = report.workspace_id
    JOIN lines ON lines.id = refund.order_item_id
    WHERE refund.status = 'succeeded' AND refund.recorded_at <= report.snapshot
    GROUP BY refund.order_item_id
),
net_lines AS (
    SELECT lines.city, lines.is_current, lines.gross, lines.discounts,
        COALESCE(line_refunds.amount, 0) AS refunds,
        lines.gross - lines.discounts - COALESCE(line_refunds.amount, 0) AS net
    FROM lines
    LEFT JOIN line_refunds ON line_refunds.order_item_id = lines.id
)
SELECT
    city,
    COALESCE(SUM(net) FILTER (WHERE NOT is_current), 0) AS prior_net_sales,
    COALESCE(SUM(net) FILTER (WHERE is_current), 0) AS current_net_sales,
    COUNT(*) FILTER (WHERE NOT is_current) AS prior_line_count,
    COUNT(*) FILTER (WHERE is_current) AS current_line_count,
    COALESCE(SUM(gross) FILTER (WHERE NOT is_current), 0) AS prior_gross,
    COALESCE(SUM(gross) FILTER (WHERE is_current), 0) AS current_gross,
    COALESCE(SUM(discounts) FILTER (WHERE NOT is_current), 0) AS prior_discounts,
    COALESCE(SUM(discounts) FILTER (WHERE is_current), 0) AS current_discounts,
    COALESCE(SUM(refunds) FILTER (WHERE NOT is_current), 0) AS prior_refunds,
    COALESCE(SUM(refunds) FILTER (WHERE is_current), 0) AS current_refunds
FROM net_lines
GROUP BY city
ORDER BY city
"""


def month_bounds(month: date) -> tuple[datetime, datetime]:
    if not isinstance(month, date) or isinstance(month, datetime) or month.day != 1:
        raise ValueError("Report months must be calendar dates on the first of the month.")
    next_year = month.year + (month.month == 12)
    next_month = (month.month % 12) + 1
    return (
        datetime(month.year, month.month, 1, tzinfo=REPORT_TIME_ZONE),
        datetime(next_year, next_month, 1, tzinfo=REPORT_TIME_ZONE),
    )


def preceding_month(month: date) -> date:
    return (month - timedelta(days=1)).replace(day=1)


def inr(amount: Decimal, *, signed=False) -> str:
    absolute = abs(amount)
    decimals = 0 if absolute == absolute.to_integral_value() else 2
    prefix = "−" if amount < 0 else ("+" if signed and amount > 0 else "")
    return f"{prefix}₹{number_format(absolute, decimal_pos=decimals, force_grouping=True)}"


def compare_city_net_sales(
    *,
    workspace_id: int,
    prior_month: date,
    current_month: date,
    snapshot: datetime,
    category_slug: str | None = None,
    city: str | None = None,
) -> CityNetSalesComparison:
    prior_start, prior_end = month_bounds(prior_month)
    current_start, current_end = month_bounds(current_month)
    if prior_start >= current_start:
        raise ValueError("The comparison month must precede the report month.")
    if not isinstance(snapshot, datetime) or not is_aware(snapshot):
        raise ValueError("The data snapshot must include a timezone.")

    with connection.cursor() as cursor:
        cursor.execute(NET_SALES_BY_CITY_SQL, (
            workspace_id, prior_start, prior_end, current_start, current_end, snapshot, category_slug, city,
        ))
        rows = tuple(CityNetSalesRow(*row) for row in cursor.fetchall())
    return CityNetSalesComparison(
        metric=NET_SALES,
        prior_month=prior_month,
        current_month=current_month,
        snapshot=snapshot,
        category_slug=category_slug,
        city=city,
        rows=rows,
    )
