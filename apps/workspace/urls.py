from django.urls import path

from . import catalog_views, data_views, policy_views, query_views, report_views, run_actions, settings_views, views

app_name = "workspace"

urlpatterns = [
    path("overview/", data_views.overview, name="overview"),
    path("schema/", data_views.schema, name="schema"),
    path("ask/", views.ask, name="ask"),
    path("query/", query_views.sql_query, name="sql_query"),
    path("catalog/", catalog_views.catalog, name="catalog"),
    path("history/", report_views.run_history, name="run_history"),
    path("reports/", report_views.saved_reports, name="saved_reports"),
    path("reports/net-sales/", views.net_sales, name="net_sales"),
    path("runs/<uuid:run_id>/", report_views.run_detail, name="run_detail"),
    path("runs/<uuid:run_id>/evidence/", report_views.run_evidence, name="run_evidence"),
    path("runs/<uuid:run_id>/save/", report_views.run_save, name="run_save"),
    path("runs/<uuid:run_id>/rerun/", run_actions.run_rerun, name="run_rerun"),
    path("runs/<uuid:run_id>/export.csv", report_views.run_export, name="run_export"),
    path("runs/<uuid:run_id>/print/", report_views.run_print, name="run_print"),
    path("workspaces/", views.workspaces, name="workspaces"),
    path("settings/", settings_views.workspace_settings, name="workspace_settings"),
    path("settings/access/", views.access, name="access"),
    path("settings/policies/", policy_views.policy_rules, name="policy_rules"),
    path("settings/policies/passages/<int:passage_id>/", policy_views.policy_approve, name="policy_approve"),
    path("settings/policies/rules/<int:rule_id>/withdraw/", policy_views.policy_withdraw, name="policy_withdraw"),
    path(
        "policies/<int:workspace_id>/passages/<int:passage_id>/<int:revision>/<str:content_hash>/",
        policy_views.policy_citation, name="policy_citation",
    ),
]
