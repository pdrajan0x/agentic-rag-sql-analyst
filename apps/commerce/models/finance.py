from django.db import models

from .base import WorkspaceRecord, money, scoped_unique, valid_choice


class FinanceStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"


class Payment(WorkspaceRecord):
    order = models.ForeignKey("commerce.Order", on_delete=models.PROTECT)
    reference = models.CharField(max_length=32)
    amount = money()
    recorded_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=FinanceStatus.choices)

    class Meta(WorkspaceRecord.Meta):
        db_table = "payments"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"), valid_choice("status", FinanceStatus),
            models.UniqueConstraint(fields=("workspace", "order", "id"), name="payment_workspace_order_pk"),
            models.CheckConstraint(condition=models.Q(amount__gte=0), name="payment_nonnegative_amount"),
        ]


class Refund(WorkspaceRecord):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT)
    order = models.ForeignKey("commerce.Order", on_delete=models.PROTECT)
    order_item = models.ForeignKey("commerce.OrderItem", on_delete=models.PROTECT, related_name="refunds")
    reference = models.CharField(max_length=32)
    amount = money()
    recorded_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=FinanceStatus.choices)

    class Meta(WorkspaceRecord.Meta):
        db_table = "refunds"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"), valid_choice("status", FinanceStatus),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="refund_positive_amount"),
        ]
        indexes = [models.Index(fields=("workspace", "recorded_at"), name="refund_workspace_date_idx")]


class Invoice(WorkspaceRecord):
    order = models.OneToOneField("commerce.Order", on_delete=models.PROTECT)
    reference = models.CharField(max_length=32)
    subtotal = money()
    tax = money()
    shipping = money()
    issued_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "invoices"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"),
            models.CheckConstraint(
                condition=models.Q(subtotal__gte=0, tax__gte=0, shipping__gte=0), name="invoice_nonnegative_amounts",
            ),
        ]


class Transaction(WorkspaceRecord):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT)
    reference = models.CharField(max_length=32)
    amount = money()
    status = models.CharField(max_length=12, choices=FinanceStatus.choices)
    recorded_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "transactions"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"), valid_choice("status", FinanceStatus),
            models.CheckConstraint(condition=models.Q(amount__gte=0), name="txn_nonnegative_amount"),
        ]
