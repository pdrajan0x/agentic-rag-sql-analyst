"""Exercise the role-specific workflows with fixture accounts in browser tests."""
from django.contrib.auth.views import LogoutView
from django.urls import path

from apps.accounts.views import SignInView
from .urls import workspace_patterns

urlpatterns = [
    *workspace_patterns,
    path("login/", SignInView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
]
