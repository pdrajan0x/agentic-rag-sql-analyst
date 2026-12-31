from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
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
from apps.assistant.runtime import start_broker
from apps.assistant.workflow import investigate
from apps.commerce.models import Dataset, Order

from .forms import AskForm, MemberForm
from .sales_report import NetSalesForm, inr, percent, result_context
from .services import LastWorkspaceAdminError, change_membership


def workspace_context(request):
    memberships = list(memberships_for(request.user))
    membership = active_membership(request, memberships)
    return {
        "memberships": memberships,
        "membership": membership,
        "may_ask": membership and allows(membership, Capability.ASK),
        "may_read_reports": membership and allows(membership, Capability.READ_REPORTS),
        "may_manage": membership and allows(membership, Capability.MANAGE_WORKSPACE),
    }


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def ask(request):
    context = workspace_context(request)
    membership = context["membership"]
    submitted = request.method == "POST"
    if submitted:
        require_capability(membership, Capability.ASK)
    if context["may_ask"]:
        dataset = Dataset.objects.filter(workspace_id=membership.workspace_id).first()
        form = AskForm(request.POST if submitted else None)
        earliest = None
        if dataset:
            earliest = Order.objects.filter(workspace_id=membership.workspace_id, placed_at__lte=dataset.snapshot).order_by(
                "placed_at",
            ).values_list("placed_at", flat=True).first()
        context.update(ask_form=form, dataset=dataset, earliest_order=earliest)
        if submitted and dataset and form.is_valid():
            broker = start_broker(synthetic=membership.workspace.is_synthetic)
            result = investigate(
                user_id=request.user.pk, workspace_id=membership.workspace_id,
                question=form.cleaned_data["question"], ranking=form.cleaned_data["ranking"], broker=broker,
            )
            rows = result.rows
            if result.metric == NET_SALES:
                rows = tuple(
                    (city, inr(before), inr(after), inr(change, signed=True), percent(rate))
                    for city, before, after, change, rate in rows
                )
            context.update(answer=result, answer_rows=rows, provider_attempts=broker.attempts)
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
