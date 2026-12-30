from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.utils.formats import number_format

from apps.analytics.metrics import CityNetSalesComparison, REPORT_TIME_ZONE, month_bounds
from apps.commerce.models import Order, OrderItem


class NetSalesForm(forms.Form):
    prior_month = forms.TypedChoiceField(label="Compare with", coerce=date.fromisoformat)
    current_month = forms.TypedChoiceField(label="Report month", coerce=date.fromisoformat)
    category = forms.ChoiceField(required=False)
    city = forms.ChoiceField(required=False)

    def __init__(self, *, dataset, data=None):
        self.snapshot = dataset.snapshot.astimezone(REPORT_TIME_ZONE)
        scope = {"workspace_id": dataset.workspace_id, "placed_at__lte": dataset.snapshot}
        orders = Order.objects.filter(**scope)
        earliest = orders.order_by("placed_at").values_list("placed_at", flat=True).first()
        snapshot_month = self.snapshot.date().replace(day=1)
        current_month = preceding_month(snapshot_month)
        prior_month = preceding_month(current_month)

        start_month = prior_month
        if earliest:
            dataset_start = earliest.astimezone(REPORT_TIME_ZONE).date().replace(month=1, day=1)
            start_month = min(dataset_start, prior_month)

        if data is None:
            data = {"prior_month": prior_month.isoformat(), "current_month": current_month.isoformat()}
        super().__init__(data=data)
        choices = list(period_options(start_month, snapshot_month))
        self.fields["prior_month"].choices = choices[:-1]
        self.fields["current_month"].choices = choices[1:]

        category_rows = OrderItem.objects.filter(
            workspace_id=dataset.workspace_id, order__placed_at__lte=dataset.snapshot,
        ).order_by("category_slug", "-order__placed_at", "-pk").distinct("category_slug")
        categories = sorted(category_rows.values_list("category_slug", "category_name"), key=lambda row: row[1])
        cities = orders.order_by("shipping_city").values_list("shipping_city", flat=True).distinct()
        self.fields["category"].choices = [("", "All categories"), *categories]
        self.fields["city"].choices = [("", "All cities"), *((city, city) for city in cities)]

    def clean(self):
        fields = super().clean()
        prior, current = fields.get("prior_month"), fields.get("current_month")
        if prior is not None and current is not None and prior >= current:
            self.add_error("prior_month", "Choose a month before the report month.")
        return fields


def preceding_month(month):
    return (month - timedelta(days=1)).replace(day=1)


def period_options(first, last):
    while first <= last:
        yield first.isoformat(), first.strftime("%B %Y")
        first = month_bounds(first)[1].date()


def inr(amount: Decimal, *, signed=False) -> str:
    absolute = abs(amount)
    decimals = 0 if absolute == absolute.to_integral_value() else 2
    prefix = "−" if amount < 0 else ("+" if signed and amount > 0 else "")
    return f"{prefix}₹{number_format(absolute, decimal_pos=decimals, force_grouping=True)}"


def percent(amount: Decimal | None) -> str:
    if amount is None:
        return "N/A"
    prefix = "−" if amount < 0 else ("+" if amount > 0 else "")
    value = abs(amount)
    decimals = 0 if value == value.to_integral_value() else 2
    return f"{prefix}{number_format(value, decimal_pos=decimals)}%"


def result_context(result: CityNetSalesComparison, form: NetSalesForm) -> dict:
    prior_label = result.prior_month.strftime("%b %Y")
    current_label = result.current_month.strftime("%b %Y")
    selected_rows = result.rows if result.city else result.ranked_declines()
    view = {
        "prior_label": prior_label,
        "current_label": current_label,
        "category": dict(form.fields["category"].choices)[result.category_slug or ""],
        "rows": [
            {
                "city": row.city,
                "prior_sales": inr(row.prior_net_sales),
                "current_sales": inr(row.current_net_sales),
                "prior_count": row.prior_line_count,
                "current_count": row.current_line_count,
                "change": inr(row.change, signed=True),
                "change_percent": percent(row.change_percent),
                "declined": row.change < 0,
                "grew": row.change > 0,
            }
            for row in selected_rows
        ],
        "chart": {
            "cities": [row.city for row in selected_rows],
            "prior": {"label": prior_label, "values": [row.prior_net_sales for row in selected_rows]},
            "current": {"label": current_label, "values": [row.current_net_sales for row in selected_rows]},
        },
    }
    if not result.rows:
        return {**view, "finding": "No completed orders match these filters", "detail": "Change the city, category, or month filters."}
    if not selected_rows:
        if all(not row.prior_net_sales and not row.current_net_sales for row in result.rows):
            return {**view, "finding": "Net sales were ₹0 in both months", "detail": "Completed orders matched these filters."}
        return {**view, "finding": "No cities had a net sales decline", "detail": "Choose a city to see its month-by-month comparison."}

    row = selected_rows[0]
    if row.change < 0:
        finding = f"{row.city} net sales fell by {inr(abs(row.change))}"
    elif row.change > 0:
        finding = f"{row.city} net sales rose by {inr(row.change)}"
    else:
        finding = f"{row.city} net sales were unchanged at {inr(row.current_net_sales)}"
    return {**view, "finding": finding}
