import json
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied

from apps.accounts.models import Membership, Workspace
from apps.analytics.gateway import AnalyticsTimeout, QueryResult
from apps.analytics.sql_validation import validate_query
from apps.assistant import workflow
from apps.assistant.providers import GenerationReply, ProviderRejected, ProviderUnavailable
from apps.assistant.runtime import Broker
from apps.commerce.demo.goldens import RANKED_ALL, RANKED_ELECTRONICS
from apps.commerce.demo.profiles import SNAPSHOT
from apps.commerce.demo.scenarios import create_references, seed_primary
from apps.commerce.models import Dataset


class StubBroker:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []
        self.embeddings = []

    def generate(self, request):
        self.requests.append(request)
        reply = next(self.responses)
        if isinstance(reply, Exception):
            raise reply
        return GenerationReply(json.dumps(reply))

    def embed_question(self, question):
        self.embeddings.append(question)
        return None


def plan(sql, *, claims=(), narrative=None, parameters=()):
    return {
        "route": "query", "sql": sql, "parameters": list(parameters), "claims": list(claims),
        "narrative": narrative, "clarification": None,
    }


@pytest.fixture
def dataset_workspace(demo):
    _, analyst, viewer, _, _ = demo
    workspace = Workspace.objects.create(name="Assistant dataset", slug="assistant-dataset", is_synthetic=True)
    Membership.objects.create(user=analyst, workspace=workspace, role=Membership.Role.ANALYST)
    Membership.objects.create(user=viewer, workspace=workspace, role=Membership.Role.VIEWER)
    Dataset.objects.create(workspace=workspace, profile="demo", seed=42, generator_version=1, snapshot=SNAPSHOT, counts={})
    seed_primary(workspace, create_references(workspace), expanded=True)
    return analyst, viewer, workspace


def ask(dataset_workspace, question, broker, **options):
    analyst, _, workspace = dataset_workspace
    return workflow.investigate(user_id=analyst.pk, workspace_id=workspace.pk, question=question, broker=broker, **options)


@pytest.mark.parametrize("question", [
    "Which three cities had the largest drop in net sales in November 2025 versus October 2025?",
    "Rank the biggest net sales declines by city from Oct 2025 to Nov 2025.",
    "Where did net sales fall most last month versus the previous month?",
])
def test_demonstration_routes_to_reviewed_metric_without_model(dataset_workspace, question):
    broker = StubBroker()
    result = ask(dataset_workspace, question, broker)
    assert result.status == "answered" and result.snapshot == SNAPSHOT and result.metric.id == "net_sales"
    assert [column for column in result.columns if column.startswith(("Oct", "Nov"))] == [
        "Oct 2025 net sales (INR)", "Nov 2025 net sales (INR)",
    ]
    assert tuple(row[:4] for row in result.rows) == RANKED_ALL
    assert not broker.requests and not broker.embeddings


def test_filters_and_ranking_clarification(dataset_workspace):
    broker = StubBroker()
    electronics = ask(dataset_workspace, "Which cities lost the most net sales in November versus October for Electronics only?", broker)
    assert tuple(row[:4] for row in electronics.rows) == RANKED_ELECTRONICS
    ambiguous = ask(dataset_workspace, "Best city", broker)
    assert ambiguous.status == "clarification"
    assert {value for value, _ in ambiguous.choices} == {"highest_net_sales", "largest_growth", "largest_decline"}
    clarified = ask(dataset_workspace, "Best city", broker, ranking="highest_net_sales")
    assert clarified.status == "answered"
    assert [row[2] for row in clarified.rows] == sorted((row[2] for row in clarified.rows), reverse=True)
    partial = ask(dataset_workspace, "Which city had the highest net sales this quarter?", broker)
    assert partial.status == "clarification"
    assert not broker.requests and not broker.embeddings


def test_one_correctable_read_then_evidence_derived_findings(dataset_workspace, order_catalog, monkeypatch):
    calls = []

    def execute(*, workspace_id, query, parameters, allowed_relations, allow_join, snapshot, timeout_seconds):
        calls.append(query)
        assert 0 < timeout_seconds <= 20
        assert workspace_id == dataset_workspace[2].pk and snapshot == SNAPSHOT
        assert allowed_relations == {"order_lines"} and not allow_join
        validate_query(query, parameters, allowed_relations=allowed_relations, allow_join=allow_join, snapshot=snapshot)
        return QueryResult(("line_count",), ((12,),), False, 10)

    monkeypatch.setattr(workflow, "execute_exploratory_query", execute)
    broker = StubBroker(
        plan("SELECT unknown_approved_name FROM reporting.order_lines"),
        plan(
            "SELECT COUNT(*) AS line_count FROM reporting.order_lines",
            claims=[{"row": 0, "column": "line_count", "value": "12"}], narrative="An unchecked external claim.",
        ),
    )
    answer = ask(dataset_workspace, "How many order lines are there?", broker)
    assert answer.status == "answered" and len(calls) == 2
    assert answer.rows == ((12,),) and answer.findings == ("Row 1, Line count: 12.",)
    repair_prompt = json.loads(broker.requests[1].messages[-1].content)
    assert "diagnostic" in repair_prompt
    assert "unknown_approved_name" not in broker.requests[1].messages[-1].content
    assert repair_prompt["relations"] == {"reporting.order_lines": ["city", "order_status"]}


@pytest.mark.parametrize("bad_plan, outcome", [
    (plan("SELECT COUNT(*) FROM reporting.refund_allocations"), "rejected"),
    (plan("SELECT COUNT(*) FROM public.orders"), "rejected"),
    (ProviderUnavailable(), "unavailable"),
    (ProviderRejected(), "rejected"),
])
def test_policy_and_provider_denials_are_not_repaired(dataset_workspace, order_catalog, bad_plan, outcome):
    broker = StubBroker(bad_plan)
    result = ask(dataset_workspace, "How many order lines are there?", broker)
    assert result.status == outcome and len(broker.requests) == 1


def test_exploration_reports_when_no_provider_is_configured(dataset_workspace, order_catalog):
    result = ask(dataset_workspace, "How many order lines are there?", Broker(()))

    assert result.status == "unavailable"
    assert result.failure_category == "provider_unavailable"
    assert "needs an AI provider" in result.message


def test_month_filters_must_match_even_if_the_result_rows_are_identical():
    sql = "SELECT DISTINCT o.city FROM reporting.order_lines o WHERE o.placed_at >= :start_1 AND o.placed_at < :end_1"
    assert workflow._matches_city_periods(sql, ["October"])
    assert not workflow._matches_city_periods(sql.replace("<", "<="), ["October"])
    assert not workflow._matches_city_periods(sql.replace("AND", "OR"), ["October"])
    assert not workflow._matches_city_periods(sql, ["October", "December"])


def test_monthly_report_survives_two_invalid_plans(dataset_workspace, order_catalog):
    broker = StubBroker({"incomplete": "private"}, plan("SELECT \ud800"))
    broker.has_live_generation = True
    answer = ask(dataset_workspace, "List all the cities in 2025 oct and 2025 nov", broker)
    assert answer.status == "answered" and answer.rows and answer.generated_sql is None
    assert "Showing the reviewed report" in answer.source_note
    assert len(broker.requests) == 2 and not broker.embeddings
    assert "private" not in broker.requests[1].messages[-1].content


def test_bound_status_plan_after_malformed_reply(dataset_workspace, order_catalog, monkeypatch):
    sql = "SELECT COUNT(*) AS line_count FROM reporting.order_lines WHERE order_status = :status"

    def execute(*, query, parameters, snapshot, **kwargs):
        assert parameters == {"status": "completed"}
        statement, _ = validate_query(query, parameters, snapshot=snapshot)
        return QueryResult(("line_count",), ((12,),), False, 10, statement)

    monkeypatch.setattr(workflow, "execute_exploratory_query", execute)
    broker = StubBroker({}, {"sql": sql, "parameters": [{"name": "status", "kind": "text", "value": "completed"}]})
    answer = ask(dataset_workspace, "How many completed order lines are there?", broker)
    assert answer.status == "answered" and answer.generated_sql == sql and "reporting_as_of" in answer.sql_template
    assert json.loads(answer.query_parameters) == {"status": "completed"}
    assert len(broker.requests) == 2 and broker.requests[0].max_output_tokens == 768
    assert "order_status = :status" in broker.requests[0].messages[0].content


def test_compact_plans_require_both_fields_and_reject_extras():
    assert workflow.decode_plan('{"sql":null,"parameters":[]}').sql is None
    for raw in ('{"sql":"SELECT city"}', '{"sql":"SELECT city","parameters":[],"extra":true}',
                '{"sql":null,"parameters":[],"sql":"SELECT city"}'):
        with pytest.raises(workflow.InvalidPlan):
            workflow.decode_plan(raw)


def test_timeout_and_unsupported_narrative_preserve_safety(dataset_workspace, order_catalog, monkeypatch):
    statement = "SELECT COUNT(*) AS line_count FROM reporting.order_lines"
    proposed = plan(statement, claims=[{"row": 0, "column": "line_count", "value": "90"}], narrative="90 unverified lines.")
    broker = StubBroker(proposed)
    monkeypatch.setattr(workflow, "execute_exploratory_query", lambda **_: QueryResult(("line_count",), ((Decimal("12"),),), False, 10))
    checked = ask(dataset_workspace, "How many order lines are there?", broker)
    assert checked.status == "answered" and checked.rows == ((Decimal("12"),),) and checked.findings == ()

    def time_out(**_):
        raise AnalyticsTimeout()

    monkeypatch.setattr(workflow, "execute_exploratory_query", time_out)
    broker = StubBroker(proposed)
    unavailable = ask(dataset_workspace, "How many order lines are there?", broker)
    assert unavailable.status == "unavailable" and len(broker.requests) == 1


def test_membership_is_checked_before_model_and_again_before_execution(dataset_workspace, order_catalog):
    analyst, viewer, workspace = dataset_workspace
    with pytest.raises(PermissionDenied):
        workflow.investigate(user_id=viewer.pk, workspace_id=workspace.pk, question="Best city", broker=StubBroker())

    class RevokedBroker(StubBroker):
        def generate(self, request):
            Membership.objects.filter(user=analyst, workspace=workspace).delete()
            return super().generate(request)

    broker = RevokedBroker(plan("SELECT COUNT(*) AS line_count FROM reporting.order_lines"))
    with pytest.raises(PermissionDenied):
        ask(dataset_workspace, "How many order lines are there?", broker)
    assert len(broker.requests) == 1
