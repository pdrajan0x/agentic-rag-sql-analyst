import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Membership
from apps.commerce.demo.service import seed_profile


@pytest.mark.django_db
def test_published_workspace_is_session_private_and_supports_composite_questions(settings, client):
    datasets, _ = seed_profile("tiny", 42)
    settings.PUBLIC_WORKSPACE = datasets[0].workspace.slug
    settings.ROOT_URLCONF = "config.urls"
    assert client.get("/login/").url == "/overview/"
    for page in ("overview", "ask", "schema", "sql_query", "saved_reports", "run_history"):
        response = client.get(reverse("workspace:" + page))
        assert response.status_code == 200
        assert b"Sign in" not in response.content and b"Synthetic" not in response.content
    schema = client.get(reverse("workspace:schema"))
    assert len(schema.context["tables"]) == 37
    assert b"shipping_city" in schema.content
    assert client.get(reverse("workspace:access")).status_code == 403

    question = (
        "Which cities had the largest electronics net sales declines in November 2025 versus October 2025, "
        "and how many approved returns were late?"
    )
    answer = client.post(reverse("workspace:ask"), {"question": question}, HTTP_HX_REQUEST="true")
    run = answer.context["investigation_run"]
    assert run.result["return_comparison"]["cities"] == ("Mumbai",)
    assert run.technical_trace.details["sql_executions"] == 2
    steps = run.technical_trace.details["steps"]
    assert all(step["ms"] >= 0 for step in steps)
    assert any("refunds" in step["tables"] for step in steps)
    assert any("return_requests" in step["tables"] for step in steps)
    assert b"Query output" in answer.content and b"View SQL" in answer.content
    assert b"No AI call" in answer.content and b"2 reporting steps" in answer.content
    assert not run.technical_trace.details["attempts"]
    assert Membership.objects.get(user=run.owner).role == Membership.Role.ANALYST
    assert client.post(reverse("workspace:run_save", args=[run.pk])).status_code == 302
    assert client.get(reverse("workspace:run_detail", args=[run.pk])).status_code == 200
    other = Client()
    assert other.get(reverse("workspace:run_detail", args=[run.pk])).status_code == 404
    assert other.get(reverse("workspace:run_evidence", args=[run.pk])).status_code == 404
    assert question.encode() not in other.get(reverse("workspace:saved_reports")).content
    other.post(reverse("workspace:ask"), {"question": "List all the cities"})
    assert other.get(reverse("workspace:run_detail", args=[run.pk])).status_code == 404
    assert other.get(reverse("workspace:workspace_settings")).status_code == 403
    sequence = other.post(reverse("workspace:ask"), {
        "question": "List all the cities, then count orders by city",
    })
    assert b"Intermediate query results" in sequence.content and b"Order volume by city" in sequence.content
    assert sequence.context["investigation_run"].technical_trace.details["sql_executions"] == 2
