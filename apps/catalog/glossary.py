"""Versioned definitions and examples reviewed for the reporting boundary."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from django.utils.timezone import localdate

from apps.analytics.metrics import NET_SALES, REPORT_TIME_ZONE
from apps.analytics.sql_validation import InvalidQuery, validate_query

if TYPE_CHECKING:
    from .inspection import CatalogSnapshot


EFFECTIVE_FROM = date(2026, 12, 31)


@dataclass(frozen=True)
class GlossaryMetric:
    id: str
    version: int
    effective_from: date
    name: str
    description: str
    currency: str
    aliases: tuple[str, ...]
    entry_keys: tuple[str, ...]


METRICS = (
    GlossaryMetric(
        id="gross_item_sales",
        version=1,
        effective_from=EFFECTIVE_FROM,
        name="Gross item sales",
        description="Sum of quantity times unit price for completed order lines, before discounts and refunds.",
        currency="INR",
        aliases=("gross sales", "sales before discounts", "gross item revenue"),
        entry_keys=("order_lines",),
    ),
    GlossaryMetric(
        id=NET_SALES.id,
        version=NET_SALES.version,
        effective_from=EFFECTIVE_FROM,
        name=NET_SALES.name,
        description=NET_SALES.description,
        currency=NET_SALES.currency,
        aliases=("sales after refunds", "net item revenue", "discount and refund adjusted sales"),
        entry_keys=("order_lines", "refund_allocations"),
    ),
    GlossaryMetric(
        id="city_sales_change",
        version=1,
        effective_from=EFFECTIVE_FROM,
        name="City net sales change",
        description=(
            "Current period net sales minus prior period net sales by checkout shipping city. "
            "Use Asia/Kolkata reporting periods, and use zero for a city missing from one period. "
            "Rank declines from most negative, break ties by city name and omit the percentage for a zero baseline."
        ),
        currency="INR",
        aliases=("city decline", "city sales comparison", "monthly city change"),
        entry_keys=("order_lines", "refund_allocations"),
    ),
)


def metric_search_text(entry_key: str, *, effective_on: date | None = None) -> str:
    effective_on = effective_on or localdate()
    return " ".join(
        " ".join((metric.name, metric.description, *metric.aliases))
        for metric in METRICS
        if entry_key in metric.entry_keys and metric.effective_from <= effective_on
    )


@dataclass(frozen=True)
class ExampleParameter:
    name: str
    description: str
    sample: str | datetime


@dataclass(frozen=True)
class ReviewedExample:
    id: str
    version: int
    effective_from: date
    question: str
    sql: str
    parameters: tuple[ExampleParameter, ...]
    entry_keys: tuple[str, ...]
    joins: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = ()


PERIOD_START = ExampleParameter(
    "period_start", "Inclusive start of the reporting period.", datetime(2025, 4, 1, tzinfo=REPORT_TIME_ZONE),
)
PERIOD_END = ExampleParameter(
    "period_end", "Exclusive end of the reporting period.", datetime(2025, 5, 1, tzinfo=REPORT_TIME_ZONE),
)
SNAPSHOT = ExampleParameter("snapshot", "Inclusive as-of timestamp.", datetime(2025, 5, 10, tzinfo=REPORT_TIME_ZONE))
COMPLETED = ExampleParameter("order_status", "Completion state for recognized sales.", "completed")

EXAMPLES = (
    ReviewedExample(
        id="count_lines", version=1, effective_from=EFFECTIVE_FROM,
        question="How many order lines are there?",
        sql="SELECT COUNT(*) AS line_count FROM reporting.order_lines",
        parameters=(), entry_keys=("order_lines",),
    ),
    ReviewedExample(
        id="count_completed_lines", version=1, effective_from=EFFECTIVE_FROM,
        question="How many completed order lines are there?",
        sql="SELECT COUNT(*) AS line_count FROM reporting.order_lines WHERE order_status = :status",
        parameters=(ExampleParameter("status", COMPLETED.description, COMPLETED.sample),), entry_keys=("order_lines",),
    ),
    ReviewedExample(
        id="units_by_city", version=1, effective_from=EFFECTIVE_FROM,
        question="How many units by shipping city?",
        sql="SELECT city, SUM(quantity) AS units FROM reporting.order_lines GROUP BY city ORDER BY city",
        parameters=(), entry_keys=("order_lines",),
    ),
    ReviewedExample(
        id="units_sold_by_city", version=1, effective_from=EFFECTIVE_FROM,
        question="How many units were sold by city?",
        sql="SELECT city, SUM(quantity) AS units FROM reporting.order_lines WHERE order_status = :status GROUP BY city ORDER BY city",
        parameters=(ExampleParameter("status", COMPLETED.description, COMPLETED.sample),), entry_keys=("order_lines",),
    ),
    ReviewedExample(
        id="refund_amount", version=1, effective_from=EFFECTIVE_FROM,
        question="What is the total amount of successful refunds?",
        sql="SELECT COALESCE(SUM(amount), 0) AS refunded FROM reporting.refund_allocations",
        parameters=(), entry_keys=("refund_allocations",),
    ),
    ReviewedExample(
        id="completed_lines_by_category",
        version=1,
        effective_from=EFFECTIVE_FROM,
        question="How many completed order lines did each checkout category have during the selected date range?",
        sql="""
            SELECT category_slug, COUNT(*) AS completed_lines
            FROM reporting.order_lines
            WHERE order_status = :order_status AND placed_at >= :period_start AND placed_at < :period_end
              AND placed_at <= :snapshot
            GROUP BY category_slug
            ORDER BY completed_lines DESC, category_slug
        """.strip(),
        parameters=(PERIOD_START, PERIOD_END, SNAPSHOT, COMPLETED),
        entry_keys=("order_lines",),
    ),
    ReviewedExample(
        id="successful_refunds_recorded_in_period",
        version=1,
        effective_from=EFFECTIVE_FROM,
        question="What value of successful refund allocations was recorded during the selected date range?",
        sql="""
            SELECT COALESCE(SUM(amount), 0) AS recorded_refunds
            FROM reporting.refund_allocations
            WHERE recorded_at >= :period_start AND recorded_at < :period_end AND recorded_at <= :snapshot
        """.strip(),
        parameters=(PERIOD_START, PERIOD_END, SNAPSHOT),
        entry_keys=("refund_allocations",),
    ),
    ReviewedExample(
        id="net_sales_by_checkout_category",
        version=1,
        effective_from=EFFECTIVE_FROM,
        question="What were net sales for each checkout category during the selected date range?",
        sql="""
            WITH refunds_by_line AS (
                SELECT line_id, SUM(amount) AS refunded
                FROM reporting.refund_allocations
                WHERE recorded_at <= :snapshot
                GROUP BY line_id
            )
            SELECT o.category_slug,
                   SUM(o.quantity * o.unit_price - o.line_discount - COALESCE(r.refunded, 0)) AS net_sales
            FROM reporting.order_lines AS o
            LEFT JOIN refunds_by_line AS r ON o.line_id = r.line_id
            WHERE o.order_status = :order_status AND o.placed_at >= :period_start AND o.placed_at < :period_end
              AND o.placed_at <= :snapshot
            GROUP BY o.category_slug
            ORDER BY net_sales DESC, o.category_slug
        """.strip(),
        parameters=(PERIOD_START, PERIOD_END, SNAPSHOT, COMPLETED),
        entry_keys=("order_lines", "refund_allocations"),
        joins=(("refund_allocations", "order_lines", (("line_id", "line_id"),)),),
    ),
)


def reviewed_examples(snapshot: "CatalogSnapshot", *, effective_on: date | None = None) -> tuple[ReviewedExample, ...]:
    """Select current examples from a fresh, verified catalog snapshot."""
    effective_on = effective_on or localdate()
    ready_entries = {
        entry["key"] for entry in snapshot.entries if entry["reporting_name"] == f"reporting.{entry['key']}"
    }
    ready_joins = {
        (join["source_key"], join["target_key"], tuple(map(tuple, join["reporting_pairs"])))
        for join in snapshot.joins if join["executable"]
    }
    examples = []
    for example in EXAMPLES:
        if example.effective_from > effective_on:
            continue
        if not ready_entries.issuperset(example.entry_keys) or not ready_joins.issuperset(example.joins):
            continue
        try:
            validate_query(example.sql, {parameter.name: parameter.sample for parameter in example.parameters})
        except InvalidQuery:
            continue
        examples.append(example)
    return tuple(examples)
