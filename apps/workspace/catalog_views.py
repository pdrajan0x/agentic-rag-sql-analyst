import re

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import render
from django.utils.timezone import localdate
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.views.decorators.vary import vary_on_headers

from apps.accounts.permissions import Capability, allows, require_capability
from apps.catalog.glossary import METRICS, reviewed_examples
from apps.catalog.sync import StaleCatalog, require_current_snapshot

from .views import workspace_context

AREAS = (
    ("customers", "Customers"),
    ("products", "Products"),
    ("sales", "Sales"),
    ("finance", "Finance"),
    ("inventory", "Inventory"),
    ("suppliers", "Suppliers"),
    ("logistics", "Logistics"),
    ("support", "Support"),
)
AREA_LABELS = dict(AREAS)
BROWSE_AREAS = {"product_variants": "products", "refund_allocations": "finance"}
WORDS = re.compile(r"[^\W_]+")


class CatalogFilter(forms.Form):
    q = forms.CharField(
        label="Search catalog", required=False, max_length=100,
        widget=forms.TextInput(attrs={"type": "search", "placeholder": "e.g. Net sales"}),
    )
    area = forms.ChoiceField(label="Business area", required=False, choices=[("", "All areas"), *AREAS])


def _card(entry):
    area = BROWSE_AREAS.get(entry["key"], entry["section"])
    if area == "supplier_purchasing":
        area = "suppliers"
    return {
        "key": entry["key"], "title": entry["title"], "description": entry["description"],
        "area": area, "area_label": AREA_LABELS.get(area, area.replace("_", " ").title()),
    }


def _matched(terms, text):
    normalized = " ".join(WORDS.findall(text.casefold()))
    return all(term in normalized for term in terms)


def _entry_search_text(entry, area_label, metrics):
    field_text = (
        f"{column['name']} {column['description']}"
        for column in entry["columns"] if column["sensitivity"] == "business"
    )
    metric_text = (
        " ".join((metric.name, metric.description, *metric.aliases))
        for metric in metrics if entry["key"] in metric.entry_keys
    )
    return " ".join((
        entry["key"], entry["title"], entry["description"], entry["grain"], area_label,
        *entry["aliases"], *field_text, *metric_text,
    ))


def _entry_details(snapshot, entry, cards, may_inspect, effective_on):
    selected = cards[entry["key"]]
    neighbors = []
    for join in snapshot.joins:
        source, target = join["source_key"], join["target_key"]
        if selected["key"] == source:
            neighbor, cardinality = target, "Many to one"
        elif selected["key"] == target:
            neighbor, cardinality = source, "One to many"
        else:
            continue
        neighbors.append({
            "title": cards[neighbor]["title"], "key": neighbor, "cardinality": cardinality,
            "pairs": join["reporting_pairs"] if may_inspect else (),
        })
    examples = reviewed_examples(snapshot, effective_on=effective_on)
    return {
        **selected, "grain": entry["grain"], "neighbors": neighbors,
        "reporting_name": entry["reporting_name"] if may_inspect else "",
        "fields": [
            {
                "name": column["name"].replace("_", " ").capitalize(),
                "reporting_name": column["reporting_name"] if may_inspect else "",
                "description": column["description"], "values": column["values"],
            }
            for column in entry["columns"]
            if column["sensitivity"] == "business" or (may_inspect and column["reporting_name"])
        ],
        "questions": tuple(example.question for example in examples if selected["key"] in example.entry_keys),
    }


@never_cache
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
@login_required
@require_safe
def catalog(request):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.READ_REPORTS)
    form = CatalogFilter(request.GET, label_suffix="")
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-History-Restore-Request") != "true"
    context.update(form=form, catalog_fragment=fragment)
    if form.is_valid():
        try:
            with transaction.atomic():
                snapshot = require_current_snapshot()
        except (DatabaseError, StaleCatalog):
            context["catalog_unavailable"] = True
        else:
            effective_on = localdate()
            cards = {entry["key"]: _card(entry) for entry in snapshot.entries}
            active_metrics = tuple(metric for metric in METRICS if metric.effective_from <= effective_on)
            selected = request.GET.get("entry")
            area = form.cleaned_data["area"]
            query = form.cleaned_data["q"]
            if selected:
                entry = next((entry for entry in snapshot.entries if entry["key"] == selected), None)
                if entry is None:
                    raise Http404
                context["entry"] = _entry_details(
                    snapshot, entry, cards, allows(membership, Capability.INSPECT_SQL), effective_on,
                )
                context["metrics"] = tuple(metric for metric in active_metrics if selected in metric.entry_keys)
            else:
                terms = WORDS.findall(query.casefold())
                eligible_keys = {
                    key for key, card in cards.items() if not area or card["area"] == area
                }
                if not query or terms:
                    context["entries"] = sorted((
                        cards[entry["key"]] for entry in snapshot.entries
                        if entry["key"] in eligible_keys
                        and _matched(terms, _entry_search_text(entry, cards[entry["key"]]["area_label"], active_metrics))
                    ), key=lambda entry: entry["title"])
                    context["metrics"] = tuple(
                        metric for metric in active_metrics if eligible_keys.intersection(metric.entry_keys)
                        and _matched(terms, " ".join((metric.id, metric.name, metric.description, *metric.aliases)))
                    )

    template = "workspace/catalog_results.html" if fragment else "workspace/catalog.html"
    return render(request, template, context)
