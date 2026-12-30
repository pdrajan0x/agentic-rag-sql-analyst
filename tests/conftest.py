import pytest

from apps.accounts.models import Membership, User, Workspace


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
