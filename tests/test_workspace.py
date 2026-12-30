import pytest
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Membership
from apps.accounts.permissions import WORKSPACE_SESSION_KEY, Capability, allows

pytestmark = pytest.mark.django_db
HX = {"HTTP_HX_REQUEST": "true"}


def test_health_and_postgres_extension(client):
    assert client.get(reverse("health")).json() == {"status": "ok"}
    with connection.cursor() as cursor:
        cursor.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        assert cursor.fetchone() is not None


def test_anonymous_requests_require_login_before_rendering(client):
    for route in ("workspace:ask", "workspace:access"):
        for headers in ({}, HX):
            response = client.get(reverse(route), **headers)
            assert response.status_code == 302
            assert response.url.startswith("/login/")
            assert "no-store" in response["Cache-Control"]


def test_viewer_and_analyst_access(demo, client):
    admin, analyst, viewer, first, _ = demo
    route = reverse("workspace:access")
    for user in (viewer, analyst):
        client.force_login(user)
        assert client.get(route).status_code == 403
        assert client.get(route, **HX).status_code == 403
        assert client.post(route, {"username": admin.username, "role": "viewer", "action": "save"}, **HX).status_code == 403
    assert not allows(Membership.objects.get(user=viewer, workspace=first), Capability.INSPECT_SQL)
    assert allows(Membership.objects.get(user=analyst, workspace=first), Capability.INSPECT_SQL)

    client.force_login(admin)
    page = client.get(route)
    panel = client.get(route, **HX)
    assert page.status_code == panel.status_code == 200
    assert b"<!doctype html>" in page.content
    assert b"<!doctype html>" not in panel.content
    assert b"Workspace members" in panel.content
    assert "HX-Request" in panel["Vary"]
    assert "no-store" in panel["Cache-Control"]


def test_staff_flag_does_not_override_membership(demo, client):
    _, _, viewer, _, _ = demo
    client.force_login(viewer)
    assert client.get(reverse("admin:index")).status_code == 302
    viewer.is_staff = True
    viewer.save(update_fields=["is_staff"])
    assert client.get(reverse("admin:index")).status_code == 200
    assert client.get(reverse("workspace:access"), **HX).status_code == 403


def test_switch_checks_current_user_membership(demo, client):
    admin, analyst, _, _, second = demo
    route = reverse("workspace:workspaces")
    client.force_login(admin)
    assert client.post(route, {"workspace": second.slug}).status_code == 403

    client.force_login(analyst)
    assert client.post(route, {"workspace": second.slug}).status_code == 302
    assert client.session[WORKSPACE_SESSION_KEY] == second.pk
    assert second.name.encode() in client.get(reverse("workspace:ask")).content


def test_revocation_blocks_existing_session(demo, client):
    admin, _, _, first, _ = demo
    client.force_login(admin)
    client.post(reverse("workspace:workspaces"), {"workspace": first.slug})
    Membership.objects.filter(workspace=first, user=admin).delete()
    assert client.get(reverse("workspace:access"), **HX).status_code == 403
    assert b"No workspace access" in client.get(reverse("workspace:ask")).content


def test_access_write_requires_csrf_in_normal_and_htmx_posts(demo):
    admin, _, viewer, first, _ = demo
    client = Client(enforce_csrf_checks=True)
    client.force_login(admin)
    route = reverse("workspace:access")
    data = {"username": viewer.username, "role": "analyst", "action": "save"}
    assert client.post(route, data).status_code == 403
    assert client.post(route, data, **HX).status_code == 403
    client.get(route)
    data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
    response = client.post(route, data, **HX)
    assert response.status_code == 200
    assert b"Workspace access updated." in response.content
    assert Membership.objects.get(workspace=first, user=viewer).role == Membership.Role.ANALYST


def test_access_write_protects_last_admin_and_other_workspaces(demo, client):
    admin, analyst, _, first, second = demo
    client.force_login(admin)
    route = reverse("workspace:access")
    response = client.post(route, {"username": admin.username, "action": "remove"})
    assert b"Keep at least one active workspace admin." in response.content
    assert Membership.objects.get(workspace=first, user=admin).role == Membership.Role.ADMIN
    assert client.post(route, {"username": analyst.username, "role": "viewer", "action": "save"}).status_code == 302
    assert Membership.objects.get(workspace=first, user=analyst).role == Membership.Role.VIEWER
    assert Membership.objects.get(workspace=second, user=analyst).role == Membership.Role.ANALYST


def test_membership_duplicate_and_invalid_role_rejected_by_database(demo):
    admin, _, _, first, second = demo
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(workspace=first, user=admin, role=Membership.Role.ADMIN)
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(workspace=second, user=admin, role="owner")


def test_normal_login_and_post_logout(demo, client):
    admin, _, _, _, _ = demo
    response = client.post(reverse("login"), {"username": admin.username, "password": "test-admin-fixture"})
    assert response.url == reverse("workspace:ask")
    assert client.get(reverse("logout")).status_code == 405
    response = client.post(reverse("logout"))
    assert response.url == reverse("login")
    assert client.get(reverse("workspace:ask")).status_code == 302
