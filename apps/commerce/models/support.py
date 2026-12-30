from django.db import models

from .base import WorkspaceRecord, scoped_unique, valid_choice


class ReturnStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class ReturnReason(WorkspaceRecord):
    code = models.SlugField(max_length=40)
    label = models.CharField(max_length=120)

    class Meta(WorkspaceRecord.Meta):
        db_table = "return_reasons"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("code")]


class ReturnRequest(WorkspaceRecord):
    order_item = models.ForeignKey("commerce.OrderItem", on_delete=models.PROTECT)
    reason = models.ForeignKey(ReturnReason, on_delete=models.PROTECT)
    reference = models.CharField(max_length=24)
    status = models.CharField(max_length=12, choices=ReturnStatus.choices)
    submitted_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta(WorkspaceRecord.Meta):
        db_table = "return_requests"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"), valid_choice("status", ReturnStatus),
            models.CheckConstraint(
                condition=models.Q(status=ReturnStatus.PENDING, decided_at__isnull=True)
                | (~models.Q(status=ReturnStatus.PENDING) & models.Q(
                    decided_at__isnull=False, decided_at__gte=models.F("submitted_at"),
                )),
                name="returnrequest_valid_decision",
            ),
        ]


class TicketStatus(models.TextChoices):
    OPEN = "open", "Open"
    RESOLVED = "resolved", "Resolved"


class Ticket(WorkspaceRecord):
    order = models.ForeignKey("commerce.Order", on_delete=models.PROTECT, null=True, blank=True)
    return_request = models.ForeignKey(ReturnRequest, on_delete=models.PROTECT, null=True, blank=True)
    reference = models.CharField(max_length=24)
    status = models.CharField(max_length=12, choices=TicketStatus.choices)
    subject = models.CharField(max_length=160)
    opened_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "tickets"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("reference"), valid_choice("status", TicketStatus),
            models.CheckConstraint(
                condition=(models.Q(order__isnull=False, return_request__isnull=True)
                           | models.Q(order__isnull=True, return_request__isnull=False)),
                name="ticket_single_source",
            ),
        ]


class TicketMessage(WorkspaceRecord):
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT)
    body = models.TextField()
    sent_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "ticket_messages"
