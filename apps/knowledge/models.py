from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import models
from pgvector.django import VectorField

from .rule_models import ReturnPolicyRule  # noqa: F401


class PolicyDocument(models.Model):
    class Visibility(models.TextChoices):
        WORKSPACE = "workspace", "Workspace members"
        ADMIN = "admin", "Workspace admins"

    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.CASCADE, related_name="policy_documents")
    document_id = models.CharField(max_length=80)
    version = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200)
    area = models.CharField(max_length=80)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    visibility = models.CharField(max_length=9, choices=Visibility.choices, default=Visibility.WORKSPACE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("workspace", "document_id", "version"), name="policy_document_version"),
            models.CheckConstraint(condition=models.Q(version__gt=0), name="policy_document_positive_version"),
            models.CheckConstraint(
                condition=models.Q(effective_to__isnull=True) | models.Q(effective_to__gt=models.F("effective_from")),
                name="policy_document_valid_period",
            ),
            models.CheckConstraint(
                condition=models.Q(visibility__in=("workspace", "admin")), name="policy_document_valid_visibility",
            ),
        ]


class PolicyChunk(models.Model):
    document = models.ForeignKey(PolicyDocument, on_delete=models.CASCADE, related_name="chunks")
    section = models.CharField(max_length=200)
    position = models.PositiveIntegerField()
    revision = models.PositiveIntegerField(default=1)
    text = models.TextField()
    content_hash = models.CharField(max_length=64)
    search_text = models.TextField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("document", "position"), name="policy_chunk_position")]
        indexes = [GinIndex(SearchVector("search_text", config="english"), name="policy_chunk_search_gin")]


class PolicyEmbedding(models.Model):
    chunk = models.ForeignKey(PolicyChunk, on_delete=models.CASCADE, related_name="embeddings")
    namespace = models.CharField(max_length=128)
    content_hash = models.CharField(max_length=64)
    vector = VectorField(dimensions=768)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("chunk", "namespace"), name="policy_chunk_embedding")]
