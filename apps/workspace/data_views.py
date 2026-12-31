from django.contrib.auth.decorators import login_required
from django.db import connection
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.accounts.permissions import Capability, require_capability
from apps.analytics.metrics import REPORT_TIME_ZONE
from apps.analytics.relations import REPORTING_COLUMNS
from apps.commerce.models import BUSINESS_MODELS, Dataset, Order

from .views import workspace_context


TABLES = {
    "addresses": "Delivery locations saved by customers.",
    "brands": "Brands associated with products.",
    "carts": "Shopping sessions and checkout timestamps.",
    "cart_items": "Product variants and quantities selected in each cart.",
    "categories": "Product classifications used in the storefront.",
    "coupons": "Redemption codes linked to discounts.",
    "customers": "Customer profiles and segment membership.",
    "customer_segments": "Groups used to classify customers.",
    "delivery_partners": "Carriers responsible for fulfillment.",
    "delivery_zones": "Regions served by delivery partners.",
    "discounts": "Percentage offers and their validity periods.",
    "inventory": "Stock balances by warehouse and variant.",
    "invoices": "Order billing totals before and after charges.",
    "orders": "Customer purchases with status and delivery destination.",
    "order_items": "Purchased variants, quantities and checkout prices.",
    "payments": "Payment attempts against orders.",
    "products": "Product listings by brand and category.",
    "product_variants": "Sellable options with individual stock codes and prices.",
    "purchase_orders": "Replenishment orders placed with suppliers.",
    "purchase_order_items": "Quantities and costs for each replenishment line.",
    "refunds": "Payment reversals allocated to individual order lines.",
    "return_reasons": "Reasons customers can select when requesting a return.",
    "return_requests": "Return decisions and submission dates by order line.",
    "reviews": "Customer ratings and comments on products.",
    "shipments": "Carrier assignments, delivery commitments and outcomes.",
    "shipment_tracking": "Status events during delivery.",
    "stock_alerts": "Periods when a stock balance required attention.",
    "stock_movements": "Signed changes in available inventory.",
    "suppliers": "Vendors supplying products.",
    "supplier_contracts": "Supplier agreements and their effective periods.",
    "tickets": "Support cases associated with orders and returns.",
    "ticket_messages": "Individual messages within support cases.",
    "transactions": "Financial events recorded against payments.",
    "warehouses": "Facilities holding inventory.",
    "wishlists": "Product variants saved by customers.",
    "order_lines": "Order lines with shipping city, status and order timestamp.",
    "refund_allocations": "Successful refunds by order line. Sum by line before joining.",
}

FIELDS = {
    "workspace_id": "Workspace that owns this record.",
    "id": "Unique row identifier.",
    "line_id": "Order line identifier shared by both reporting views.",
    "city": "City name.", "shipping_city": "Destination recorded at checkout.",
    "region": "State or delivery region.", "postal_code": "Postal routing code.",
    "reference": "Business reference used to track this record.",
    "quantity": "Number of units on the line.", "unit_price": "Checkout price per unit in INR.",
    "price": "Listed price per unit in INR.", "unit_cost": "Supplier cost per unit in INR.",
    "amount": "Recorded monetary value in INR.", "line_discount": "Total discount on the line in INR.",
    "subtotal": "Invoice amount before tax and shipping in INR.",
    "tax": "Invoice tax in INR.", "shipping": "Delivery charge in INR.",
    "category_slug": "Category code at checkout.", "category_name": "Category label at checkout.",
    "slug": "URL-safe identifier.", "sku": "Stock keeping unit for this variant.",
    "on_hand": "Units available at the last count.", "reorder_point": "Stock threshold for replenishment.",
    "quantity_delta": "Units added or removed.", "percentage": "Percent deducted from the price.",
    "usage_limit": "Maximum number of redemptions.", "rating": "Customer rating on a five-point scale.",
    "terms": "Agreed supplier conditions.", "subject": "Summary of the support case.",
    "order_status": "Order state at the data snapshot.", "placed_at": "Time the order was placed.",
    "recorded_at": "Time the financial event was recorded.", "promised_at": "Expected delivery time.",
    "effective_from": "First date of the agreement.", "effective_to": "End date of the agreement.",
    "description": "Criteria defining the segment.", "body": "Full text of this entry.",
}


def describe(field):
    if field.column in FIELDS:
        return FIELDS[field.column]
    if field.is_relation:
        return f"References {field.related_model._meta.db_table}.id."
    if field.choices:
        return "Allowed values include " + ", ".join(key for key, _ in field.choices) + "."
    entity = field.model._meta.verbose_name.capitalize()
    if field.name.endswith("_at"):
        return f"Time the {entity.lower()} was {field.name[:-3].replace('_', ' ')}."
    return f"{entity} {field.verbose_name}."


@never_cache
@login_required
@require_safe
def schema(request):
    context = workspace_context(request)
    require_capability(context["membership"], Capability.INSPECT_SQL)
    tables = []
    for name, fields in REPORTING_COLUMNS.items():
        columns = [(key, kind, FIELDS[key]) for key, kind in fields.items()]
        tables.append((f"reporting.{name}", TABLES[name], columns, True))
    for model in sorted(BUSINESS_MODELS, key=lambda model: model._meta.db_table):
        name = model._meta.db_table
        columns = [(field.column, field.db_type(connection), describe(field)) for field in model._meta.fields]
        tables.append((name, TABLES[name], columns, False))
    context.update(tables=tables, table_count=len(BUSINESS_MODELS), view_count=len(REPORTING_COLUMNS))
    return render(request, "workspace/schema.html", context)


@never_cache
@login_required
@require_safe
def overview(request):
    context = workspace_context(request)
    membership = context["membership"]
    require_capability(membership, Capability.READ_REPORTS)
    dataset = Dataset.objects.filter(workspace_id=membership.workspace_id).first()
    if dataset:
        orders = Order.objects.filter(workspace_id=membership.workspace_id, placed_at__lte=dataset.snapshot)
        counts = {
            "orders": Count("pk"), "completed": Count("pk", filter=Q(status=Order.Status.COMPLETED)),
            "customers": Count("customer_id", distinct=True),
        }
        months = list(orders.annotate(month=TruncMonth("placed_at", tzinfo=REPORT_TIME_ZONE))
                      .values("month").annotate(**counts).order_by("month"))
        totals = orders.aggregate(**counts)
        context.update(
            dataset=dataset,
            cards=[(label, totals[key], key) for label, key in (
                ("Total orders", "orders"), ("Completed orders", "completed"), ("Customers with orders", "customers"),
            )],
            chart={"labels": [m["month"].strftime("%b %y") for m in months],
                   **{key: [m[key] for m in months] for key in counts}},
            cities=orders.values("shipping_city").annotate(**counts).order_by("-orders", "shipping_city"),
        )
    return render(request, "workspace/overview.html", context)
