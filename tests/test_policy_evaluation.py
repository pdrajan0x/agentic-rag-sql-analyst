from dataclasses import replace
from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied

from apps.accounts.models import Membership, User
from apps.commerce.demo.policy_sources import ELECTRONICS_RETURNS
from apps.commerce.demo.profiles import IST
from apps.commerce.demo.service import seed_profile
from apps.commerce.models import OrderItem, ReturnReason, ReturnRequest, ReturnStatus, Shipment, ShipmentStatus
from apps.knowledge.evaluation import ReviewReason, compare_approved_returns
from apps.knowledge.ingestion import ingest_demo_policies, ingest_policy_sources
from apps.knowledge.models import PolicyChunk, ReturnPolicyRule
from apps.knowledge.rules import (
    PolicyRuleError, approve_policy_rule, list_approved_policy_rules, propose_policy_rule, withdraw_policy_rule,
)


@pytest.fixture
def returns_data(db):
    admin = User.objects.create_user(username="policy-admin")
    viewer = User.objects.create_user(username="policy-viewer")
    (primary, secondary), _ = seed_profile("tiny", 42, admin=admin)
    Membership.objects.create(workspace=primary.workspace, user=viewer, role=Membership.Role.VIEWER)
    ingest_demo_policies(workspace_id=primary.workspace_id)
    return admin.pk, viewer.pk, primary.workspace_id, secondary.workspace_id


def passage(workspace_id, version=2, document_id="RET-ELEC"):
    return PolicyChunk.objects.get(
        document__workspace_id=workspace_id, document__document_id=document_id, document__version=version, position=0,
    )


def rule_data(returns_data, *, chunk=None, **overrides):
    user_id, _, workspace_id, _ = returns_data
    chunk = chunk or passage(workspace_id)
    return {
        "user_id": user_id, "workspace_id": workspace_id, "chunk_id": chunk.pk, "category_slug": "electronics",
        "max_days": 7, "expected_hash": chunk.content_hash, "expected_revision": chunk.revision, **overrides,
    }


def comparison(returns_data, **overrides):
    _, viewer_id, workspace_id, _ = returns_data
    return compare_approved_returns(**{
        "user_id": viewer_id, "workspace_id": workspace_id, "order_month": date(2025, 11, 1),
        "cities": ("Mumbai",), "category_slug": "electronics", **overrides,
    })


def test_historical_window_uses_delivery_day_and_cites_the_approved_passage(returns_data):
    _, _, workspace_id, _ = returns_data
    approve_policy_rule(**rule_data(returns_data))
    first = comparison(returns_data)
    assert (first.late, first.on_time, first.eligible, first.needs_review, first.total_approved) == (1, 1, 2, 0, 2)
    assert len(first.citations) == 1
    citation = first.citations[0]
    assert (citation.document_id, citation.version, citation.section) == ("RET-ELEC", 2, "3. Standard window")
    assert citation.text == ELECTRONICS_RETURNS[1].text
    approve_policy_rule(**rule_data(returns_data, chunk=passage(workspace_id, 3), max_days=14))
    assert comparison(returns_data) == first


def test_comparison_counts_distinct_requests_and_applies_snapshot_and_filters(returns_data):
    _, _, workspace_id, _ = returns_data
    approve_policy_rule(**rule_data(returns_data))
    exemplar = ReturnRequest.objects.get(workspace_id=workspace_id, reference="scenario-on-time")
    submitted_late_in_day = exemplar.submitted_at.astimezone(IST).replace(hour=23, minute=59)
    for reference, status, submitted, decided in (
        ("same-item", ReturnStatus.APPROVED, submitted_late_in_day, submitted_late_in_day + timedelta(days=1)),
        ("after-snapshot", ReturnStatus.APPROVED, exemplar.submitted_at, exemplar.decided_at + timedelta(days=35)),
        ("rejected", ReturnStatus.REJECTED, exemplar.submitted_at, exemplar.decided_at),
        ("pending", ReturnStatus.PENDING, exemplar.submitted_at, None),
    ):
        ReturnRequest.objects.create(
            workspace_id=workspace_id, order_item_id=exemplar.order_item_id, reason_id=exemplar.reason_id,
            reference=reference, status=status, submitted_at=submitted, decided_at=decided,
        )
    result = comparison(returns_data, cities=("Mumbai", "Mumbai"))
    assert result.cities == ("Mumbai",)
    assert (result.late, result.on_time, result.eligible) == (1, 2, 3)
    assert comparison(returns_data, cities=("Pune",)).total_approved == 0
    assert comparison(returns_data, category_slug="home").total_approved == 0
    assert comparison(returns_data, order_month=date(2025, 12, 1)).total_approved == 0


def test_proposal_current_approval_and_withdrawal_are_separate_revisions(returns_data):
    user_id, _, workspace_id, _ = returns_data
    data = rule_data(returns_data)
    assert comparison(returns_data).reason_counts == {ReviewReason.NO_APPROVAL: 2}
    proposed = propose_policy_rule(**data)
    assert comparison(returns_data).reason_counts == {ReviewReason.NO_APPROVAL: 2}
    approved = approve_policy_rule(**data)
    assert approve_policy_rule(**data).pk == approved.pk
    next_proposal = propose_policy_rule(**{**data, "max_days": 3})
    assert list_approved_policy_rules(user_id=user_id, workspace_id=workspace_id) == (approved,)
    assert comparison(returns_data).late == 1
    withdrawn = withdraw_policy_rule(user_id=user_id, workspace_id=workspace_id, rule_id=approved.pk)
    assert (proposed.revision, approved.revision, next_proposal.revision, withdrawn.revision) == (1, 2, 3, 4)
    assert ReturnPolicyRule.objects.get(pk=approved.pk).state == ReturnPolicyRule.State.APPROVED
    assert not list_approved_policy_rules(user_id=user_id, workspace_id=workspace_id)
    result = comparison(returns_data)
    assert (result.needs_review, result.eligible, result.citations) == (2, 0, ())
    with pytest.raises(PolicyRuleError):
        withdraw_policy_rule(user_id=user_id, workspace_id=workspace_id, rule_id=approved.pk)
    assert approve_policy_rule(**data).revision == 5


@pytest.mark.parametrize("approved_competitor", [False, True])
def test_conflicting_policy_withholds_both_counts_and_citations(returns_data, approved_competitor):
    _, _, workspace_id, _ = returns_data
    approve_policy_rule(**rule_data(returns_data))
    source = ELECTRONICS_RETURNS[1]
    competing = replace(source, document_id="RET-ALT", text="A different allowed window.") if approved_competitor else (
        replace(source, version=4, text="An overlapping version with different terms.")
    )
    ingest_policy_sources(workspace_id=workspace_id, sources=[competing])
    if approved_competitor:
        approve_policy_rule(**rule_data(returns_data, chunk=passage(workspace_id, document_id="RET-ALT"), max_days=9))
    result = comparison(returns_data)
    assert (result.needs_review, result.eligible, result.citations) == (2, 0, ())
    assert result.reason_counts == {ReviewReason.CONFLICT: 2}


def test_source_change_requires_review_even_if_exact_text_is_restored(returns_data):
    _, _, workspace_id, _ = returns_data
    data = rule_data(returns_data)
    approve_policy_rule(**data)
    original = ELECTRONICS_RETURNS[1]
    ingest_policy_sources(workspace_id=workspace_id, sources=[replace(original, text="Changed terms.")])
    assert comparison(returns_data).reason_counts == {ReviewReason.SOURCE_CHANGED: 2}
    with pytest.raises(PolicyRuleError, match="passage changed"):
        approve_policy_rule(**data)
    ingest_policy_sources(workspace_id=workspace_id, sources=[original])
    restored = passage(workspace_id)
    assert restored.content_hash == data["expected_hash"]
    assert comparison(returns_data).reason_counts == {ReviewReason.SOURCE_CHANGED: 2}
    with pytest.raises(PolicyRuleError, match="passage changed"):
        approve_policy_rule(**data)
    approve_policy_rule(**rule_data(returns_data, chunk=restored))
    assert comparison(returns_data).eligible == 2


def test_missing_invalid_and_expired_coverage_stay_out_of_eligible_total(returns_data):
    _, _, workspace_id, _ = returns_data
    approve_policy_rule(**rule_data(returns_data, chunk=passage(workspace_id, 1), max_days=10))
    assert comparison(returns_data).reason_counts == {ReviewReason.NO_APPROVAL: 2}
    approve_policy_rule(**rule_data(returns_data))
    shipment = Shipment.objects.get(workspace_id=workspace_id)
    ReturnRequest.objects.filter(workspace_id=workspace_id, reference="scenario-on-time").update(
        submitted_at=shipment.delivered_at - timedelta(minutes=1),
    )
    result = comparison(returns_data)
    assert (result.late, result.eligible, result.needs_review) == (1, 1, 1)
    assert result.reason_counts == {ReviewReason.INVALID_DATES: 1}
    Shipment.objects.filter(pk=shipment.pk).update(status=ShipmentStatus.SHIPPED, delivered_at=None)
    result = comparison(returns_data)
    assert (result.eligible, result.needs_review, result.citations) == (0, 2, ())
    assert result.reason_counts == {ReviewReason.MISSING_DELIVERY: 2}


def test_current_membership_and_workspace_scope_apply_to_rules_and_returns(returns_data):
    admin, viewer, primary, secondary = returns_data
    with pytest.raises(PermissionDenied):
        approve_policy_rule(**rule_data(returns_data, user_id=viewer))
    with pytest.raises(PermissionDenied):
        approve_policy_rule(**rule_data(returns_data, workspace_id=secondary))

    exemplar = ReturnRequest.objects.get(workspace_id=primary, reference="scenario-on-time")
    ReturnRequest.objects.create(
        workspace_id=secondary, order_item=OrderItem.objects.get(workspace_id=secondary),
        reason=ReturnReason.objects.get(workspace_id=secondary), reference="secondary-approval",
        status=ReturnStatus.APPROVED, submitted_at=exemplar.submitted_at, decided_at=exemplar.decided_at,
    )
    hidden = replace(ELECTRONICS_RETURNS[1], visibility="admin")
    ingest_policy_sources(workspace_id=primary, sources=[hidden])
    approved = approve_policy_rule(**rule_data(returns_data))
    assert comparison(returns_data, user_id=admin).eligible == 2
    assert not comparison(returns_data).citations
    assert comparison(returns_data).reason_counts == {ReviewReason.NO_APPROVAL: 2}
    result = comparison(returns_data, user_id=admin, workspace_id=secondary)
    assert result.reason_counts == {ReviewReason.MISSING_DELIVERY: 1}
    with pytest.raises(PermissionDenied):
        withdraw_policy_rule(user_id=admin, workspace_id=secondary, rule_id=approved.pk)
    Membership.objects.filter(user_id=viewer, workspace_id=primary).delete()
    with pytest.raises(PermissionDenied):
        comparison(returns_data)
