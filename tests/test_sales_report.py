import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Membership, User
from apps.accounts.permissions import WORKSPACE_SESSION_KEY
from apps.commerce.demo.profiles import local_date
from apps.commerce.demo.service import seed_profile
from apps.commerce.models import Order, OrderItem, ProductVariant

pytestmark = pytest.mark.django_db
HX = {"HTTP_HX_REQUEST": "true"}
FILTERS = {
    "prior_month": "2025-10-01",
    "current_month": "2025-11-01",
    "category": "electronics",
    "city": "Mumbai",
}


@pytest.fixture
def member(client):
    datasets, _ = seed_profile("tiny", 42)
    primary, secondary = (dataset.workspace for dataset in datasets)
    user = User.objects.create_user(username="report-viewer", password="report-fixture-password")
    Membership.objects.create(user=user, workspace=primary, role=Membership.Role.VIEWER)
    client.force_login(user)
    return user, primary, secondary


def test_normal_and_htmx_reports_show_identical_net_sales(client, member):
    route = reverse("workspace:net_sales")
    default_response = client.get(route)
    full = client.post(route, FILTERS)
    partial = client.post(route, FILTERS, **HX)
    for response in (default_response, full, partial):
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        assert "HX-Request" in response["Vary"]
        html = response.content.decode()
        for label in ("₹10,000", "₹7,200", "−₹2,800", "−28%", "Net sales definition", "31 December 2025"):
            assert label in html
    assert b"<!doctype html>" in full.content
    assert b"<!doctype html>" not in partial.content
    assert b'id="net-sales-panel"' in partial.content


def test_access_is_checked_for_report_fragments_and_workspaces(client, member):
    user, primary, secondary = member
    route = reverse("workspace:net_sales")
    anonymous = Client()
    assert anonymous.get(route, **HX).status_code == 302
    response = client.post(route, {**FILTERS, "workspace_id": secondary.pk}, **HX)
    assert "₹7,200" in response.content.decode()
    assert "₹48,000" not in response.content.decode()

    session = client.session
    session[WORKSPACE_SESSION_KEY] = secondary.pk
    session.save()
    assert client.get(route, **HX).status_code == 403

    Membership.objects.create(user=user, workspace=secondary, role=Membership.Role.VIEWER)
    second_report = client.post(route, FILTERS, **HX).content.decode()
    assert "₹48,000" in second_report
    assert "₹7,200" not in second_report
    Membership.objects.filter(user=user, workspace=primary).delete()
    session[WORKSPACE_SESSION_KEY] = primary.pk
    session.save()
    assert client.get(route, **HX).status_code == 403


def test_normal_and_htmx_report_posts_require_csrf(member):
    user, _, _ = member
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    route = reverse("workspace:net_sales")
    assert client.post(route, FILTERS).status_code == 403
    assert client.post(route, FILTERS, **HX).status_code == 403
    client.get(route)
    post = {**FILTERS, "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
    assert client.post(route, post, **HX).status_code == 200


def test_invalid_period_and_no_matching_sales_are_distinct(client, member):
    route = reverse("workspace:net_sales")
    invalid = client.post(route, {**FILTERS, "prior_month": FILTERS["current_month"]}, **HX)
    assert b"Choose a month before the report month." in invalid.content
    assert b"data-report-table" not in invalid.content
    empty = client.post(route, {**FILTERS, "prior_month": "2025-01-01", "current_month": "2025-02-01"}, **HX)
    assert b"No completed orders match these filters" in empty.content
    assert b"data-report-table" not in empty.content


def test_report_hides_missing_snapshot_and_restores_full_history(client, member):
    user, primary, _ = member
    route = reverse("workspace:net_sales")
    restored = client.get(route, **{**HX, "HTTP_HX_HISTORY_RESTORE_REQUEST": "true"})
    assert b"<!doctype html>" in restored.content
    primary.dataset.delete()
    absent = client.get(route)
    assert b"No data snapshot" in absent.content
    assert b"Run report" not in absent.content


def test_sales_rows_with_zero_net_value_are_not_an_empty_result(client, member):
    _, primary, _ = member
    mumbai = Order.objects.get(workspace=primary, reference="scenario-oct")
    order = Order.objects.create(
        workspace=primary, reference="free-home-item", status=Order.Status.COMPLETED,
        customer_id=mumbai.customer_id, shipping_address_id=mumbai.shipping_address_id,
        shipping_city="Mumbai", placed_at=local_date(11, 20),
    )
    OrderItem.objects.create(
        workspace=primary, order=order, variant=ProductVariant.objects.get(workspace=primary, sku="scenario-home"),
        category_slug="home", category_name="Home", quantity=1, unit_price=500, line_discount=500,
    )
    response = client.post(reverse("workspace:net_sales"), {**FILTERS, "category": "home"}, **HX)
    html = response.content.decode()
    assert "Mumbai net sales were unchanged at ₹0" in html
    assert "No completed orders match these filters" not in html
    assert "data-report-table" in html
