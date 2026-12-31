from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Membership
from apps.commerce.demo.service import seed_profile
from apps.commerce.models import Order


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


def test_answer_source_distinguishes_generation_search_and_unavailable():
    from apps.assistant.quota import CLOUDFLARE_EMBEDDING_MODEL, CLOUDFLARE_GENERATION_MODEL
    from apps.assistant.runtime import Attempt
    from apps.workspace.views import _analysis_sources

    search = Attempt("cloudflare", CLOUDFLARE_EMBEDDING_MODEL, "completed")
    success = Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "completed")
    failure = Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "unavailable")
    fake = Attempt("fake", "fake:analysis:v1", "completed")
    assert _analysis_sources([search], [])["model"] == "AI search only"
    assert _analysis_sources([search, success], [])["model"].startswith("Live AI")
    assert _analysis_sources([failure], [])["model"] == "No AI response"
    assert _analysis_sources([fake], [])["model"] == "Offline test model"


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


def test_viewer_cannot_submit_and_input_is_bounded(demo, ask_workspace, client):
    client.force_login(demo[2])
    route = reverse("workspace:ask")
    assert client.get(route).status_code == 200
    assert client.post(route, {"question": QUESTION}, HTTP_HX_REQUEST="true").status_code == 403
    select_ask_workspace(client, demo[1], ask_workspace)
    invalid = client.post(route, {"question": "X" * 501}, HTTP_HX_REQUEST="true")
    assert invalid.status_code == 200 and b'aria-invalid="true"' in invalid.content
