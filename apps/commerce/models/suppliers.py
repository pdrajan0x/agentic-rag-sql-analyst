from django.db import models

from .base import WorkspaceRecord, money, scoped_unique, valid_choice


class Supplier(WorkspaceRecord):
    code = models.CharField(max_length=24)
    name = models.CharField(max_length=120)

    class Meta(WorkspaceRecord.Meta):
        db_table = "suppliers"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("code")]


class PurchaseStatus(models.TextChoices):
    ORDERED = "ordered", "Ordered"
    RECEIVED = "received", "Received"
    CANCELLED = "cancelled", "Cancelled"


class PurchaseOrder(WorkspaceRecord):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    reference = models.CharField(max_length=24)
    status = models.CharField(max_length=12, choices=PurchaseStatus.choices)
    ordered_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "purchase_orders"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"), valid_choice("status", PurchaseStatus),
        ]


class PurchaseOrderItem(WorkspaceRecord):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT)
    variant = models.ForeignKey("commerce.ProductVariant", on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_cost = money()

    class Meta(WorkspaceRecord.Meta):
        db_table = "purchase_order_items"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("purchase_order", "variant"),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0, unit_cost__gte=0), name="purchaseorderitem_valid_values",
            ),
        ]


class SupplierContract(WorkspaceRecord):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT)
    reference = models.CharField(max_length=24)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    terms = models.TextField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "supplier_contracts"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"),
            models.CheckConstraint(
                condition=models.Q(effective_to__isnull=True) | models.Q(effective_to__gt=models.F("effective_from")),
                name="suppliercontract_valid_effective_period",
            ),
        ]
