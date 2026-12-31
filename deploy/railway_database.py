"""Prepare the Railway database through its local PostgreSQL socket."""

import os
import secrets
import subprocess
import sys
from urllib.parse import quote

import django
import psycopg
from django.db import transaction

from deploy.database import Login, provision_reporting, provision_roles


def socket_url(login, database):
    name, password, db = (quote(value, safe="") for value in (login.name, login.password, database))
    return f"postgresql://{name}:{password}@/{db}"


def prepare_demo(password):
    from apps.accounts.models import Membership, User
    from apps.commerce.demo.service import seed_profile
    from apps.knowledge.ingestion import ingest_demo_policies
    from apps.knowledge.models import PolicyChunk
    from apps.knowledge.rules import approve_policy_rule

    with transaction.atomic():
        datasets, created = seed_profile("demo", 42)
        if created:
            admin = User.objects.create_user(username="railway-demo-admin", password=password)
            Membership.objects.bulk_create([
                Membership(user=admin, workspace_id=dataset.workspace_id, role=Membership.Role.ADMIN)
                for dataset in datasets
            ])
            workspace_id = datasets[0].workspace_id
            ingest_demo_policies(workspace_id=workspace_id)
            passage = PolicyChunk.objects.get(
                document__workspace_id=workspace_id, document__document_id="RET-ELEC", document__version=2,
            )
            approve_policy_rule(
                user_id=admin.pk, workspace_id=workspace_id, chunk_id=passage.pk,
                category_slug="electronics", max_days=7,
                expected_hash=passage.content_hash, expected_revision=passage.revision,
            )
    return datasets, created


def main():
    database = os.environ["POSTGRES_DB"]
    bootstrap = Login(os.environ["POSTGRES_USER"], os.environ["POSTGRES_PASSWORD"])
    migration = Login("analyst_migration", os.environ["ANALYST_MIGRATION_PASSWORD"])
    web = Login("analyst_web", os.environ["ANALYST_WEB_PASSWORD"])
    readers = (
        Login("analyst_reader_a", os.environ["ANALYST_READER_A_PASSWORD"]),
        Login("analyst_reader_b", os.environ["ANALYST_READER_B_PASSWORD"]),
    )
    for login in (bootstrap, migration, web, *readers):
        if not login.password:
            raise ValueError("The database service requires its generated credentials.")

    os.environ.update(
        DJANGO_SETTINGS_MODULE="config.settings.local",
        SECRET_KEY=secrets.token_urlsafe(48),
        DATABASE_URL=socket_url(web, database),
        MIGRATION_DATABASE_URL=socket_url(migration, database),
        AI_ENABLED="false",
        AI_FAKE_ENABLED="false",
    )
    with psycopg.connect(socket_url(bootstrap, database), autocommit=True) as connection:
        provision_roles(connection, migration, web)
        subprocess.run([
            sys.executable, "manage.py", "migrate", "--settings=config.settings.migration", "--noinput",
        ], check=True)
        django.setup()
        from apps.catalog.sync import sync_catalog

        datasets, created = prepare_demo(os.environ["ANALYST_DEMO_PASSWORD"])
        provision_reporting(
            connection, {dataset.workspace_id: reader for dataset, reader in zip(datasets, readers, strict=True)},
            migration_name=migration.name, web_name=web.name,
        )
        sync_catalog()
        if created:
            connection.execute("ANALYZE")
        size_bytes, = connection.execute("SELECT pg_database_size(current_database())").fetchone()
    print(f"Database release complete. database_bytes={size_bytes} demo_created={created}")


if __name__ == "__main__":
    main()
