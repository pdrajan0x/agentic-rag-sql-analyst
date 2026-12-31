from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import models
from pgvector.django import VectorField


class CatalogState(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="catalog_single_state")]


class CatalogEntry(models.Model):
    key = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=120)
    section = models.CharField(max_length=80)
    description = models.TextField()
    grain = models.CharField(max_length=200)
    aliases = models.JSONField(default=list)
    columns = models.JSONField(default=list)
    reporting_name = models.CharField(max_length=120, blank=True)
    fingerprint = models.CharField(max_length=64)
    search_text = models.TextField()

    class Meta:
        indexes = [GinIndex(SearchVector("search_text", config="english"), name="catalog_entry_search_gin")]


class CatalogJoin(models.Model):
    source = models.ForeignKey(CatalogEntry, on_delete=models.CASCADE, related_name="outgoing_joins")
    target = models.ForeignKey(CatalogEntry, on_delete=models.CASCADE, related_name="incoming_joins")
    pairs = models.JSONField(default=list)
    reporting_pairs = models.JSONField(default=list)
    cardinality = models.CharField(max_length=32, default="many_to_one")
    executable = models.BooleanField(default=False)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("source", "target"), name="catalog_unique_join"),
        ]


class CatalogEmbedding(models.Model):
    entry = models.ForeignKey(CatalogEntry, on_delete=models.CASCADE, related_name="embeddings")
    namespace = models.CharField(max_length=128)
    fingerprint = models.CharField(max_length=64)
    vector = VectorField(dimensions=768)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("entry", "namespace"), name="catalog_unique_embedding"),
        ]
