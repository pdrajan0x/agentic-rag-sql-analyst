from django.conf import settings
from django.db import models

from .run_models import InvestigationRun, RunPolicySource, RunTrace  # noqa: F401


class AskContext(models.Model):
    session = models.ForeignKey("sessions.Session", on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.CASCADE)
    selection = models.CharField(max_length=32, blank=True)
    revision = models.PositiveIntegerField(default=0)
    state = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("session", "selection", "workspace"), name="ask_context_session_selection",
        )]


class QuotaAccount(models.Model):
    class Provider(models.TextChoices):
        CLOUDFLARE = "cloudflare", "Cloudflare"
        GROQ = "groq", "Groq"

    provider = models.CharField(max_length=16, choices=Provider.choices)
    account_fingerprint = models.CharField(max_length=64)
    limits = models.JSONField(default=dict)
    blocked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("provider", "account_fingerprint"), name="quota_unique_account"),
            models.CheckConstraint(
                condition=models.Q(provider__in=("cloudflare", "groq")), name="quota_known_provider",
            ),
        ]


class QuotaReservation(models.Model):
    account = models.ForeignKey(QuotaAccount, on_delete=models.CASCADE, related_name="reservations")
    model_name = models.CharField(max_length=96)
    placed_at = models.DateTimeField()
    reserved_input_tokens = models.PositiveIntegerField()
    reserved_output_tokens = models.PositiveIntegerField()
    charged_units = models.PositiveBigIntegerField()
    actual_input_tokens = models.PositiveIntegerField(null=True)
    actual_output_tokens = models.PositiveIntegerField(null=True)
    settled_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=("account", "placed_at"), name="quota_account_placed_idx")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(actual_input_tokens__isnull=True, actual_output_tokens__isnull=True, settled_at__isnull=True)
                    | models.Q(actual_input_tokens__isnull=False, actual_output_tokens__isnull=False, settled_at__isnull=False)
                ),
                name="quota_consistent_settlement",
            ),
        ]
