"""Reviewed commerce metadata. Only these descriptions and schema fields enter the catalog."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    description: str
    sensitivity: str = "business"
    report_name: str = ""
    table: str = ""
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableSpec:
    key: str
    table: str
    title: str
    section: str
    description: str
    grain: str
    aliases: tuple[str, ...]
    columns: tuple[ColumnSpec, ...]
    reporting_relation: str = ""


@dataclass(frozen=True)
class JoinSpec:
    source: str
    target: str
    pairs: tuple[tuple[str, str], ...]
    reporting_pairs: tuple[tuple[str, str], ...] = ()


WORKSPACE_KEY = ColumnSpec("workspace_id", "Workspace boundary on business records.", "internal")

TABLES = (
    TableSpec(
        key="order_lines",
        table="order_items",
        title="Order lines",
        section="sales",
        description="Order-time quantities, item prices, discounts, categories and shipping cities for sales analysis.",
        grain="One line per order item. An order can have multiple lines. COUNT(*) counts lines, SUM(quantity) counts units.",
        aliases=("city sales", "sales by city", "sales by category", "checkout lines", "order items", "billed quantity",
                 "line count", "completed lines", "units sold", "unit price", "line discounts", "shipping city"),
        columns=(
            ColumnSpec("id", "Internal line key used to attribute refunds.", "internal", "line_id"),
            ColumnSpec("shipping_city", "Shipping city recorded at checkout.", report_name="city", table="orders"),
            ColumnSpec("placed_at", "Timestamp when the order was placed.", report_name="placed_at", table="orders"),
            ColumnSpec(
                "status", "Completion state of the order.", report_name="order_status", table="orders",
                values=("pending", "completed", "cancelled"),
            ),
            ColumnSpec("category_slug", "Item category recorded at checkout.", report_name="category_slug"),
            ColumnSpec("quantity", "Number of units on the order line.", report_name="quantity"),
            ColumnSpec("unit_price", "Unit price in INR before allocated discounts.", report_name="unit_price"),
            ColumnSpec("line_discount", "Allocated discount in INR for the line.", report_name="line_discount"),
        ),
        reporting_relation="reporting.order_lines",
    ),
    TableSpec(
        key="refund_allocations",
        table="refunds",
        title="Successful refund allocations",
        section="sales",
        description="Refunds applied to individual order lines. The reporting view exposes successful allocations.",
        grain="One successful refund allocation. A line can have several allocations. Add refunds per line before joining to line totals.",
        aliases=("successful refunds", "refund amounts", "refund adjustment", "sales after refunds",
                 "refunded lines", "refund count", "refund value", "refund date"),
        columns=(
            ColumnSpec("order_item_id", "Internal key for the original order line.", "internal", "line_id"),
            ColumnSpec("amount", "Refund amount allocated to the line in INR.", report_name="amount"),
            ColumnSpec("recorded_at", "Timestamp used to apply the snapshot cutoff.", report_name="recorded_at"),
        ),
        reporting_relation="reporting.refund_allocations",
    ),
    TableSpec(
        key="suppliers",
        table="suppliers",
        title="Suppliers",
        section="supplier_purchasing",
        description="Businesses supplying goods recorded on purchase orders.",
        grain="One supplier in a workspace.",
        aliases=("supplier purchasing", "vendors", "procurement vendors", "suppliers by purchase volume"),
        columns=(
            WORKSPACE_KEY,
            ColumnSpec("id", "Internal supplier key.", "internal"),
            ColumnSpec("code", "Workspace-specific supplier code."),
            ColumnSpec("name", "Supplier business name."),
        ),
    ),
    TableSpec(
        key="purchase_orders",
        table="purchase_orders",
        title="Purchase orders",
        section="supplier_purchasing",
        description="Supplier orders with their placement times and receiving status, including cancellations.",
        grain="One purchase order for one supplier.",
        aliases=("supplier purchasing", "procurement orders", "vendor orders", "supplier deliveries"),
        columns=(
            WORKSPACE_KEY,
            ColumnSpec("id", "Internal purchase order key.", "internal"),
            ColumnSpec("supplier_id", "Internal key of the supplier on the purchase order.", "internal"),
            ColumnSpec("ordered_at", "Timestamp when the purchase order was placed."),
            ColumnSpec("status", "Placement and receiving state.", values=("ordered", "received", "cancelled")),
        ),
    ),
    TableSpec(
        key="purchase_order_items",
        table="purchase_order_items",
        title="Purchase order lines",
        section="supplier_purchasing",
        description="Product variant, ordered unit count and unit cost on a supplier purchase order.",
        grain="One product variant line on a purchase order.",
        aliases=("supplier purchasing", "purchase order items", "procurement lines", "ordered units", "procurement cost"),
        columns=(
            WORKSPACE_KEY,
            ColumnSpec("id", "Internal purchase order line key.", "internal"),
            ColumnSpec("purchase_order_id", "Internal purchase order key.", "internal"),
            ColumnSpec("variant_id", "Internal key of the ordered product variant.", "internal"),
            ColumnSpec("quantity", "Number of units ordered on the line."),
            ColumnSpec("unit_cost", "Purchase cost in INR per ordered unit."),
        ),
    ),
    TableSpec(
        key="product_variants",
        table="product_variants",
        title="Product variants",
        section="supplier_purchasing",
        description="Variant labels and SKU codes identify the items purchased on supplier orders.",
        grain="One sellable variant in a workspace.",
        aliases=("supplier purchasing", "purchased variants", "SKUs", "product options"),
        columns=(
            WORKSPACE_KEY,
            ColumnSpec("id", "Internal product variant key.", "internal"),
            ColumnSpec("sku", "Workspace-specific stock keeping unit code."),
            ColumnSpec("label", "Variant display label."),
        ),
    ),
)

JOINS = (
    JoinSpec(
        "refund_allocations", "order_lines", (("workspace_id", "workspace_id"), ("order_id", "order_id"), ("order_item_id", "id")),
        reporting_pairs=(("line_id", "line_id"),),
    ),
    JoinSpec("purchase_orders", "suppliers", (("workspace_id", "workspace_id"), ("supplier_id", "id"))),
    JoinSpec("purchase_order_items", "purchase_orders", (("workspace_id", "workspace_id"), ("purchase_order_id", "id"))),
    JoinSpec("purchase_order_items", "product_variants", (("workspace_id", "workspace_id"), ("variant_id", "id"))),
)
