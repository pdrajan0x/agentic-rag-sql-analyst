from django.urls import path

from . import policy_views, views

app_name = "workspace"

urlpatterns = [
    path("ask/", views.ask, name="ask"),
    path("reports/net-sales/", views.net_sales, name="net_sales"),
    path("workspaces/", views.workspaces, name="workspaces"),
    path("settings/access/", views.access, name="access"),
    path("settings/policies/", policy_views.policy_rules, name="policy_rules"),
    path("settings/policies/passages/<int:passage_id>/", policy_views.policy_approve, name="policy_approve"),
    path("settings/policies/rules/<int:rule_id>/withdraw/", policy_views.policy_withdraw, name="policy_withdraw"),
    path(
        "policies/<int:workspace_id>/passages/<int:passage_id>/<int:revision>/<str:content_hash>/",
        policy_views.policy_citation, name="policy_citation",
    ),
]
