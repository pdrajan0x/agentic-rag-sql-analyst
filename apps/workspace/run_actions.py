from datetime import date
from time import monotonic

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts.permissions import Capability, require_capability
from apps.analytics.metrics import NET_SALES
from apps.assistant.budget import InvestigationBudget
from apps.assistant.metric_routing import MetricRequest
from apps.assistant.run_capture import capture_run
from apps.assistant.runs import get_run
from apps.assistant.runtime import Broker
from apps.assistant.workflow import investigate

from .views import workspace_context


def can_rerun(snapshot):
    metric = snapshot.result.get("metric") or {}
    return bool(
        snapshot.run.saved_at and metric.get("id") == NET_SALES.id and metric.get("version") == NET_SALES.version
        and snapshot.result.get("filters") and not snapshot.result.get("return_comparison")
        and not snapshot.result.get("prior_outputs"),
    )


@never_cache
@login_required
@require_POST
def run_rerun(request, run_id):
    membership = workspace_context(request)["membership"]
    require_capability(membership, Capability.ASK)
    scope = {"user_id": request.user.pk, "workspace_id": membership.workspace_id}
    source = get_run(**scope, run_id=run_id, capability=Capability.ASK)
    if not can_rerun(source):
        raise Http404
    filters = source.result["filters"]
    metric_request = MetricRequest(
        date.fromisoformat(filters["prior_month"]), date.fromisoformat(filters["current_month"]),
        filters["rank"], filters["category"], filters["city"],
    )
    started = monotonic()
    budget = InvestigationBudget()
    broker = Broker((), deadline=budget.deadline)
    question = "Rerun saved Net Sales report"
    result = investigate(
        **scope, question=question, broker=broker, filters=metric_request, budget=budget,
        explain_filters=bool(source.result.get("sales_change")),
    )
    run = capture_run(**scope, question=question, result=result, broker=broker, budget=budget, started=started)
    messages.success(request, "Opened a new investigation from the saved filters.")
    return redirect("workspace:run_detail", run_id=run.pk)
