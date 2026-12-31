import json
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.views.decorators.vary import vary_on_headers

from apps.accounts.permissions import Capability, require_capability
from apps.analytics.gateway import AnalyticsRepairable, AnalyticsTimeout, AnalyticsUnavailable, execute_exploratory_query
from apps.analytics.relations import REPORTING_COLUMNS, REPORTING_SCHEMA
from apps.analytics.sql_validation import InvalidQuery, ROW_LIMIT
from apps.commerce.models import Dataset

from .views import workspace_context


class QueryForm(forms.Form):
    query = forms.CharField(
        label="SQL query", max_length=4096,
        initial="SELECT city, COUNT(*) AS order_lines\nFROM reporting.order_lines\nGROUP BY city\nORDER BY city;",
        widget=forms.Textarea(attrs={"rows": 7, "spellcheck": "false", "autocapitalize": "off"}),
    )
    parameters = forms.CharField(
        label="Parameters (optional)", required=False, max_length=8192,
        help_text='Bind a value like :city in SQL with {"city": "Mumbai"}.',
        widget=forms.Textarea(attrs={"rows": 2, "spellcheck": "false", "autocapitalize": "off"}),
    )

    def clean_parameters(self):
        raw = self.cleaned_data["parameters"]
        if not raw:
            return {}
        try:
            parameters = json.loads(raw, parse_float=Decimal)
        except (ValueError, InvalidOperation, RecursionError):
            raise forms.ValidationError("Enter a JSON object with named values.") from None
        if not isinstance(parameters, dict):
            raise forms.ValidationError("Enter a JSON object with named values.")
        return parameters


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def sql_query(request):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.INSPECT_SQL)
    dataset = Dataset.objects.filter(workspace_id=membership.workspace_id).first()
    submitted = request.method == "POST"
    if submitted and request.POST.get("workspace_id") != str(membership.workspace_id):
        context["workspace_changed"] = True
    elif dataset:
        form = QueryForm(request.POST if submitted else None, label_suffix="")
        context.update(
            form=form, snapshot=dataset.snapshot, row_limit=ROW_LIMIT,
            relations=tuple((f"{REPORTING_SCHEMA}.{name}", columns) for name, columns in REPORTING_COLUMNS.items()),
        )
        if form.is_valid():
            try:
                context["result"] = execute_exploratory_query(
                    workspace_id=membership.workspace_id, snapshot=dataset.snapshot,
                    query=form.cleaned_data["query"], parameters=form.cleaned_data["parameters"],
                )
            except (InvalidQuery, AnalyticsRepairable) as error:
                form.add_error("query", str(error))
            except AnalyticsTimeout:
                context["query_error"] = "The query timed out. Narrow its filters and try again."
            except AnalyticsUnavailable:
                context["query_error"] = "SQL is currently unavailable for this workspace."

    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-History-Restore-Request") != "true"
    template = "workspace/sql_query_panel.html" if fragment else "workspace/sql_query.html"
    return render(request, template, context)
