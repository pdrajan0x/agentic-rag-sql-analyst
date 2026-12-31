from datetime import date
from decimal import Decimal

import pytest
from django.db import connection
from django.urls import reverse

from apps.accounts.models import Membership
from apps.assistant import workflow
from apps.assistant.budget import InvestigationBudget, InvestigationLimit
from apps.assistant.models import AskContext
from apps.assistant.runtime import Broker
from apps.commerce.demo.goldens import RANKED_ALL, RANKED_ELECTRONICS
from apps.commerce.demo.profiles import SNAPSHOT
from apps.commerce.demo.scenarios import create_references, seed_primary
from apps.commerce.models import Dataset, OrderItem, StockAlert, Inventory, Warehouse
from apps.knowledge.ingestion import ingest_demo_policies
from apps.knowledge.models import PolicyChunk
from apps.knowledge.rules import approve_policy_rule

DECLINES = "Which cities had the biggest decline in net sales in November 2025 versus October 2025?"
RETURNS = "Using those cities and the same category, how many approved returns were late?"


@pytest.fixture
def conversation(demo):
    admin, analyst, _, first, second = demo
    seed_primary(first, create_references(first), expanded=True)
    Dataset.objects.create(workspace=first, profile="demo", seed=42, generator_version=1, snapshot=SNAPSHOT, counts={})
    ingest_demo_policies(workspace_id=first.pk)
    chunk = PolicyChunk.objects.get(document__workspace=first, document__document_id="RET-ELEC", document__version=2)
    approve_policy_rule(
        user_id=admin.pk, workspace_id=first.pk, chunk_id=chunk.pk, category_slug="electronics", max_days=7,
        expected_hash=chunk.content_hash, expected_revision=chunk.revision,
    )
    return analyst, first, second


def test_demonstration_followups_recompute_and_pass_ranked_entities_to_returns(client, conversation):
    analyst, first, _ = conversation
    client.force_login(analyst)
    route = reverse("workspace:ask")
    response = client.post(route, {"question": DECLINES}, HTTP_HX_REQUEST="true")
    assert tuple(row[:4] for row in response.context["answer"].rows) == RANKED_ALL
    response = client.post(route, {"question": "Apply electronics only"})
    assert tuple(row[:4] for row in response.context["answer"].rows) == RANKED_ELECTRONICS
    assert b"Bengaluru, Pune, Mumbai" in response.content
    response = client.post(route, {"question": RETURNS})
    result = response.context["answer"].return_comparison
    assert (result.late, result.eligible, result.order_month) == (2, 4, date(2025, 11, 1))
    assert result.cities == ("Bengaluru", "Pune", "Mumbai") and result.category_slug == "electronics"
    [record] = AskContext.objects.filter(workspace=first)
    assert record.state["sales"]["prior_month"] == "2025-10-01"
    assert record.state["returns"]["passages"][0][0] == result.citations[0].passage_id


def test_edit_clear_and_workspace_switch_release_context(client, conversation):
    analyst, first, second = conversation
    client.force_login(analyst)
    route = reverse("workspace:ask")
    initial = client.post(route, {"question": DECLINES})
    token = initial.context["context_token"]
    response = client.post(route, {
        "action": "filters", "context_token": token, "prior_month": "2025-10-01", "current_month": "2025-11-01",
        "category": "electronics", "city": "Pune",
    })
    assert response.context["answer"].sales_context.cities == ("Pune",)
    stale = client.post(route, {"action": "clear", "context_token": token})
    assert b"filters changed" in stale.content
    assert AskContext.objects.get(workspace=first).state["sales"]["city"] == "Pune"
    response = client.post(route, {"action": "clear", "context_token": response.context["context_token"]})
    assert b"Conversation filters cleared" in response.content and not AskContext.objects.exists()
    client.post(route, {"question": DECLINES})
    choose = reverse("workspace:workspaces")
    assert client.post(choose, {"workspace": second.slug}).status_code == 302
    assert b"Follow-up filters" not in client.get(route).content
    assert client.post(choose, {"workspace": first.slug}).status_code == 302
    assert b"Name the cities and category" in client.post(route, {"question": RETURNS}).content


def test_saved_context_stays_with_owner_and_current_ask_permission(client, conversation, demo):
    analyst, first, _ = conversation
    route = reverse("workspace:ask")
    client.force_login(analyst)
    client.post(route, {"question": DECLINES})
    Membership.objects.filter(user=analyst, workspace=first).update(role=Membership.Role.VIEWER)
    assert "Follow-up filters" not in client.get(route).content.decode()
    assert client.post(route, {"question": RETURNS}).status_code == 403
    client.force_login(demo[0])
    assert b"Follow-up filters" not in client.get(route).content


def test_explicit_new_subject_is_not_rewritten_as_filter_followup(client, conversation, monkeypatch):
    analyst, _, _ = conversation
    client.force_login(analyst)
    route = reverse("workspace:ask")
    client.post(route, {"question": DECLINES})
    question = "Show completed order lines in Mumbai only"

    def explore(**options):
        assert options["question"] == question
        return workflow.Investigation("answered", "Exploratory answer")

    monkeypatch.setattr(workflow, "_explore", explore)
    result = client.post(route, {"question": question})
    assert b"Exploratory answer" in result.content


def test_sales_explanation_reconciles_components_and_scopes_stock_alerts(conversation):
    analyst, first, _ = conversation
    item = OrderItem.objects.filter(workspace=first, category_slug="electronics", order__shipping_city="Mumbai").first()
    warehouse = Warehouse.objects.create(workspace=first, code="west", name="Mumbai warehouse", city="Mumbai")
    inventory = Inventory.objects.create(workspace=first, warehouse=warehouse, variant=item.variant, on_hand=0, reorder_point=1, counted_at=SNAPSHOT)
    StockAlert.objects.create(workspace=first, inventory=inventory, opened_at=item.order.placed_at)
    result = workflow.investigate(
        user_id=analyst.pk, workspace_id=first.pk, broker=Broker(()),
        question="Why did net sales fall in Mumbai for electronics in November 2025 versus October 2025?",
    )
    change = result.sales_change
    assert (change.gross, change.discounts, change.refunds, change.net, change.unexplained) == tuple(
        Decimal(number) for number in (-2000, 0, 800, -2800, 0)
    )
    assert result.stock_alerts == 1 and not result.findings


def test_timeout_preserves_checked_sales_and_stops_inventory_retry(conversation, monkeypatch):
    analyst, first, _ = conversation
    elapsed = 0
    attempts = 0

    def slow_inventory(**kwargs):
        nonlocal elapsed, attempts
        elapsed = 21
        attempts += 1
        return 99

    monkeypatch.setattr(workflow, "count_stock_alerts", slow_inventory)
    budget = InvestigationBudget(clock=lambda: elapsed)
    result = workflow.investigate(
        user_id=analyst.pk, workspace_id=first.pk, broker=Broker(()), budget=budget,
        question="Why did net sales fall in Mumbai for electronics?",
    )
    assert result.sales_change.net == -2800 and result.stock_alerts is None
    assert "time limit" in result.limitation and attempts == 1 and budget.queries == 2


@pytest.mark.django_db
def test_reviewed_statement_timeout_rolls_back_and_query_limit_stops_dispatch():
    def fetch(sql):
        with connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchone()

    with pytest.raises(InvestigationLimit, match="timed out"):
        InvestigationBudget(seconds=0.2).reviewed_query(fetch, sql="SELECT pg_sleep(1)")
    budget = InvestigationBudget()
    for _ in range(4):
        assert budget.reviewed_query(fetch, sql="SELECT 1") == (1,)
    with pytest.raises(InvestigationLimit, match="four analytics queries"):
        budget.reviewed_query(lambda: pytest.fail("The fifth query ran."))
