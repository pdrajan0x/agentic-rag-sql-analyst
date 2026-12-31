from django.conf import settings
from django.db import models


class ReturnPolicyRule(models.Model):
    class State(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        APPROVED = "approved", "Approved"
        WITHDRAWN = "withdrawn", "Withdrawn"

    document = models.ForeignKey("knowledge.PolicyDocument", on_delete=models.RESTRICT, related_name="return_rules")
    chunk = models.ForeignKey("knowledge.PolicyChunk", null=True, on_delete=models.SET_NULL)
    category_slug = models.SlugField(max_length=80)
    max_days = models.PositiveSmallIntegerField()
    source_hash = models.CharField(max_length=64)
    source_revision = models.PositiveIntegerField()
    source_section = models.CharField(max_length=200)
    source_position = models.PositiveIntegerField()
    revision = models.PositiveIntegerField()
    state = models.CharField(max_length=9, choices=State.choices)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("document", "category_slug", "revision"), name="return_rule_unique_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gt=0, source_revision__gt=0), name="return_rule_positive_revisions",
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=("proposed", "approved", "withdrawn")), name="return_rule_valid_state",
            ),
        ]
