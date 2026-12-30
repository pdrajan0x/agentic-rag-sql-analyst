from django.db import models


class Dataset(models.Model):
    workspace = models.OneToOneField("accounts.Workspace", on_delete=models.PROTECT, related_name="dataset")
    profile = models.CharField(max_length=8)
    seed = models.PositiveIntegerField()
    generator_version = models.PositiveSmallIntegerField()
    snapshot = models.DateTimeField()
    counts = models.JSONField()
