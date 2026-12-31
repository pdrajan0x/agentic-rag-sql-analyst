from django.db import DatabaseError
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.views.generic import RedirectView

from apps.assistant.models import InvestigationRun


@never_cache
@require_safe
def health(request):
    return JsonResponse({"status": "ok"})


@never_cache
@require_safe
def ready(request):
    request.get_host()
    try:
        InvestigationRun.objects.exists()
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ready"})


workspace_patterns = [
    path("", RedirectView.as_view(pattern_name="workspace:overview"), name="home"),
    path("health/", health, name="health"),
    path("ready/", ready, name="ready"),
    path("", include("apps.workspace.urls")),
]

urlpatterns = [
    *workspace_patterns,
    path("login/", RedirectView.as_view(pattern_name="workspace:overview"), name="login"),
    path("logout/", RedirectView.as_view(pattern_name="workspace:overview"), name="logout"),
]
