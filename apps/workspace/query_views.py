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


EXAMPLES = [
    {
        "title": "City volume", "params": "",
        "query": """SELECT city,
       COUNT(*) AS order_lines,
       SUM(quantity) AS units,
       COUNT(DISTINCT category_slug) AS categories
FROM reporting.order_lines
GROUP BY city
ORDER BY order_lines DESC, city;""",
    },
    {
        "title": "Category revenue", "params": '{"status": "completed"}',
        "query": """WITH credits AS (
    SELECT line_id, SUM(amount) AS refunded
    FROM reporting.refund_allocations
    GROUP BY line_id
)
SELECT o.category_slug,
       SUM(o.quantity * o.unit_price - o.line_discount
           - COALESCE(c.refunded, 0)) AS net_sales
FROM reporting.order_lines AS o
LEFT JOIN credits AS c ON o.line_id = c.line_id
WHERE o.order_status = :status
GROUP BY o.category_slug
ORDER BY net_sales DESC;""",
    },
    {
        "title": "Refund exposure", "params": '{"status": "completed"}',
        "query": """WITH credits AS (
    SELECT line_id, SUM(amount) AS refunded
    FROM reporting.refund_allocations
    GROUP BY line_id
)
SELECT o.city, COUNT(*) AS completed_lines,
       COUNT(c.line_id) AS refunded_lines,
       SUM(COALESCE(c.refunded, 0)) AS total_refunds
FROM reporting.order_lines AS o
LEFT JOIN credits AS c ON o.line_id = c.line_id
WHERE o.order_status = :status
GROUP BY o.city
ORDER BY total_refunds DESC;""",
    },
    {
        "title": "Discount analysis", "params": '{"status": "completed", "minimum": 2}',
        "query": """SELECT city, category_slug, SUM(quantity) AS units,
       SUM(line_discount) AS discounts,
       ROUND(AVG(unit_price), 2) AS average_unit_price
FROM reporting.order_lines
WHERE order_status = :status
GROUP BY city, category_slug
HAVING SUM(quantity) >= :minimum
ORDER BY discounts DESC, city, category_slug;""",
    },
    {
        "title": "Order mix", "params": "",
        "query": """SELECT order_status,
       COUNT(*) AS order_lines,
       COUNT(DISTINCT city) AS cities,
       SUM(quantity) AS units,
       ROUND(AVG(quantity), 2) AS units_per_line
FROM reporting.order_lines
GROUP BY order_status
ORDER BY order_lines DESC;""",
    },
    {
        "title": "Price range", "params": "",
        "query": """SELECT category_slug,
       MIN(unit_price) AS lowest_price,
       MAX(unit_price) AS highest_price,
       ROUND(SUM(quantity * unit_price)
             / NULLIF(SUM(quantity), 0), 2) AS weighted_price
FROM reporting.order_lines
GROUP BY category_slug
ORDER BY weighted_price DESC;""",
    },
    {
        "title": "Refund size", "params": "",
        "query": """WITH credits AS (
    SELECT line_id, SUM(amount) AS refunded
    FROM reporting.refund_allocations
    GROUP BY line_id
)
SELECT o.category_slug, COUNT(*) AS refunded_lines,
       ROUND(AVG(c.refunded), 2) AS average_refund,
       MAX(c.refunded) AS largest_refund
FROM reporting.order_lines AS o
JOIN credits AS c ON o.line_id = c.line_id
GROUP BY o.category_slug
ORDER BY average_refund DESC;""",
    },
    {
        "title": "City demand", "params": '{"city": "Mumbai", "status": "completed"}',
        "query": """SELECT category_slug,
       SUM(quantity) AS units,
       SUM(quantity * unit_price - line_discount) AS sales_before_refunds
FROM reporting.order_lines
WHERE city = :city AND order_status = :status
GROUP BY category_slug
ORDER BY units DESC, category_slug;""",
    },
]


class QueryForm(forms.Form):
    query = forms.CharField(
        label="SQL query", max_length=4096,
        initial=EXAMPLES[0]["query"],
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
            form=form, snapshot=dataset.snapshot, row_limit=ROW_LIMIT, examples=EXAMPLES,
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
