from django.db import models

from .base import WorkspaceRecord, scoped_unique, valid_choice


class ShipmentStatus(models.TextChoices):
    SHIPPED = "shipped", "Shipped"
    DELAYED = "delayed", "Delayed"
    DELIVERED = "delivered", "Delivered"


class DeliveryZone(WorkspaceRecord):
    name = models.CharField(max_length=100)
    region = models.CharField(max_length=100)

    class Meta(WorkspaceRecord.Meta):
        db_table = "delivery_zones"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("name")]


class DeliveryPartner(WorkspaceRecord):
    name = models.CharField(max_length=120)

    class Meta(WorkspaceRecord.Meta):
        db_table = "delivery_partners"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("name")]


class Shipment(WorkspaceRecord):
    order = models.OneToOneField("commerce.Order", on_delete=models.PROTECT, related_name="shipment")
    partner = models.ForeignKey(DeliveryPartner, on_delete=models.PROTECT)
    zone = models.ForeignKey(DeliveryZone, on_delete=models.PROTECT)
    status = models.CharField(max_length=12, choices=ShipmentStatus.choices)
    shipped_at = models.DateTimeField()
    promised_at = models.DateTimeField()
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta(WorkspaceRecord.Meta):
        db_table = "shipments"
        constraints = [
            *WorkspaceRecord.Meta.constraints, valid_choice("status", ShipmentStatus),
            models.CheckConstraint(
                condition=models.Q(promised_at__gte=models.F("shipped_at"))
                & (
                    models.Q(status=ShipmentStatus.DELIVERED, delivered_at__gte=models.F("shipped_at"),
                             delivered_at__isnull=False)
                    | (~models.Q(status=ShipmentStatus.DELIVERED) & models.Q(delivered_at__isnull=True))
                ),
                name="shipment_valid_timeline",
            ),
        ]


class ShipmentTracking(WorkspaceRecord):
    shipment = models.ForeignKey(Shipment, on_delete=models.PROTECT)
    status = models.CharField(max_length=12, choices=ShipmentStatus.choices)
    occurred_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "shipment_tracking"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("shipment", "occurred_at"),
            valid_choice("status", ShipmentStatus),
        ]
