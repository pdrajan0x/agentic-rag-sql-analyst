from time import monotonic
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.views.decorators.vary import vary_on_headers

from apps.accounts.permissions import (
    WORKSPACE_SESSION_KEY,
    Capability,
    active_membership,
    allows,
    memberships_for,
    require_capability,
)
from apps.analytics.metrics import NET_SALES, compare_city_net_sales
from apps.assistant.budget import InvestigationBudget
from apps.assistant.conversation import SELECTION_SESSION_KEY, SalesContext, context_records, save_context
from apps.assistant.metric_routing import MetricRequest
from apps.assistant.quota import CLOUDFLARE_EMBEDDING_MODEL
from apps.assistant.run_capture import capture_run
from apps.assistant.runtime import start_broker
from apps.assistant.workflow import investigate
from apps.commerce.models import Dataset, Order

from .forms import AskForm, MemberForm
from .sales_report import NetSalesForm, inr, percent, result_context
from .services import LastWorkspaceAdminError, change_membership


def workspace_context(request):
    memberships = list(memberships_for(request.user))
    if getattr(request, "public_workspace", False):
        memberships = [item for item in memberships if item.workspace_id == request.session[WORKSPACE_SESSION_KEY]]
        for item in memberships:
            item.workspace.name = "Commerce analytics"
    membership = active_membership(request, memberships)
    return {
        "memberships": memberships,
        "membership": membership,
        "may_ask": membership and allows(membership, Capability.ASK),
        "may_read_reports": membership and allows(membership, Capability.READ_REPORTS),
        "may_save": membership and allows(membership, Capability.SAVE_REPORTS),
        "may_inspect_sql": membership and allows(membership, Capability.INSPECT_SQL),
        "may_manage": membership and allows(membership, Capability.MANAGE_WORKSPACE),
    }


def _filter_editor(dataset, sales, data=None):
    if dataset is None or sales is None:
        return None
    current = sales.request
    return NetSalesForm(dataset=dataset, data=data, initial={
        "prior_month": current.prior_month, "current_month": current.current_month,
        "category": current.category, "city": current.city,
    })


AI_FAILURE_LABELS = {
    "invalid response": "Invalid AI response",
    "rejected": "AI request rejected",
    "quota": "Free AI quota reached",
    "quota unavailable": "AI quota check unavailable",
    "rate limited": "AI rate limit reached",
    "timed out": "AI request timed out",
    "circuit": "AI provider temporarily paused",
    "embedding unavailable": "AI search unavailable",
}


def _ai_source(attempts):
    if not attempts:
        return "No AI call"

    search_completed = False
    model = failure = ""
    for attempt in attempts:
        if attempt.outcome != "completed":
            # An unconfigured fallback must not mask the primary provider's reason.
            failure = AI_FAILURE_LABELS.get(attempt.outcome, failure or "AI provider unavailable")
        elif attempt.model == CLOUDFLARE_EMBEDDING_MODEL:
            search_completed = True
        else:
            failure = ""
            model = "Offline test model" if attempt.provider == "fake" else (
                f"Live AI · {attempt.provider.title()} · {attempt.model}"
            )

    if search_completed and not model:
        model = "AI search completed" if failure else "AI search only"
    return " · ".join(filter(None, (model, failure)))


def _analysis_sources(attempts, steps):
    reads = sum(
        1 for step in steps if not step.get("failed") and step.get("database")
        and (step.get("statements") or step["label"] == "Validate and execute reporting SQL")
    )
    return {"model": _ai_source(attempts), "reads": reads, "database": any(step.get("database") for step in steps)}


def _context_token(record):
    return f"{record.pk}:{record.revision}" if record else ""


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def ask(request):
    budget = InvestigationBudget()
    context = workspace_context(request)
    membership = context["membership"]
    submitted = request.method == "POST"
    if submitted:
        require_capability(membership, Capability.ASK)
    if context["may_ask"]:
        workspace_id = membership.workspace_id
        user_id = request.user.pk
        records = context_records(request.session, user_id, workspace_id)
        record = records.first()
        action = request.POST.get("action", "question")
        context_token = _context_token(record)
        context_matches = request.POST.get("context_token", context_token) == context_token
        if submitted and not context_matches:
            context["context_status"] = "The conversation filters changed. Review them and submit again."
        elif submitted and action == "clear":
            if record:
                records.filter(pk=record.pk, revision=record.revision).delete()
            record = records.first()
            if not record:
                context["context_status"] = "Conversation filters cleared."
        dataset = Dataset.objects.filter(workspace_id=workspace_id).first()
        sales = SalesContext.from_state(record.state) if record else None
        if sales and (dataset is None or sales.snapshot != dataset.snapshot):
            sales = None
        form = AskForm(request.POST if submitted and action == "question" else None)
        filter_form = _filter_editor(dataset, sales, request.POST if submitted and action == "filters" and context_matches else None)
        earliest = None
        if dataset:
            earliest = Order.objects.filter(workspace_id=workspace_id, placed_at__lte=dataset.snapshot).order_by(
                "placed_at",
            ).values_list("placed_at", flat=True).first()
        context.update(ask_form=form, dataset=dataset, earliest_order=earliest)
        question_valid = submitted and action == "question" and form.is_valid()
        filters_valid = submitted and action == "filters" and filter_form is not None and filter_form.is_valid()
        if context_matches and (question_valid or filters_valid):
            filters = None
            question, ranking = "Apply edited sales filters", ""
            if question_valid:
                question, ranking = form.cleaned_data["question"], form.cleaned_data["ranking"]
            elif filters_valid:
                fields = filter_form.cleaned_data
                filters = MetricRequest(
                    fields["prior_month"], fields["current_month"], sales.request.rank,
                    fields["category"] or None, fields["city"] or None,
                )
            started = monotonic()
            with budget.step("Prepare analysis"):
                broker = start_broker(synthetic=membership.workspace.is_synthetic, deadline=budget.deadline)
            result = investigate(
                user_id=user_id, workspace_id=workspace_id, question=question, ranking=ranking, broker=broker,
                previous=sales, filters=filters, budget=budget,
            )
            elapsed = round((monotonic() - started) * 1000, 2)
            try:
                context["investigation_run"] = capture_run(
                    user_id=user_id, workspace_id=workspace_id, question=question, result=result,
                    broker=broker, budget=budget, started=started,
                )
            except DatabaseError:
                context["history_unavailable"] = True
            if result.status == "answered" and (result.sales_context or result.return_comparison or result.policy_search):
                saved = save_context(
                    records=records, session=request.session, user_id=user_id, workspace_id=workspace_id, previous=record, result=result,
                )
                if not saved:
                    context["context_status"] = "Another request updated the conversation filters. The current filters are shown below."
                record = records.first()
                sales = SalesContext.from_state(record.state) if record else None
                filter_form = _filter_editor(dataset, sales)
            rows = result.rows
            if result.metric == NET_SALES:
                rows = tuple(
                    (city, inr(before), inr(after), inr(change, signed=True), percent(rate))
                    for city, before, after, change, rate in rows
                )
            if result.sales_change:
                change = result.sales_change
                context["sales_effects"] = (
                    ("Gross sales", inr(change.gross, signed=True)),
                    ("Line discounts", inr(-change.discounts, signed=True)),
                    ("Successful refunds", inr(-change.refunds, signed=True)),
                    ("Net sales change", inr(change.net, signed=True)),
                    ("Unexplained accounting difference", inr(change.unexplained, signed=True)),
                )
            context.update(
                answer=result, answer_rows=rows, provider_attempts=broker.attempts,
                steps=budget.steps, elapsed=elapsed,
                sources=_analysis_sources(broker.attempts, budget.steps),
                show_run_evidence=result.status == "answered" or bool(
                    result.schema_source_ids or result.policy_search or broker.attempts
                ),
            )
        suggestions = [
            "How many orders per city?",
            "Compare net sales by city in November 2025 versus October 2025, then apply electronics only",
            "Which cities had the highest net sales in November 2025?",
            "Why did net sales fall in Mumbai for electronics in November 2025 versus October 2025?",
            "Which cities had the largest electronics net sales declines in November 2025 versus October 2025, and how many approved returns were late?",
            "What was the RET-ELEC policy on 24 November 2025?",
            "List all the cities",
        ]
        if sales and sales.cities:
            suggestions.insert(0, "Using those cities and the same category, how many approved returns were late?")
            suggestions.insert(0, "Apply electronics only")
        context.update(
            sales_context=sales, filter_form=filter_form, context_token=_context_token(record),
            suggestions=[prompt for prompt in suggestions if prompt != form["question"].value()],
        )
    is_fragment = request.headers.get("HX-Request") == "true" and (
        request.headers.get("HX-History-Restore-Request") != "true"
    )
    template = "workspace/ask_panel.html" if is_fragment else "workspace/ask.html"
    return render(request, template, context)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def workspaces(request):
    context = workspace_context(request)
    if request.method == "POST":
        slug = request.POST.get("workspace")
        chosen = next((m for m in context["memberships"] if m.workspace.slug == slug), None)
        if chosen is None:
            raise PermissionDenied
        active = context["membership"]
        if not active or active.workspace_id != chosen.workspace_id:
            if active:
                context_records(request.session, request.user.pk, active.workspace_id).delete()
            request.session[SELECTION_SESSION_KEY] = uuid4().hex
        request.session[WORKSPACE_SESSION_KEY] = chosen.workspace_id
        return redirect("workspace:ask")
    return render(request, "workspace/select.html", context)


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def access(request):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.MANAGE_WORKSPACE)
    workspace = membership.workspace
    fragment = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )
    form = MemberForm(request.POST if request.method == "POST" else None)
    status = None

    if request.method == "POST" and form.is_valid():
        action = request.POST.get("action")
        if action not in {"save", "remove"}:
            form.add_error(None, "Choose an access action.")
        else:
            try:
                change_membership(
                    workspace=workspace,
                    actor=request.user,
                    member=form.cleaned_data["username"],
                    role=form.cleaned_data["role"] if action == "save" else None,
                )
            except LastWorkspaceAdminError as error:
                form.add_error(None, str(error))
            else:
                if action == "remove" and form.cleaned_data["username"] == request.user:
                    messages.success(request, "Your workspace access was removed.")
                    response = redirect("workspace:ask")
                    if fragment:
                        response.status_code = 200
                        response["HX-Redirect"] = response.url
                    return response
                if not fragment or not workspace.memberships.filter(
                    user=request.user, role=membership.Role.ADMIN,
                ).exists():
                    messages.success(request, "Workspace access updated.")
                    response = redirect("workspace:ask" if form.cleaned_data["username"] == request.user else "workspace:access")
                    if fragment:
                        response.status_code = 200
                        response["HX-Redirect"] = response.url
                    return response
                status = "Workspace access updated."
                form = MemberForm()

    context.update({
        "form": form,
        "status": status,
        "workspace_members": workspace.memberships.select_related("user").order_by("user__username"),
    })
    template = "workspace/access_panel.html" if fragment else "workspace/access.html"
    return render(request, template, context)


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def net_sales(request):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.READ_REPORTS)
    dataset = Dataset.objects.filter(workspace_id=membership.workspace_id).first()
    if dataset:
        form = NetSalesForm(dataset=dataset, data=request.POST if request.method == "POST" else None)
        context.update(form=form, definition=NET_SALES)
        if form.is_valid():
            filters = form.cleaned_data
            results = compare_city_net_sales(
                workspace_id=membership.workspace_id,
                prior_month=filters["prior_month"],
                current_month=filters["current_month"],
                category_slug=filters["category"] or None,
                city=filters["city"] or None,
                snapshot=dataset.snapshot,
            )
            context["report"] = result_context(results, form)

    is_fragment = request.headers.get("HX-Request") == "true" and (
        request.headers.get("HX-History-Restore-Request") != "true"
    )
    template = "workspace/net_sales_panel.html" if is_fragment else "workspace/net_sales.html"
    return render(request, template, context)
