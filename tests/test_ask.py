import json
from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Membership
from apps.analytics.gateway import QueryResult
from apps.analytics.sql_validation import validate_query
from apps.assistant.providers import (
    CLOUDFLARE_EMBEDDING_MODEL, CLOUDFLARE_GENERATION_MODEL, GROQ_GENERATION_MODEL, CloudflareProvider, ProviderTimeout,
)
from apps.assistant.quota import QuotaLimits, open_circuit, reserve
from apps.assistant.runtime import Attempt, Broker, ProviderSlot, VerifiedAccount
from apps.catalog.glossary import EXAMPLES
from apps.commerce.demo.service import seed_profile
from apps.commerce.models import Order
from apps.workspace.views import _analysis_sources


QUESTION = "Which cities had the biggest decline in net sales in November 2025 versus October 2025?"


@pytest.fixture
def ask_workspace(demo):
    datasets, _ = seed_profile("tiny", 42)
    dataset = datasets[0]
    Membership.objects.create(workspace=dataset.workspace, user=demo[1], role=Membership.Role.ANALYST)
    return dataset


def select_ask_workspace(client, user, dataset):
    client.force_login(user)
    client.post(reverse("workspace:workspaces"), {"workspace": dataset.workspace.slug})
    return reverse("workspace:ask")


def test_question_post_requires_csrf_and_binds_workspace_server_side(demo, ask_workspace):
    client = Client(enforce_csrf_checks=True)
    client.force_login(demo[1])
    route = reverse("workspace:ask")
    assert client.post(route, {"question": QUESTION}).status_code == 403
    client.get(route)
    csrf = client.cookies["csrftoken"].value
    response = client.post(reverse("workspace:workspaces"), {
        "workspace": ask_workspace.workspace.slug, "csrfmiddlewaretoken": csrf,
    })
    assert response.status_code == 302
    response = client.post(route, {
        "question": QUESTION, "workspace_id": ask_workspace.workspace_id + 1, "csrfmiddlewaretoken": csrf,
    }, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    html = response.content.decode()
    assert html.startswith('<div id="ask-panel"')
    assert "Mumbai" in html and "7,200" in html and "2,800" in html
    assert "48,000" not in html and "Reviewed query" in html
    assert "no-store" in response.headers["Cache-Control"]


def test_ranking_clarification_and_outage_fallback(demo, ask_workspace, client, settings):
    route = select_ask_workspace(client, demo[1], ask_workspace)
    clarification = client.post(route, {"question": "Best city?"})
    assert "How should I rank the cities?" in clarification.content.decode()
    assert "Highest net sales" in clarification.content.decode()
    answer = client.post(route, {"question": "Best city?", "ranking": "highest_net_sales"})
    assert answer.status_code == 200
    assert "Mumbai" in answer.content.decode()

    settings.AI_FAKE_ENABLED = False
    direct = client.post(route, {"question": QUESTION})
    assert "7,200" in direct.content.decode()
    assert client.get(reverse("workspace:net_sales")).status_code == 200


def test_answer_source_distinguishes_generation_search_and_fallback():
    search = Attempt("cloudflare", CLOUDFLARE_EMBEDDING_MODEL, "completed")
    missed = Attempt("cloudflare", CLOUDFLARE_EMBEDDING_MODEL, "embedding unavailable")
    success = Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "completed")
    failure = Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "invalid response")
    limited = Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "rate limited")
    fallback = Attempt("groq", GROQ_GENERATION_MODEL, "completed")
    fake = Attempt("fake", "fake:analysis:v1", "completed")
    assert _analysis_sources([], [])["model"] == "No AI call"
    assert _analysis_sources([search], [])["model"] == "AI search only"
    assert _analysis_sources([missed], [])["model"] == "AI search unavailable"
    assert _analysis_sources([search, success], [])["model"].startswith("Live AI")
    assert _analysis_sources([search, failure], [])["model"] == "AI search completed · Invalid AI response"
    assert _analysis_sources([limited, fallback], [])["model"] == f"Live AI · Groq · {GROQ_GENERATION_MODEL}"
    assert _analysis_sources([success, failure], [])["model"].endswith(" · Invalid AI response")
    assert _analysis_sources([fake], [])["model"] == "Offline test model"


@pytest.mark.parametrize("outcome, label", [
    ("invalid response", "Invalid AI response"),
    ("rejected", "AI request rejected"),
    ("quota", "Free AI quota reached"),
    ("quota unavailable", "AI quota check unavailable"),
    ("rate limited", "AI rate limit reached"),
    ("timed out", "AI request timed out"),
    ("circuit", "AI provider temporarily paused"),
    ("unavailable", "AI provider unavailable"),
])
def test_disabled_fallback_preserves_provider_status(outcome, label):
    primary = Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, outcome)
    disabled = Attempt("groq", GROQ_GENERATION_MODEL, "unavailable")
    assert _analysis_sources([primary, disabled], [])["model"] == label


@pytest.mark.django_db(transaction=True)
def test_ask_reports_truncated_cloudflare_reply(demo, ask_workspace, order_catalog, client, monkeypatch):
    def truncated_reply(*args, **kwargs):
        return {
            "choices": [{"finish_reason": "length", "message": {"content": "partial-plan"}}],
            "usage": {"prompt_tokens": 443, "completion_tokens": 512},
        }

    account = "a" * 32
    provider = CloudflareProvider(account, "test-key", free_verified=True, transport=truncated_reply)
    broker = Broker((ProviderSlot(provider, VerifiedAccount(account)),))
    monkeypatch.setattr("apps.workspace.views.start_broker", lambda **kwargs: broker)
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "How many order lines are there?"}, HTTP_HX_REQUEST="true")
    assert response.context["answer"].status == "rejected"
    assert broker.generation_calls == 2
    assert broker.attempts == [Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "invalid response", 443, 512)] * 2
    assert b"Invalid AI response" in response.content
    assert b"No AI response" not in response.content and b"partial-plan" not in response.content


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("city", ["Mumbai", "Incorrect"])
def test_monthly_ai_sql_and_independent_order_check(demo, ask_workspace, order_catalog, client, monkeypatch, city):
    sql = (
        "SELECT DISTINCT city FROM reporting.order_lines "
        "WHERE (placed_at >= :start_1 AND placed_at < :end_1) "
        "OR (placed_at >= :start_2 AND placed_at < :end_2) ORDER BY city"
    )
    prompts = []

    def reply(*args, **kwargs):
        request = json.loads(kwargs["body"])
        prompts.append(request["messages"][-1]["content"])
        assert "response_format" not in request and "Raw SQL only" in request["messages"][0]["content"]
        content = "incomplete-private" if len(prompts) == 1 else sql
        return {"choices": [{"message": {"content": content}}]}

    def execute(*, query, parameters, allowed_relations, allow_join, snapshot, **kwargs):
        assert allowed_relations == {"order_lines"} and not allow_join
        assert parameters["start_1"].isoformat() == "2025-10-01T00:00:00+05:30"
        assert parameters["end_2"].isoformat() == "2025-12-01T00:00:00+05:30"
        statement, _ = validate_query(query, parameters, allowed_relations=allowed_relations, snapshot=snapshot)
        return QueryResult(("city",), ((city,),), False, 5, statement, "test")

    account = "c" * 32
    provider = CloudflareProvider(account, "test-key", free_verified=True, transport=reply)
    broker = Broker((ProviderSlot(provider, VerifiedAccount(account)),))
    monkeypatch.setattr("apps.workspace.views.start_broker", lambda **kwargs: broker)
    monkeypatch.setattr("apps.assistant.workflow.execute_exploratory_query", execute)
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "List all the cities in 2025 oct and 2025 nov"}, HTTP_HX_REQUEST="true")
    answer = response.context["answer"]
    assert len(prompts) == 2 and "diagnostic" in prompts[1] and "incomplete-private" not in prompts[1]
    assert answer.status == "answered" and answer.rows == (("Mumbai", 1, 2),)
    assert ("matches the order records" if city == "Mumbai" else "did not match") in answer.source_note
    if city != "Mumbai":
        assert answer.generated_sql is None and answer.sql_template is None and answer.query_parameters is None
        assert b"AI-generated SQL" not in response.content and b"Incorrect" not in response.content
        return
    assert answer.generated_sql == sql and "reporting_as_of" in answer.sql_template
    assert b"AI-generated SQL" in response.content and b"Executed SQL" in response.content
    assert b"Filter values" in response.content and b"2025-10-01 00:00:00+05:30" in response.content
    assert b"placed_at &lt; :end_2" in response.content and b"incomplete-private" not in response.content
    run = response.context["investigation_run"]
    trace = run.technical_trace.details
    assert "SELECT DISTINCT city" in trace["generated_sql"] and "start_1" not in trace["generated_sql"]
    evidence = client.get(reverse("workspace:run_evidence", args=[run.pk]))
    assert b"AI-generated SQL" in evidence.content and b"start_1" not in evidence.content


@pytest.mark.django_db(transaction=True)
def test_provider_timeout_runs_only_a_matching_reviewed_example(demo, ask_workspace, order_catalog, client, monkeypatch):
    from dataclasses import replace
    from apps.assistant import workflow

    context = replace(workflow.search_catalog(executable_only=True), examples=EXAMPLES)
    monkeypatch.setattr(workflow, "search_catalog", lambda **kwargs: context)
    calls = []

    def timeout(*args, **kwargs):
        raise ProviderTimeout()

    def execute(*, query, parameters, snapshot, **kwargs):
        calls.append(query)
        assert parameters == {"status": "completed"}
        statement, _ = validate_query(query, parameters, snapshot=snapshot)
        return QueryResult(("lines",), ((3,),), False, 5, statement, "test")

    account = "e" * 32
    provider = CloudflareProvider(account, "test-key", free_verified=True, transport=timeout)
    monkeypatch.setattr("apps.workspace.views.start_broker", lambda **kwargs: Broker((
        ProviderSlot(provider, VerifiedAccount(account)),
    )))
    monkeypatch.setattr(workflow, "execute_exploratory_query", execute)
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "How many completed order lines are there?"}, HTTP_HX_REQUEST="true")
    answer = response.context["answer"]
    assert answer.status == "answered" and answer.generated_sql is None
    assert answer.reviewed_sql == calls[0] and "order_status = :status" in calls[0]
    assert b"Reviewed SQL" in response.content and b"AI-generated SQL" not in response.content
    assert b"AI request timed out" in response.content
    filtered = client.post(route, {"question": "How many completed order lines in Mumbai?"})
    assert filtered.context["answer"].status == "unavailable" and len(calls) == 1


@pytest.mark.django_db(transaction=True)
def test_raw_sql_retries_missing_status_before_execution(demo, ask_workspace, order_catalog, client, monkeypatch):
    sql = "SELECT COUNT(*) AS lines FROM reporting.order_lines WHERE order_status = :status"
    requests, executions = [], []

    def reply(*args, **kwargs):
        payload = json.loads(kwargs["body"])
        assert "response_format" not in payload
        prompt = json.loads(payload["messages"][-1]["content"])
        requests.append(prompt)
        assert prompt["required_where"] == "order_status = :status"
        assert prompt["measure"] == "COUNT(*)"
        content = sql.split(" WHERE")[0] if len(requests) == 1 else sql
        return {"choices": [{"message": {"content": content}}]}

    def execute(*, query, parameters, snapshot, **kwargs):
        executions.append(query)
        assert query == sql and parameters == {"status": "completed"}
        statement, _ = validate_query(query, parameters, snapshot=snapshot)
        return QueryResult(("lines",), ((3,),), False, 5, statement, "test")

    account = "f" * 32
    provider = CloudflareProvider(account, "test-key", free_verified=True, transport=reply)
    broker = Broker((ProviderSlot(provider, VerifiedAccount(account)),))
    monkeypatch.setattr("apps.workspace.views.start_broker", lambda **kwargs: broker)
    monkeypatch.setattr("apps.assistant.workflow.execute_exploratory_query", execute)
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "How many completed order lines are there?"}, HTTP_HX_REQUEST="true")
    assert len(requests) == 2 and "diagnostic" in requests[1] and executions == [sql]
    html = response.content.decode()
    assert html.index("AI-generated SQL") < html.index(sql) < html.index("Query output")
    assert "Executed SQL" in html and "Filter values" in html


@pytest.mark.django_db(transaction=True)
def test_exhausted_ai_budget_preserves_reports_and_retry_time(demo, ask_workspace, order_catalog, client, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("A provider request escaped the exhausted budget.")

    account = "d" * 32
    provider = CloudflareProvider(account, "test-key", free_verified=True, transport=blocked)
    monkeypatch.setattr("apps.assistant.quota._now", lambda: datetime(2026, 12, 31, 23, 59, tzinfo=UTC))
    verified = VerifiedAccount(account, QuotaLimits(neurons_per_day=1000))
    reserve("cloudflare", account, CLOUDFLARE_GENERATION_MODEL, 10000, 10000, limits=verified.limits)
    broker = Broker((ProviderSlot(provider, verified),))
    monkeypatch.setattr("apps.workspace.views.start_broker", lambda **kwargs: broker)
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "List all the cities in 2025 oct and 2025 nov"}, HTTP_HX_REQUEST="true")
    answer = response.context["answer"]
    assert answer.status == "answered" and answer.rows == (("Mumbai", 1, 2),)
    assert b"Free AI quota reached" in response.content and b"Showing the reviewed report" in response.content
    assert answer.reset_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert b"Retry the AI check after 1 January 2027, 05:30:00 IST" in response.content
    assert response.context["investigation_run"].technical_trace.details["sql_executions"] == 1

    report = client.get(reverse("workspace:net_sales"))
    assert report.status_code == 200 and b"7,200" in report.content
    assert broker.generation_calls == 0
    assert broker.attempts == [Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "quota")]


@pytest.mark.django_db(transaction=True)
def test_ask_shows_provider_pause_and_retry_time(demo, ask_workspace, order_catalog, client, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("A paused provider received a request.")

    account = "b" * 32
    reset = open_circuit("cloudflare", account, 120)
    provider = CloudflareProvider(account, "test-key", free_verified=True, transport=blocked)
    broker = Broker((ProviderSlot(provider, VerifiedAccount(account)),))
    monkeypatch.setattr("apps.workspace.views.start_broker", lambda **kwargs: broker)
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "How many order lines are there?"})
    assert response.context["answer"].reset_at == reset
    assert b"AI provider temporarily paused" in response.content
    assert b"Try again after" in response.content and b"quota window" not in response.content
    assert f"{timezone.localtime(reset):%H:%M:%S} IST." in response.content.decode()


def test_greeting_has_no_empty_evidence(demo, ask_workspace, client):
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "hi"}, HTTP_HX_REQUEST="true")

    assert response.context["answer"].status == "clarification"
    assert b"List all the cities" in response.content
    assert b"View evidence" not in response.content


def test_city_list_uses_workspace_snapshot_without_ai(demo, ask_workspace, client, settings):
    settings.AI_ENABLED = False
    settings.AI_FAKE_ENABLED = False
    datasets, _ = seed_profile("tiny", 42)
    for dataset, city, placed_at in (
        (ask_workspace, "Future City", ask_workspace.snapshot + timedelta(days=1)),
        (datasets[1], "Other Workspace City", ask_workspace.snapshot),
    ):
        sample = Order.objects.filter(workspace=dataset.workspace).first()
        Order.objects.create(
            workspace=dataset.workspace, reference="city-list-test", customer=sample.customer,
            shipping_address=sample.shipping_address, shipping_city=city, placed_at=placed_at, status=sample.status,
        )
    route = select_ask_workspace(client, demo[1], ask_workspace)
    response = client.post(route, {"question": "list all the cities"}, HTTP_HX_REQUEST="true")

    answer = response.context["answer"]
    assert answer.status == "answered" and answer.columns == ("City",) and answer.rows == (("Mumbai",),)
    assert b"View evidence" in response.content
    evidence = client.get(reverse("workspace:run_evidence", args=[response.context["investigation_run"].pk]))
    assert b"Distinct shipping cities from orders in this workspace" in evidence.content
    assert b"No definitions or policy passages" not in evidence.content


def test_city_list_groups_only_requested_months_without_ai(demo, ask_workspace, client, settings):
    settings.AI_ENABLED = settings.AI_FAKE_ENABLED = False
    sample = Order.objects.filter(workspace=ask_workspace.workspace).first()
    # Midnight in Kolkata falls on the previous UTC date.
    for city, placed_at in (
        ("Pune", datetime(2025, 9, 30, 18, 30, tzinfo=UTC)),
        ("Delhi", datetime(2025, 10, 31, 18, 30, tzinfo=UTC)),
        ("Chennai", datetime(2025, 11, 30, 18, 30, tzinfo=UTC)),
    ):
        Order.objects.create(
            workspace=sample.workspace, reference=city, customer=sample.customer,
            shipping_address=sample.shipping_address, shipping_city=city, placed_at=placed_at, status=sample.status,
        )
    route = select_ask_workspace(client, demo[1], ask_workspace)
    for question in ("List all the cities in 2025 oct and 2025 nov", "Show cities for October and November 2025?"):
        response = client.post(route, {"question": question}, HTTP_HX_REQUEST="true")
        answer = response.context["answer"]
        assert answer.columns == ("City", "Oct 2025 orders", "Nov 2025 orders")
        assert answer.rows == (("Delhi", 0, 1), ("Mumbai", 1, 2), ("Pune", 1, 0))
        assert b"No AI call" in response.content and b"1 reporting step" in response.content
        trace = response.context["investigation_run"].technical_trace.details
        assert trace["sql_executions"] == 1 and not trace["attempts"]

    def ask(period):
        return client.post(route, {"question": f"List cities in {period}"}).context["answer"]

    assert ask("2025-10").rows == (("Mumbai", 1), ("Pune", 1))
    assert ask("October 2025 and December 2025").rows == (("Chennai", 0, 1), ("Mumbai", 1, 0), ("Pune", 1, 0))
    assert ask("September 2025").rows == ()
    assert ask("2026 Jan").status == "clarification"
    assert ask("October 2025 for electronics").status != "answered"


def test_order_totals_do_not_count_multiple_lines_as_multiple_orders(demo, ask_workspace, client):
    route = select_ask_workspace(client, demo[1], ask_workspace)
    for question, label, status in (
        ("How many orders are there?", "Orders", None),
        ("How many completed orders?", "Completed orders", "completed"),
    ):
        response = client.post(route, {"question": question})
        orders = Order.objects.filter(workspace=ask_workspace.workspace, placed_at__lte=ask_workspace.snapshot)
        expected = orders.filter(status=status).count() if status else orders.count()
        answer = response.context["answer"]
        assert answer.columns == (label,) and answer.rows == ((expected,),)
        assert b"No AI call" in response.content and b"View SQL" in response.content


def test_yearly_order_counts_use_local_year_and_snapshot_without_ai(demo, ask_workspace, client, settings):
    settings.AI_ENABLED = settings.AI_FAKE_ENABLED = False
    sample = Order.objects.filter(workspace=ask_workspace.workspace).first()
    midnight = datetime(2024, 12, 31, 18, 30, tzinfo=UTC)
    for ref, placed_at in (
        ("prior", midnight - timedelta(seconds=1)),
        ("current", midnight),
        ("future", ask_workspace.snapshot + timedelta(seconds=1)),
    ):
        Order.objects.create(
            workspace=sample.workspace, reference=ref, customer=sample.customer,
            shipping_address=sample.shipping_address, shipping_city="Pune", placed_at=placed_at, status=sample.status,
        )
    route = select_ask_workspace(client, demo[1], ask_workspace)
    for question in ("How many orders per city per year?", "Count orders by year and shipping city"):
        response = client.post(route, {"question": question}, HTTP_HX_REQUEST="true")
        answer = response.context["answer"]
        assert answer.columns == ("City", "Year", "Orders")
        assert answer.rows == (("Pune", 2024, 1), ("Mumbai", 2025, 3), ("Pune", 2025, 1))
        assert b"No AI call" in response.content and b"Asia/Kolkata" in response.content
        trace = response.context["investigation_run"].technical_trace.details
        assert trace["sql_executions"] == 1 and not trace["attempts"]

    total = client.post(route, {"question": "How many orders per city?"}).context["answer"]
    assert total.columns == ("City", "Orders") and total.rows == (("Mumbai", 3), ("Pune", 2))


def test_viewer_cannot_submit_and_input_is_bounded(demo, ask_workspace, client):
    client.force_login(demo[2])
    route = reverse("workspace:ask")
    assert client.get(route).status_code == 200
    assert client.post(route, {"question": QUESTION}, HTTP_HX_REQUEST="true").status_code == 403
    select_ask_workspace(client, demo[1], ask_workspace)
    invalid = client.post(route, {"question": "X" * 501}, HTTP_HX_REQUEST="true")
    assert invalid.status_code == 200 and b'aria-invalid="true"' in invalid.content
