from django.core.exceptions import PermissionDenied
from django.db import transaction

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, require_capability
from apps.commerce.models import Category, OrderItem

from .models import PolicyChunk, ReturnPolicyRule

MAX_RETURN_DAYS = 32767


class PolicyRuleError(ValueError):
    pass


def _lock_for_admin(*, user_id, workspace_id):
    if not Workspace.objects.select_for_update(no_key=True).filter(pk=workspace_id).first():
        raise PermissionDenied
    membership = Membership.objects.filter(workspace_id=workspace_id, user_id=user_id, user__is_active=True).first()
    require_capability(membership, Capability.MANAGE_WORKSPACE)


def current_policy_decisions(rules):
    # A pending proposal cannot silently replace an approval or withdrawal.
    return rules.exclude(state=ReturnPolicyRule.State.PROPOSED).order_by(
        "document_id", "category_slug", "-revision",
    ).distinct("document_id", "category_slug")


def rule_source_current(rule):
    return (
        rule.chunk_id is not None
        and rule.chunk.document_id == rule.document_id
        and rule.chunk.revision == rule.source_revision
        and rule.chunk.content_hash == rule.source_hash
        and rule.chunk.section == rule.source_section
        and rule.chunk.position == rule.source_position
    )


@transaction.atomic
def list_approved_policy_rules(*, user_id, workspace_id):
    _lock_for_admin(user_id=user_id, workspace_id=workspace_id)
    latest = current_policy_decisions(
        ReturnPolicyRule.objects.filter(document__workspace_id=workspace_id).select_related("document", "chunk"),
    )
    return tuple(rule for rule in latest if rule.state == ReturnPolicyRule.State.APPROVED)


def _revisions(*, document_id, category_slug):
    return ReturnPolicyRule.objects.filter(document_id=document_id, category_slug=category_slug).order_by("-revision")


@transaction.atomic
def _record_rule(*, user_id, workspace_id, chunk_id, category_slug, max_days, expected_hash, expected_revision, state):
    _lock_for_admin(user_id=user_id, workspace_id=workspace_id)
    chunk = PolicyChunk.objects.select_related("document").filter(
        pk=chunk_id, document__workspace_id=workspace_id,
    ).first()
    if not chunk:
        raise PermissionDenied
    if chunk.document.area != "returns":
        raise PolicyRuleError("Choose a passage from a returns policy.")
    if chunk.content_hash != expected_hash or (expected_revision is not None and chunk.revision != expected_revision):
        raise PolicyRuleError("The policy passage changed. Review the current passage before approving.")
    if type(max_days) is not int or not 0 <= max_days <= MAX_RETURN_DAYS:
        raise PolicyRuleError(f"Enter a whole number of calendar days from 0 to {MAX_RETURN_DAYS}.")
    if not (
        category_slug and (
            Category.objects.filter(workspace_id=workspace_id, slug=category_slug).exists()
            or OrderItem.objects.filter(workspace_id=workspace_id, category_slug=category_slug).exists()
        )
    ):
        raise PolicyRuleError("Choose a category in this workspace.")

    revisions = _revisions(document_id=chunk.document_id, category_slug=category_slug)
    latest = revisions.first()
    previous = latest
    if state == ReturnPolicyRule.State.APPROVED and previous and previous.state == ReturnPolicyRule.State.PROPOSED:
        previous = revisions.exclude(state=ReturnPolicyRule.State.PROPOSED).first()
    if (
        previous and previous.state == state and previous.chunk_id == chunk.pk and previous.max_days == max_days
        and previous.source_revision == chunk.revision and previous.source_hash == chunk.content_hash
    ):
        return previous
    return revisions.create(
        document_id=chunk.document_id, chunk=chunk, category_slug=category_slug, max_days=max_days,
        source_hash=chunk.content_hash, source_revision=chunk.revision,
        source_section=chunk.section, source_position=chunk.position,
        revision=(latest.revision if latest else 0) + 1, state=state, reviewed_by_id=user_id,
    )


def approve_policy_rule(*, user_id, workspace_id, chunk_id, category_slug, max_days, expected_hash, expected_revision=None):
    return _record_rule(
        user_id=user_id, workspace_id=workspace_id, chunk_id=chunk_id, category_slug=category_slug,
        max_days=max_days, expected_hash=expected_hash, expected_revision=expected_revision,
        state=ReturnPolicyRule.State.APPROVED,
    )


def propose_policy_rule(*, user_id, workspace_id, chunk_id, category_slug, max_days, expected_hash, expected_revision=None):
    return _record_rule(
        user_id=user_id, workspace_id=workspace_id, chunk_id=chunk_id, category_slug=category_slug,
        max_days=max_days, expected_hash=expected_hash, expected_revision=expected_revision,
        state=ReturnPolicyRule.State.PROPOSED,
    )


@transaction.atomic
def withdraw_policy_rule(*, user_id, workspace_id, rule_id):
    _lock_for_admin(user_id=user_id, workspace_id=workspace_id)
    rule = ReturnPolicyRule.objects.filter(pk=rule_id, document__workspace_id=workspace_id).first()
    if not rule:
        raise PermissionDenied
    revisions = _revisions(document_id=rule.document_id, category_slug=rule.category_slug)
    latest = revisions.first()
    decision = revisions.exclude(state=ReturnPolicyRule.State.PROPOSED).first()
    if not decision or rule.pk != decision.pk or decision.state != ReturnPolicyRule.State.APPROVED:
        raise PolicyRuleError("Choose a current approved rule to withdraw.")
    return revisions.create(
        document_id=rule.document_id, chunk_id=rule.chunk_id, category_slug=rule.category_slug,
        max_days=rule.max_days, source_hash=rule.source_hash, source_revision=rule.source_revision,
        source_section=rule.source_section, source_position=rule.source_position,
        revision=latest.revision + 1, state=ReturnPolicyRule.State.WITHDRAWN, reviewed_by_id=user_id,
    )
