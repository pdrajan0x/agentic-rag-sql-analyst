from django.db import connection, transaction

from apps.accounts.models import Membership, Workspace
from apps.commerce.models import BUSINESS_MODELS, Dataset

from .generator import CommerceGenerator
from .profiles import GENERATOR_VERSION, PROFILES, SNAPSHOT
from .scenarios import create_references, seed_secondary


class SeedError(ValueError):
    pass


def validate_seed(seed):
    if not 0 <= seed <= 2_147_483_647:
        raise SeedError("Seed must be between 0 and 2147483647.")


def workspace_counts(workspace):
    return {
        model._meta.db_table: model.objects.filter(workspace=workspace).count()
        for model in BUSINESS_MODELS
    }


@transaction.atomic
def seed_profile(profile_name, seed, *, admin=None):
    validate_seed(seed)
    profile = PROFILES[profile_name]
    slugs = [profile.workspace_slug(seed, suffix) for suffix in ("a", "b")]

    # Serialize same-seed imports across processes, including the first insert.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [930214, seed])

    workspaces = {
        workspace.slug: workspace
        for workspace in Workspace.objects.select_for_update().filter(slug__in=slugs)
    }
    existing_datasets = {
        dataset.workspace_id: dataset for dataset in Dataset.objects.filter(workspace_id__in=[
            workspace.pk for workspace in workspaces.values()
        ])
    }
    if workspaces:
        if len(workspaces) != len(slugs) or not all(
            workspace.is_synthetic and workspace.pk in existing_datasets for workspace in workspaces.values()
        ):
            raise SeedError("A target slug is already in use. Choose a different seed.")
        datasets = [existing_datasets[workspaces[slug].pk] for slug in slugs]
        if any(
            (dataset.profile, dataset.seed, dataset.generator_version)
            != (profile.name, seed, GENERATOR_VERSION)
            for dataset in datasets
        ):
            raise SeedError("Existing datasets have different provenance. Choose a different seed.")
        created = False
    else:
        primary, secondary = Workspace.objects.bulk_create([
            Workspace(slug=slug, name=f"Synthetic {profile.name} {seed} / {suffix}", is_synthetic=True)
            for slug, suffix in zip(slugs, ("A", "B"), strict=True)
        ])
        CommerceGenerator(primary, profile, seed).generate()
        seed_secondary(secondary, create_references(secondary))
        datasets = [
            Dataset.objects.create(
                workspace=workspace, profile=profile.name, seed=seed, generator_version=GENERATOR_VERSION,
                snapshot=SNAPSHOT, counts=workspace_counts(workspace),
            )
            for workspace in (primary, secondary)
        ]
        created = True

    if admin is not None:
        for dataset in datasets:
            Membership.objects.get_or_create(
                user=admin, workspace=dataset.workspace, defaults={"role": Membership.Role.ADMIN},
            )
    return datasets, created
