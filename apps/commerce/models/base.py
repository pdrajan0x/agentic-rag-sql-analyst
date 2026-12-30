from django.db import models


class WorkspaceRecord(models.Model):
    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.PROTECT)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(fields=("workspace", "id"), name="%(class)s_workspace_pk"),
        ]


def scoped_unique(*fields):
    return models.UniqueConstraint(
        fields=("workspace", *fields), name="%(class)s_workspace_" + "_".join(fields),
    )


def money(**kwargs):
    return models.DecimalField(max_digits=12, decimal_places=2, **kwargs)


def valid_choice(field, choices):
    return models.CheckConstraint(
        condition=models.Q(**{f"{field}__in": choices.values}),
        name=f"%(class)s_{field}_valid",
    )
