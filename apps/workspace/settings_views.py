from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.accounts.permissions import Capability, require_capability
from apps.assistant.runtime import live_quota_overview

from .views import workspace_context


@never_cache
@login_required
@require_safe
def workspace_settings(request):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.MANAGE_WORKSPACE)
    context.update(
        live_enabled=settings.AI_ENABLED,
        offline_enabled=settings.AI_FAKE_ENABLED and membership.workspace.is_synthetic,
        provider_statuses=live_quota_overview(),
    )
    return render(request, "workspace/settings.html", context)
