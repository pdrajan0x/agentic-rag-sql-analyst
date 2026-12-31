import csv
import re
import unicodedata
from datetime import date, datetime, time
from decimal import Decimal
from io import StringIO

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.decorators.vary import vary_on_headers

from apps.accounts.permissions import Capability, require_capability
from apps.analytics.metrics import NET_SALES, REPORT_TIME_ZONE
from apps.assistant.runs import get_run, list_runs, save_run

from .run_actions import can_rerun
from .sales_report import inr, percent
from .views import workspace_context

PAGE_SIZE = 25
CSV_MAX_ROWS = 200
CSV_MAX_BYTES = 32 * 1024
FORMULA_MARKERS = frozenset("=+-@")
CSV_LEADING_IGNORABLE = re.compile(r"^[\s\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]+")
DECIMAL_CELL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?\Z")


class RunFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=100, label="Search questions", widget=forms.TextInput(attrs={"type": "search"}))
    start = forms.DateField(required=False, label="From", widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(required=False, label="Through", widget=forms.DateInput(attrs={"type": "date"}))
    status = forms.ChoiceField(required=False, choices=(
        ("", "All statuses"), ("answered", "Answered"), ("clarification", "Needs clarification"),
        ("unavailable", "Unavailable"), ("rejected", "Rejected"),
    ))

    def __init__(self, *args, saved, **kwargs):
        super().__init__(*args, **kwargs)
        if saved:
            self.fields.pop("status")
            self.fields["q"].label = "Search your questions or a report owner"

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end and start > end:
            self.add_error("end", "Choose a date on or after the start date.")
        return cleaned


def _fragment(request):
    return request.headers.get("HX-Request") == "true" and request.headers.get("HX-History-Restore-Request") != "true"


def _render_run_list(request, *, saved):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.READ_REPORTS if saved else Capability.ASK)
    form = RunFilterForm(request.GET or None, saved=saved)
    filters = form.cleaned_data if form.is_valid() else {}
    search = filters.get("q", "")
    runs = list_runs(
        user_id=request.user.pk, workspace_id=membership.workspace_id, saved=saved,
        search=search, status=filters.get("status", ""),
    )
    timestamp = "saved_at" if saved else "created_at"
    if start := filters.get("start"):
        runs = runs.filter(**{f"{timestamp}__gte": datetime.combine(start, time.min, REPORT_TIME_ZONE)})
    if end := filters.get("end"):
        runs = runs.filter(**{f"{timestamp}__lte": datetime.combine(end, time.max, REPORT_TIME_ZONE)})
    runs = runs.order_by(f"-{timestamp}", "pk")
    context.update(
        filter_form=form, saved=saved, page=Paginator(runs, PAGE_SIZE).get_page(request.GET.get("page")),
        list_url="workspace:saved_reports" if saved else "workspace:run_history",
    )
    return render(request, "workspace/run_list.html", context)


@never_cache
@login_required
@require_safe
def run_history(request):
    return _render_run_list(request, saved=False)


@never_cache
@login_required
@require_safe
def saved_reports(request):
    return _render_run_list(request, saved=True)


def _run_context(request, run_id, *, capability=Capability.READ_REPORTS):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, capability)
    snapshot = get_run(user_id=request.user.pk, workspace_id=membership.workspace_id, run_id=run_id, capability=capability)
    run = snapshot.run
    result = snapshot.result
    event_on = (result.get("policy") or {}).get("event_on")
    columns, rows, decimal_columns = _run_data(result)
    shown_rows = rows
    if (result.get("metric") or {}).get("id") == NET_SALES.id and len(columns) == 5 and set(decimal_columns) == {1, 2, 3, 4}:
        shown_rows = tuple(
            (city, inr(Decimal(before)), inr(Decimal(after)), inr(Decimal(delta), signed=True),
             percent(Decimal(rate) if rate is not None else None)) for city, before, after, delta, rate in rows
        )
    context.update(
        run=run, result=result, evidence=snapshot, show_question=run.owner_id == request.user.pk,
        result_columns=columns, result_rows=shown_rows, citation_event_on=date.fromisoformat(event_on) if event_on else None,
        can_export=snapshot.can_inspect and run.status == "answered" and bool(rows),
        can_save=snapshot.can_save and run.status == "answered" and not run.saved_at,
        can_rerun=context["may_ask"] and can_rerun(snapshot),
    )
    return context


@never_cache
@login_required
@require_safe
def run_detail(request, run_id):
    return render(request, "workspace/run_detail.html", _run_context(request, run_id))


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_safe
def run_evidence(request, run_id):
    template = "workspace/run_evidence_content.html" if _fragment(request) else "workspace/run_evidence.html"
    return render(request, template, _run_context(request, run_id))


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_POST
def run_save(request, run_id):
    membership = workspace_context(request)["membership"]
    require_capability(membership, Capability.SAVE_REPORTS)
    save_run(user_id=request.user.pk, workspace_id=membership.workspace_id, run_id=run_id)
    messages.success(request, "Report saved.")
    response = redirect("workspace:run_detail", run_id=run_id)
    if _fragment(request):
        response.status_code = 200
        response["HX-Redirect"] = response.url
    return response


def _run_data(result):
    comparisons = result.get("return_comparison")
    if comparisons:
        return ("Return status", "Requests"), (
            ("Late", comparisons["late"]), ("On time", comparisons["on_time"]),
            ("Eligible", comparisons["eligible"]), ("Needs review", comparisons["needs_review"]),
            ("Total approved", comparisons["total_approved"]),
        ), ()
    return result.get("columns", ()), result.get("rows", ()), result.get("decimal_columns", ())


def _csv_field(value, *, decimal=False):
    if not isinstance(value, str):
        return value
    if decimal and DECIMAL_CELL.fullmatch(value):
        return value
    comparison = CSV_LEADING_IGNORABLE.sub("", unicodedata.normalize("NFKC", value))
    if value[:1] in ("\t", "\r", "\n") or comparison[:1] in FORMULA_MARKERS:
        return "'" + value
    return value


@never_cache
@login_required
@require_safe
def run_export(request, run_id):
    context = _run_context(request, run_id, capability=Capability.INSPECT_SQL)
    result = context["result"]
    columns, rows, decimal_columns = _run_data(result)
    if not context["can_export"] or not columns:
        return HttpResponse("This result does not have rows to export.", status=404, content_type="text/plain; charset=utf-8")
    if len(rows) > CSV_MAX_ROWS:
        return HttpResponse("The result exceeds the CSV row limit.", status=413, content_type="text/plain; charset=utf-8")

    stream = StringIO(newline="")
    writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
    writer.writerow(_csv_field(value) for value in columns)
    for row in rows:
        writer.writerow(_csv_field(value, decimal=column in decimal_columns) for column, value in enumerate(row))
    content = stream.getvalue().encode("utf-8")
    if len(content) > CSV_MAX_BYTES:
        return HttpResponse("The result exceeds the CSV size limit.", status=413, content_type="text/plain; charset=utf-8")

    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="report-{context["run"].pk}.csv"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@never_cache
@login_required
@require_safe
def run_print(request, run_id):
    return render(request, "workspace/run_print.html", _run_context(request, run_id))
