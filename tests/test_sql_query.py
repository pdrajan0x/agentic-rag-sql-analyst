from unittest.mock import patch

from django.test import Client
from django.urls import reverse

from apps.accounts.models import Membership
from apps.analytics.gateway import QueryResult
from apps.commerce.demo.service import seed_profile


def test_sql_query_runs_for_the_selected_workspace_at_its_snapshot(demo, client):
    datasets, _ = seed_profile("tiny", 42)
    dataset = datasets[0]
    Membership.objects.create(workspace=dataset.workspace, user=demo[1], role=Membership.Role.ANALYST)
    client.force_login(demo[1])
    client.post(reverse("workspace:workspaces"), {"workspace": dataset.workspace.slug})
    route = reverse("workspace:sql_query")
    query = "SELECT city, line_discount FROM order_lines WHERE city = :city"

    with patch("apps.workspace.query_views.execute_exploratory_query") as execute:
        execute.return_value = QueryResult(("city", "line_discount"), (("Mumbai", None),), False, 7)
        page = client.get(route)
        assert b"SQL query" in page.content and b"reporting.order_lines" in page.content
        execute.assert_not_called()
        response = client.post(route, {
            "workspace_id": dataset.workspace_id, "query": query, "parameters": '{"city": "Mumbai"}',
        }, HTTP_HX_REQUEST="true")

    execute.assert_called_once_with(
        workspace_id=dataset.workspace_id, snapshot=dataset.snapshot, query=query, parameters={"city": "Mumbai"},
    )
    assert response.status_code == 200
    assert response.content.startswith(b'<div id="sql-query-panel"')
    assert b"<td>Mumbai</td>" in response.content and b"<td>NULL</td>" in response.content
    assert b"1 row" in response.content and "no-store" in response.headers["Cache-Control"]


def test_sql_query_rejects_viewers_stale_workspace_and_invalid_parameters(demo, client):
    datasets, _ = seed_profile("tiny", 42)
    first, second = datasets
    Membership.objects.bulk_create([
        Membership(workspace=first.workspace, user=demo[0], role=Membership.Role.ADMIN),
        Membership(workspace=second.workspace, user=demo[0], role=Membership.Role.ADMIN),
    ])
    route = reverse("workspace:sql_query")
    payload = {"workspace_id": first.workspace_id, "query": "SELECT city FROM order_lines"}
    with patch("apps.workspace.query_views.execute_exploratory_query") as execute:
        client.force_login(demo[2])
        assert client.get(route).status_code == 403
        assert client.post(route, payload).status_code == 403

        client.force_login(demo[0])
        client.post(reverse("workspace:workspaces"), {"workspace": second.workspace.slug})
        stale = client.post(route, payload, HTTP_HX_REQUEST="true")
        assert b"The active workspace changed" in stale.content
        invalid = client.post(route, {**payload, "workspace_id": second.workspace_id, "parameters": "[]"})
        assert b"Enter a JSON object with named values" in invalid.content
        assert b"<!doctype html>" in invalid.content
        execute.assert_not_called()

    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(demo[0])
    assert csrf_client.post(route, payload).status_code == 403
