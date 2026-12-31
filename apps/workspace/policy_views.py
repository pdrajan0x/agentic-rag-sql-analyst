from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from django.views.decorators.vary import vary_on_headers

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, require_capability
from apps.commerce.models import Category, OrderItem
from apps.knowledge.models import PolicyChunk
from apps.knowledge.retrieval import PolicyPassageUnavailable, get_citation
from apps.knowledge.rules import (
    PolicyRuleError, approve_policy_rule, list_approved_policy_rules, rule_source_current, withdraw_policy_rule,
)

from .forms import ReturnRuleForm
from .views import workspace_context


def _citation(request, workspace_id, passage_id, event_on=None):
    try:
        return get_citation(
            user_id=request.user.pk, workspace_id=workspace_id, passage_id=passage_id, event_on=event_on,
        )
    except PolicyPassageUnavailable:
        raise Http404 from None


def _admin_workspace(request, context):
    membership = context["membership"]
    require_capability(membership, Capability.MANAGE_WORKSPACE)
    workspace_id = membership.workspace_id
    Workspace.objects.select_for_update(no_key=True).get(pk=workspace_id)
    current = Membership.objects.filter(workspace_id=workspace_id, user=request.user, user__is_active=True).first()
    require_capability(current, Capability.MANAGE_WORKSPACE)
    return workspace_id


@never_cache
@login_required
@require_safe
def policy_citation(request, workspace_id, passage_id, revision, content_hash):
    context = workspace_context(request)
    membership = context["membership"]
    if not membership or membership.workspace_id != workspace_id:
        raise Http404
    raw_date = request.GET.get("on")
    try:
        event_on = date.fromisoformat(raw_date) if raw_date else None
    except ValueError:
        raise Http404 from None
    citation = _citation(request, workspace_id, passage_id, event_on)
    if citation.content_hash != content_hash or citation.source_revision != revision:
        raise Http404
    context.update(citation=citation, event_on=event_on)
    return render(request, "workspace/policy_citation.html", context)


@never_cache
@login_required
@require_safe
@transaction.atomic
def policy_rules(request):
    context = workspace_context(request)
    workspace_id = _admin_workspace(request, context)
    context.update(
        sources=PolicyChunk.objects.filter(document__workspace_id=workspace_id, document__area="returns")
        .select_related("document").order_by("document__title", "document__document_id", "-document__version", "position"),
        rules=tuple(
            (rule, rule_source_current(rule))
            for rule in list_approved_policy_rules(user_id=request.user.pk, workspace_id=workspace_id)
        ),
    )
    return render(request, "workspace/policy_rules.html", context)


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def policy_approve(request, passage_id):
    context = workspace_context(request)
    workspace_id = _admin_workspace(request, context)
    citation = _citation(request, workspace_id, passage_id)
    if citation.area != "returns":
        raise Http404

    current = Category.objects.filter(workspace_id=workspace_id).values_list("slug", "name")
    historical = OrderItem.objects.filter(workspace_id=workspace_id).order_by("category_name", "category_slug").values_list(
        "category_slug", "category_name",
    ).distinct()
    categories = dict(historical)
    categories.update(dict(current))
    form = ReturnRuleForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_hash": citation.content_hash, "expected_revision": citation.source_revision},
        categories=sorted(categories.items(), key=lambda item: (item[1].casefold(), item[0])),
    )
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-History-Restore-Request") != "true"
    if request.method == "POST" and form.is_valid():
        fields = form.cleaned_data
        try:
            approve_policy_rule(
                user_id=request.user.pk, workspace_id=workspace_id, chunk_id=passage_id, category_slug=fields["category"],
                max_days=fields["max_days"], expected_hash=fields["expected_hash"], expected_revision=fields["expected_revision"],
            )
        except PolicyRuleError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, "Return rule approved.")
            response = redirect("workspace:policy_rules")
            if fragment:
                response.status_code = 200
                response["HX-Redirect"] = response.url
            return response
    context.update(citation=citation, form=form)
    return render(request, "workspace/policy_approval_panel.html" if fragment else "workspace/policy_approval.html", context)


@never_cache
@login_required
@require_POST
@transaction.atomic
def policy_withdraw(request, rule_id):
    context = workspace_context(request)
    workspace_id = _admin_workspace(request, context)
    try:
        withdraw_policy_rule(user_id=request.user.pk, workspace_id=workspace_id, rule_id=rule_id)
    except PolicyRuleError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Return rule withdrawn.")
    return redirect("workspace:policy_rules")
