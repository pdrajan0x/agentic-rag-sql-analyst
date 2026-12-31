from datetime import timedelta
from types import SimpleNamespace

from apps.analytics.metrics import NET_SALES
from apps.analytics.sql_validation import validate_query
from apps.catalog.glossary import EFFECTIVE_FROM, METRICS, metric_search_text, reviewed_examples


def reporting_snapshot(*, refund_view=True, executable=True, reporting_pairs=(("line_id", "line_id"),)):
    return SimpleNamespace(
        entries=(
            {"key": "order_lines", "reporting_name": "reporting.order_lines"},
            {"key": "refund_allocations", "reporting_name": "reporting.refund_allocations" if refund_view else ""},
        ),
        joins=({
            "source_key": "refund_allocations",
            "target_key": "order_lines",
            "reporting_pairs": reporting_pairs,
            "executable": executable,
        },),
    )


def test_glossary_uses_approved_metric_and_only_relevant_index_text():
    metric = next(metric for metric in METRICS if metric.id == NET_SALES.id)
    assert (metric.version, metric.currency, metric.description) == (NET_SALES.version, NET_SALES.currency, NET_SALES.description)
    assert NET_SALES.description in metric_search_text("order_lines", effective_on=EFFECTIVE_FROM)
    assert not metric_search_text("suppliers", effective_on=EFFECTIVE_FROM)
    assert not metric_search_text("order_lines", effective_on=EFFECTIVE_FROM - timedelta(days=1))


def test_reviewed_examples_are_effective_and_pass_the_exploratory_sql_policy():
    snapshot = reporting_snapshot()
    assert reviewed_examples(snapshot, effective_on=EFFECTIVE_FROM - timedelta(days=1)) == ()
    examples = reviewed_examples(snapshot, effective_on=EFFECTIVE_FROM)
    assert {example.id for example in examples} == {
        "completed_lines_by_category", "successful_refunds_recorded_in_period", "net_sales_by_checkout_category",
        "count_lines", "count_completed_lines", "units_by_city", "units_sold_by_city", "refund_amount",
    }
    for example in examples:
        parameters = {parameter.name: parameter.sample for parameter in example.parameters}
        statement, bound = validate_query(example.sql, parameters)
        assert all(f"%({name})s" in statement for name in parameters)
        assert bound == parameters


def test_removing_a_relation_or_join_invalidates_its_examples():
    snapshot = reporting_snapshot(refund_view=False, executable=False)
    assert {example.id for example in reviewed_examples(snapshot, effective_on=EFFECTIVE_FROM)} == {
        "count_lines", "count_completed_lines", "units_by_city", "units_sold_by_city", "completed_lines_by_category",
    }
    snapshot = reporting_snapshot(reporting_pairs=(("wrong_key", "line_id"),))
    assert {example.id for example in reviewed_examples(snapshot, effective_on=EFFECTIVE_FROM)} == {
        "completed_lines_by_category", "successful_refunds_recorded_in_period",
        "count_lines", "count_completed_lines", "units_by_city", "units_sold_by_city", "refund_amount",
    }
