from types import SimpleNamespace

import pytest

from apps.accounts.models import Membership, User, Workspace
from apps.catalog.services import QuestionContext


@pytest.fixture
def demo(db):
    admin = User.objects.create_user(username="browser-admin", password="test-admin-fixture")
    analyst = User.objects.create_user(username="test-analyst", password="test-analyst-fixture")
    viewer = User.objects.create_user(username="test-viewer", password="test-viewer-fixture")
    first = Workspace.objects.create(name="Metro Commerce", slug="metro", is_synthetic=True)
    second = Workspace.objects.create(name="West Commerce", slug="west", is_synthetic=True)
    Membership.objects.bulk_create([
        Membership(user=admin, workspace=first, role=Membership.Role.ADMIN),
        Membership(user=analyst, workspace=first, role=Membership.Role.ANALYST),
        Membership(user=analyst, workspace=second, role=Membership.Role.ANALYST),
        Membership(user=viewer, workspace=first, role=Membership.Role.VIEWER),
    ])
    return admin, analyst, viewer, first, second


@pytest.fixture
def order_catalog(monkeypatch):
    def catalog(**kwargs):
        assert kwargs["executable_only"]
        entry = SimpleNamespace(
            key="order_lines", reporting_name="reporting.order_lines",
            columns=({"reporting_name": "city"}, {"reporting_name": "order_status"}, {"reporting_name": ""}),
        )
        return QuestionContext(
            "f" * 64, None, SimpleNamespace(entries=(entry,), joins=(), mode="keyword_only", clarifications=()), (), (),
        )

    monkeypatch.setattr("apps.assistant.workflow.search_catalog", catalog)
