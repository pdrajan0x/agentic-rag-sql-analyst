from django.db import models

from .base import WorkspaceRecord, scoped_unique


class Warehouse(WorkspaceRecord):
    code = models.CharField(max_length=24)
    name = models.CharField(max_length=120)
    city = models.CharField(max_length=100)

    class Meta(WorkspaceRecord.Meta):
        db_table = "warehouses"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("code")]


class Inventory(WorkspaceRecord):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    variant = models.ForeignKey("commerce.ProductVariant", on_delete=models.PROTECT)
    on_hand = models.PositiveIntegerField()
    reorder_point = models.PositiveIntegerField()
    counted_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "inventory"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("warehouse", "variant")]


class StockMovement(WorkspaceRecord):
    inventory = models.ForeignKey(Inventory, on_delete=models.PROTECT)
    reference = models.CharField(max_length=24)
    quantity_delta = models.IntegerField()
    occurred_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "stock_movements"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"),
            models.CheckConstraint(condition=~models.Q(quantity_delta=0), name="stockmovement_nonzero_quantity"),
        ]


class StockAlert(WorkspaceRecord):
    inventory = models.ForeignKey(Inventory, on_delete=models.PROTECT)
    opened_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta(WorkspaceRecord.Meta):
        db_table = "stock_alerts"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("inventory", "opened_at"),
            models.CheckConstraint(
                condition=models.Q(resolved_at__isnull=True) | models.Q(resolved_at__gte=models.F("opened_at")),
                name="stockalert_valid_timeline",
            ),
        ]
