from uuid import uuid4

from django.conf import settings
from django.db import models


class InvestigationRun(models.Model):
    class Status(models.TextChoices):
        ANSWERED = "answered", "Answered"
        CLARIFICATION = "clarification", "Clarification needed"
        UNAVAILABLE = "unavailable", "Unavailable"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.CASCADE)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    question = models.CharField(max_length=500)
    status = models.CharField(max_length=14, choices=Status.choices)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    snapshot_at = models.DateTimeField(null=True, blank=True)
    saved_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict)
    admin_only = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=("workspace", "owner", "-created_at"), name="run_workspace_owner_time_idx"),
            models.Index(fields=("workspace", "-saved_at"), name="run_workspace_saved_idx", condition=models.Q(saved_at__isnull=False)),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=("answered", "clarification", "unavailable", "rejected")),
                name="investigation_run_valid_status",
            ),
            models.CheckConstraint(
                condition=models.Q(saved_at__isnull=True) | models.Q(status="answered"),
                name="investigation_save_answer_only",
            ),
        ]


class RunPolicySource(models.Model):
    run = models.ForeignKey(InvestigationRun, on_delete=models.CASCADE, related_name="policy_sources")
    chunk = models.ForeignKey("knowledge.PolicyChunk", on_delete=models.SET_NULL, null=True, blank=True)
    source_id = models.PositiveBigIntegerField()
    source_revision = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=64)
    event_on = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("run", "source_id"), name="investigation_policy_source_once")]


class RunTrace(models.Model):
    run = models.OneToOneField(InvestigationRun, on_delete=models.CASCADE, primary_key=True, related_name="technical_trace")
    details = models.JSONField(default=dict)
