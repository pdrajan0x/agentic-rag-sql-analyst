import json
from datetime import datetime

import pytest

from apps.analytics.sql_validation import CorrectableQuery, InvalidQuery
from apps.assistant.plans import InvalidPlan
from apps.assistant.providers import CloudflareProvider, GroqProvider
from apps.assistant.sql_generation import SqlTask, checked_sql, generation_request, resolve_sql_task
from apps.assistant.metric_routing import ClarificationNeeded
from apps.commerce.demo.service import seed_profile


def check(sql, task):
    return checked_sql(sql, task, allowed=task.sources, allow_join=len(task.sources) > 1)


LINES = SqlTask(frozenset({"order_lines"}), {}, (), (), "COUNT(*)")
SQL = "SELECT COUNT(*) AS line_count FROM reporting.order_lines"


@pytest.mark.parametrize("bad", [
    "Here is the query: " + SQL, "not sql" + SQL, SQL + "\n-- explanation", SQL + " /* notes */",
    "~~~sql\n" + SQL + "\n~~~", json.dumps({"sql": SQL, "parameters": []}),
    SQL + "; SELECT 1", "DELETE FROM reporting.order_lines", SQL + " WHERE city = 'Mumbai'",
    "SELECT COUNT(*) FROM public.orders", "SELECT COUNT(*) FROM reporting.refund_allocations",
    "SELECT SUM(quantity) FROM reporting.order_lines", SQL + " WHERE quantity > 3",
    SQL + " GROUP BY city", SQL + " LIMIT 10", SQL + " FOR UPDATE",
])
def test_mixed_wrong_and_disallowed_replies_cannot_produce_a_query(bad):
    with pytest.raises((InvalidPlan, InvalidQuery)):
        check(bad, LINES)


def test_both_live_providers_request_plain_sql_only(order_catalog):
    from apps.assistant import workflow
    context = workflow.search_catalog(executable_only=True)
    request = generation_request("How many order lines are there?", datetime.now(), context, None, LINES)
    for client in (CloudflareProvider("c" * 32, "dummy", free_verified=True), GroqProvider("dummy", free_verified=True)):
        payload = json.loads(client._body(request))
        assert "response_format" not in payload and "Raw SQL only" in payload["messages"][0]["content"]
    assert check(SQL + ";", LINES).sql == SQL
    assert check("SELECT NULL WHERE FALSE", LINES).sql is None


@pytest.fixture
def dataset(db):
    return seed_profile("tiny", 42)[0][0]


def test_filters_are_resolved_by_workspace_and_must_survive_in_the_query(dataset):
    task = resolve_sql_task("How many completed electronics order lines in Mumbai in October 2025?", dataset)
    sql = SQL + (
        " WHERE city = :city AND order_status = :status AND category_slug = :category"
        " AND placed_at >= :period_start AND placed_at < :period_end"
    )
    plan = check(sql, task)
    assert plan.parameters == {
        "city": "Mumbai", "status": "completed", "category": "electronics",
        "period_start": datetime.fromisoformat("2025-10-01T00:00:00+05:30"),
        "period_end": datetime.fromisoformat("2025-11-01T00:00:00+05:30"),
    }
    for wrong in (SQL, sql.replace("AND", "OR"), sql.replace("<", "<="), sql.replace(":status", ":city"),
                  sql.replace("city =", "category_slug ="), sql.replace("COUNT(*)", "SUM(quantity)")):
        with pytest.raises(CorrectableQuery):
            check(wrong, task)


def test_grouped_units_and_refund_totals(dataset):
    task = resolve_sql_task("How many units were sold by city?", dataset)
    sql = "SELECT city, SUM(quantity) AS units FROM reporting.order_lines WHERE order_status = :status GROUP BY city"
    assert check(sql, task).parameters == {"status": "completed"}
    with pytest.raises(CorrectableQuery):
        check(sql.replace("SUM(quantity)", "COUNT(*)"), task)
    refunds = resolve_sql_task("Total refunds for November 2025", dataset)
    assert check("SELECT SUM(amount) FROM reporting.refund_allocations WHERE recorded_at >= :period_start "
                 "AND recorded_at < :period_end", refunds).parameters["period_start"].month == 11


def test_net_sales_preaggregates_allocations_before_join(dataset):
    task = resolve_sql_task("Show net sales by category", dataset)
    outer = ("SELECT o.category_slug, SUM(o.quantity * o.unit_price - o.line_discount - COALESCE(r.refunded, 0)) AS net "
             "FROM reporting.order_lines o LEFT JOIN credits r ON o.line_id = r.line_id "
             "WHERE o.order_status = :status GROUP BY o.category_slug")
    sql = "WITH credits AS (SELECT line_id, SUM(amount) AS refunded FROM reporting.refund_allocations GROUP BY line_id) " + outer
    assert check(sql, task).parameters == {"status": "completed"}
    for bad in (sql.replace("LEFT JOIN", "JOIN"), sql.replace("SUM(amount)", "MAX(amount)"),
                outer.replace("credits", "reporting.refund_allocations").replace("r.refunded", "r.amount")):
        with pytest.raises(InvalidQuery):
            check(bad, task)


def test_insufficient_scope_requests_clarification(dataset):
    for question in ("How many orders in October?", "How many pending and completed lines?",
                     "How many order lines in Unknownville?", "Count failed refunds", "Show customers",
                     "Count lines in 2025-02-30", "How many lines by month?", "How many suppliers?"):
        with pytest.raises(ClarificationNeeded):
            resolve_sql_task(question, dataset)
