from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.db import DatabaseError
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.views.generic import RedirectView

from apps.accounts.views import SignInView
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


urlpatterns = [
    path("", RedirectView.as_view(pattern_name="workspace:ask"), name="home"),
    path("health/", health, name="health"),
    path("ready/", ready, name="ready"),
    path("login/", SignInView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("admin/", admin.site.urls),
    path("", include("apps.workspace.urls")),
]
