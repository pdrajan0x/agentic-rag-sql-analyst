from django.db import models

from .base import WorkspaceRecord, money, scoped_unique


class Order(WorkspaceRecord):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    reference = models.CharField(max_length=24)
    customer = models.ForeignKey("commerce.Customer", on_delete=models.PROTECT)
    shipping_address = models.ForeignKey("commerce.Address", on_delete=models.PROTECT)
    shipping_city = models.CharField(max_length=100)
    placed_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=Status.choices)

    class Meta(WorkspaceRecord.Meta):
        db_table = "orders"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"),
            models.CheckConstraint(
                condition=models.Q(status__in=("pending", "completed", "cancelled")),
                name="order_status_valid",
            ),
        ]
        indexes = [models.Index(fields=("workspace", "placed_at"), name="order_workspace_date_idx")]


class OrderItem(WorkspaceRecord):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="items")
    variant = models.ForeignKey("commerce.ProductVariant", on_delete=models.PROTECT)
    category_slug = models.SlugField(max_length=80)
    category_name = models.CharField(max_length=100)
    quantity = models.PositiveIntegerField()
    unit_price = money()
    line_discount = money(default=0)

    class Meta(WorkspaceRecord.Meta):
        db_table = "order_items"
        constraints = [
            *WorkspaceRecord.Meta.constraints,
            models.UniqueConstraint(
                fields=("workspace", "order", "id"), name="orderitem_workspace_order_pk",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0, unit_price__gte=0, line_discount__gte=0)
                & models.Q(line_discount__lte=models.F("quantity") * models.F("unit_price")),
                name="orderitem_financial_values",
            ),
        ]
        indexes = [
            models.Index(fields=("workspace", "category_slug"), name="orderitem_workspace_category"),
        ]


class Cart(WorkspaceRecord):
    customer = models.ForeignKey("commerce.Customer", on_delete=models.PROTECT)
    reference = models.CharField(max_length=24)
    created_at = models.DateTimeField()
    checked_out_at = models.DateTimeField(null=True, blank=True)

    class Meta(WorkspaceRecord.Meta):
        db_table = "carts"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"),
            models.CheckConstraint(
                condition=models.Q(checked_out_at__isnull=True) | models.Q(checked_out_at__gte=models.F("created_at")),
                name="cart_checkout_after_creation",
            ),
        ]


class CartItem(WorkspaceRecord):
    cart = models.ForeignKey(Cart, on_delete=models.PROTECT)
    variant = models.ForeignKey("commerce.ProductVariant", on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "cart_items"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("cart", "variant"),
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="cartitem_positive_quantity"),
        ]


class Discount(WorkspaceRecord):
    name = models.CharField(max_length=120)
    percentage = models.DecimalField(max_digits=5, decimal_places=2)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "discounts"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("name"),
            models.CheckConstraint(
                condition=models.Q(percentage__gt=0, percentage__lte=100, ends_at__gt=models.F("starts_at")),
                name="discount_valid_terms",
            ),
        ]


class Coupon(WorkspaceRecord):
    code = models.CharField(max_length=32)
    discount = models.ForeignKey(Discount, on_delete=models.PROTECT)
    usage_limit = models.PositiveIntegerField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "coupons"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("code"),
            models.CheckConstraint(condition=models.Q(usage_limit__gt=0), name="coupon_positive_limit"),
        ]
