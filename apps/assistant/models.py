from django.db import models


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
