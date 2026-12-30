from enum import StrEnum

from django.core.exceptions import PermissionDenied

from .models import Membership


class Capability(StrEnum):
    READ_REPORTS = "read_reports"
    ASK = "ask"
    INSPECT_SQL = "inspect_sql"
    SAVE_REPORTS = "save_reports"
    MANAGE_WORKSPACE = "manage_workspace"


VIEWER_CAPABILITIES = frozenset({Capability.READ_REPORTS})
ANALYST_CAPABILITIES = VIEWER_CAPABILITIES | {
    Capability.ASK, Capability.INSPECT_SQL, Capability.SAVE_REPORTS,
}
CAPABILITIES_BY_ROLE = {
    Membership.Role.VIEWER: VIEWER_CAPABILITIES,
    Membership.Role.ANALYST: ANALYST_CAPABILITIES,
    Membership.Role.ADMIN: ANALYST_CAPABILITIES | {Capability.MANAGE_WORKSPACE},
}
WORKSPACE_SESSION_KEY = "active_workspace"


def memberships_for(user):
    return Membership.objects.filter(user=user).select_related("workspace").order_by(
        "workspace__name", "workspace_id",
    )


def allows(membership, capability):
    return capability in CAPABILITIES_BY_ROLE.get(membership.role, ())


def require_capability(membership, capability):
    if not membership or not allows(membership, capability):
        raise PermissionDenied


def active_membership(request, memberships):
    selected_id = request.session.get(WORKSPACE_SESSION_KEY)
    if selected_id is None:
        return next(iter(memberships), None)
    return next((item for item in memberships if item.workspace_id == selected_id), None)
