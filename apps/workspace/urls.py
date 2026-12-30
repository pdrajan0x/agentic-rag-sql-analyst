from django.urls import path

from . import views

app_name = "workspace"

urlpatterns = [
    path("ask/", views.ask, name="ask"),
    path("workspaces/", views.workspaces, name="workspaces"),
    path("settings/access/", views.access, name="access"),
]
