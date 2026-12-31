from dataclasses import dataclass
from datetime import date, datetime

from django.db import transaction

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, require_capability
from apps.analytics.metrics import NET_SALES

from .metric_routing import MetricRequest
from .models import AskContext

SELECTION_SESSION_KEY = "ask_workspace_selection"


@dataclass(frozen=True)
class SalesContext:
    request: MetricRequest
    cities: tuple[str, ...]
    snapshot: datetime

    def serialize(self):
        return {
            "metric": NET_SALES.id, "version": NET_SALES.version,
            "prior_month": self.request.prior_month.isoformat(), "current_month": self.request.current_month.isoformat(),
            "rank": self.request.rank, "category": self.request.category, "city": self.request.city,
            "cities": list(self.cities), "snapshot": self.snapshot.isoformat(),
        }

    @classmethod
    def from_state(cls, state):
        sales = state.get("sales")
        if not sales or sales.get("metric") != NET_SALES.id or sales.get("version") != NET_SALES.version:
            return None
        return cls(
            MetricRequest(
                date.fromisoformat(sales["prior_month"]), date.fromisoformat(sales["current_month"]),
                sales["rank"], sales["category"], sales["city"],
            ),
            tuple(sales["cities"]), datetime.fromisoformat(sales["snapshot"]),
        )


def context_records(session, user_id, workspace_id):
    return AskContext.objects.filter(
        session_id=session.session_key, selection=session.get(SELECTION_SESSION_KEY, ""),
        user_id=user_id, workspace_id=workspace_id,
    )


@transaction.atomic
def save_context(*, records, session, user_id, workspace_id, previous, result):
    Workspace.objects.select_for_update(no_key=True).get(pk=workspace_id)
    membership = Membership.objects.filter(workspace_id=workspace_id, user_id=user_id, user__is_active=True).first()
    require_capability(membership, Capability.ASK)
    state = dict(previous.state) if previous else {}
    if result.sales_context:
        state = {"sales": result.sales_context.serialize()}
    if result.return_comparison:
        report = result.return_comparison
        state["returns"] = {
            "metric": "approved_returns", "order_month": report.order_month.isoformat(),
            "cities": report.cities, "category": report.category_slug, "snapshot": report.snapshot.isoformat(),
            "passages": [(item.passage_id, item.source_revision, item.content_hash) for item in report.citations],
        }
    if result.policy_search:
        state["policy"] = {
            "event_on": result.policy_search.event_on.isoformat(),
            "passages": [(item.passage_id, item.source_revision, item.content_hash) for item in result.policy_search.citations],
        }
    if previous:
        return records.filter(pk=previous.pk, revision=previous.revision).update(state=state, revision=previous.revision + 1) == 1
    _, created = AskContext.objects.get_or_create(
        session_id=session.session_key, selection=session.get(SELECTION_SESSION_KEY, ""),
        workspace_id=workspace_id, defaults={"user_id": user_id, "state": state, "revision": 1},
    )
    return created
