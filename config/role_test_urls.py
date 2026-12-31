"""Exercise role-specific workflows with fixture accounts in tests."""
from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import path

from apps.accounts.views import SignInView
from .urls import workspace_patterns

urlpatterns = [
    *workspace_patterns,
    path("admin/", admin.site.urls),
    path("login/", SignInView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
]
