from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from functools import cache

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Case, F, When

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, require_capability
from apps.analytics.metrics import REPORT_TIME_ZONE, month_bounds
from apps.commerce.models import Dataset, ReturnRequest, ReturnStatus

from .models import ReturnPolicyRule
from .retrieval import PolicyCitation, citation_for_chunk, effective_documents
from .rules import current_policy_decisions, rule_source_current


class ReviewReason(StrEnum):
    MISSING_DELIVERY = "Missing delivery date"
    INVALID_DATES = "Invalid delivery or submission date"
    NO_APPROVAL = "No approved rule"
    SOURCE_CHANGED = "Approved source changed"
    CONFLICT = "Conflicting policies"


@dataclass(frozen=True)
class ReturnPolicyComparison:
    order_month: date
    cities: tuple[str, ...] | None
    category_slug: str | None
    snapshot: datetime
    late: int
    on_time: int
    reason_counts: dict[ReviewReason, int]
    citations: tuple[PolicyCitation, ...]

    @property
    def needs_review(self) -> int:
        return sum(self.reason_counts.values())

    @property
    def eligible(self) -> int:
        return self.late + self.on_time

    @property
    def total_approved(self) -> int:
        return self.eligible + self.needs_review


def _effective(document, event_on):
    return document.effective_from <= event_on and (document.effective_to is None or event_on < document.effective_to)


def _resolve_rule(rules, visible_versions, event_on):
    applicable = tuple(rule for rule in rules if _effective(rule.document, event_on))
    if not applicable:
        return ReviewReason.NO_APPROVAL
    if len(applicable) > 1:
        return ReviewReason.CONFLICT
    rule, = applicable
    versions = visible_versions[rule.document.document_id]
    if sum(_effective(document, event_on) for document in versions) > 1:
        return ReviewReason.CONFLICT
    if not rule_source_current(rule):
        return ReviewReason.SOURCE_CHANGED
    return rule


def _approved_requests(workspace_id, snapshot, start, end, cities, category_slug):
    requests = ReturnRequest.objects.filter(
        workspace_id=workspace_id, order_item__workspace_id=workspace_id,
        order_item__order__workspace_id=workspace_id, status=ReturnStatus.APPROVED,
        order_item__order__placed_at__gte=start, order_item__order__placed_at__lt=end,
        order_item__order__placed_at__lte=snapshot, decided_at__lte=snapshot,
    )
    if cities is not None:
        requests = requests.filter(order_item__order__shipping_city__in=cities)
    if category_slug is not None:
        requests = requests.filter(order_item__category_slug=category_slug)
    delivery = Case(When(
        order_item__order__shipment__workspace_id=workspace_id,
        then=F("order_item__order__shipment__delivered_at"),
    ))
    return requests.order_by("pk").values_list(
        "pk", "order_item__category_slug", "order_item__order__placed_at", "submitted_at", delivery,
    ).distinct()


@transaction.atomic
def compare_approved_returns(
    *, user_id: int, workspace_id: int, order_month: date, cities: Sequence[str] | None = None,
    category_slug: str | None = None,
) -> ReturnPolicyComparison:
    if not Workspace.objects.select_for_update(no_key=True).filter(pk=workspace_id).first():
        raise PermissionDenied
    membership = Membership.objects.filter(workspace_id=workspace_id, user_id=user_id, user__is_active=True).first()
    require_capability(membership, Capability.READ_REPORTS)
    snapshot = Dataset.objects.filter(workspace_id=workspace_id).values_list("snapshot", flat=True).first()
    if snapshot is None:
        raise ValueError("This workspace has no dataset to compare.")
    start, end = month_bounds(order_month)
    city_filter = tuple(dict.fromkeys(cities)) if cities is not None else None

    documents = effective_documents(workspace_id=workspace_id, membership=membership, event_on=None)
    visible_versions = defaultdict(list)
    for document in documents:
        visible_versions[document.document_id].append(document)

    rules = ReturnPolicyRule.objects.filter(document__in=documents).select_related("document", "chunk")
    if category_slug is not None:
        rules = rules.filter(category_slug=category_slug)
    by_category = defaultdict(list)
    for rule in current_policy_decisions(rules):
        if rule.state == ReturnPolicyRule.State.APPROVED:
            by_category[rule.category_slug].append(rule)

    @cache
    def resolve(category, event_on):
        return _resolve_rule(by_category[category], visible_versions, event_on)

    late = on_time = 0
    reasons = Counter()
    citations = {}
    requests = _approved_requests(workspace_id, snapshot, start, end, city_filter, category_slug)
    for _, category, placed, submitted, delivered in requests.iterator():
        if delivered is None or delivered > snapshot:
            reasons[ReviewReason.MISSING_DELIVERY] += 1
            continue
        if delivered < placed or submitted < delivered:
            reasons[ReviewReason.INVALID_DATES] += 1
            continue
        delivered_on = delivered.astimezone(REPORT_TIME_ZONE).date()
        rule = resolve(category, delivered_on)
        if isinstance(rule, ReviewReason):
            reasons[rule] += 1
            continue

        submitted_on = submitted.astimezone(REPORT_TIME_ZONE).date()
        if (submitted_on - delivered_on).days > rule.max_days:
            late += 1
        else:
            on_time += 1
        if rule.chunk_id not in citations:
            citations[rule.chunk_id] = citation_for_chunk(rule.chunk)

    return ReturnPolicyComparison(
        order_month, city_filter, category_slug, snapshot, late, on_time, dict(reasons), tuple(citations.values()),
    )
