from django.db import models

from .base import WorkspaceRecord, scoped_unique


class CustomerSegment(WorkspaceRecord):
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=240, blank=True)

    class Meta(WorkspaceRecord.Meta):
        db_table = "customer_segments"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("name")]


class Customer(WorkspaceRecord):
    code = models.CharField(max_length=24)
    name = models.CharField(max_length=150)
    segment = models.ForeignKey(CustomerSegment, on_delete=models.PROTECT)
    joined_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "customers"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("code")]


class Address(WorkspaceRecord):
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT)
    label = models.CharField(max_length=40)
    city = models.CharField(max_length=100)
    region = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=12)

    class Meta(WorkspaceRecord.Meta):
        db_table = "addresses"
        constraints = [
            *WorkspaceRecord.Meta.constraints,
            scoped_unique("customer", "label"),
            models.UniqueConstraint(
                fields=("workspace", "customer", "id"), name="address_workspace_customer_pk",
            ),
        ]


class Wishlist(WorkspaceRecord):
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT)
    variant = models.ForeignKey("commerce.ProductVariant", on_delete=models.PROTECT)
    added_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "wishlists"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("customer", "variant")]
