from django.db import transaction

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, require_capability


class LastWorkspaceAdminError(ValueError):
    pass


@transaction.atomic
def change_membership(*, workspace, actor, member, role):
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    memberships = Membership.objects.filter(workspace=workspace)
    require_capability(memberships.filter(user=actor).first(), Capability.MANAGE_WORKSPACE)

    current = memberships.filter(user=member).first()
    if current and current.role == Membership.Role.ADMIN and role != Membership.Role.ADMIN:
        remaining = memberships.filter(role=Membership.Role.ADMIN, user__is_active=True)
        if not remaining.exclude(user=member).exists():
            raise LastWorkspaceAdminError("Keep at least one active workspace admin.")

    if role is None:
        if current:
            current.delete()
    else:
        memberships.update_or_create(user=member, workspace=workspace, defaults={"role": role})
