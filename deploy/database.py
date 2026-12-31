"""Provision a dedicated application database from an operator-only connection."""

import argparse
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from apps.analytics.relations import REPORTING_COLUMNS

VIEW_OWNER = "analyst_reporting_owner"
ROLE_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}\Z")

VIEW_SQL = """
CREATE OR REPLACE VIEW reporting.workspace_scope WITH (security_barrier = true) AS
SELECT active_workspace_id AS workspace_id
FROM reporting_private.reader_scope
WHERE role_oid = pg_catalog.to_regrole(session_user)::oid AND active_workspace_id IS NOT NULL;

CREATE OR REPLACE VIEW reporting.order_lines WITH (security_barrier = true) AS
SELECT item.id AS line_id, sale.shipping_city AS city, sale.placed_at,
       sale.status AS order_status, item.category_slug, item.quantity,
       item.unit_price, item.line_discount
FROM public.order_items AS item
JOIN public.orders AS sale ON sale.id = item.order_id AND sale.workspace_id = item.workspace_id
JOIN reporting.workspace_scope AS scope ON scope.workspace_id = item.workspace_id;

CREATE OR REPLACE VIEW reporting.refund_allocations WITH (security_barrier = true) AS
SELECT refund.order_item_id AS line_id, refund.amount, refund.recorded_at
FROM public.refunds AS refund
JOIN reporting.workspace_scope AS scope ON scope.workspace_id = refund.workspace_id
WHERE refund.status = 'succeeded';
"""


@dataclass(frozen=True, repr=False)
class Login:
    name: str
    password: str


def login_for_url(url, admin_url):
    target = conninfo_to_dict(url)
    admin = conninfo_to_dict(admin_url)
    if any(target.get(key) != admin.get(key) for key in ("host", "port", "dbname")):
        raise ValueError("All database URLs must target the same host, port and database.")
    name, password = target.get("user", ""), target.get("password", "")
    if not ROLE_NAME.fullmatch(name) or name.startswith("pg_") or not password:
        raise ValueError("Use dedicated lowercase PostgreSQL login names and explicit passwords.")
    return Login(name, password)


def ensure_role(cursor, name, password=None):
    role = sql.Identifier(name)
    cursor.execute("""
        SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
            OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = pg_roles.oid OR roleid = pg_roles.oid)
            OR rolcanlogin <> %s
        FROM pg_roles WHERE rolname = %s
    """, (password is not None, name))
    exists = cursor.fetchone()
    if exists and exists[0]:
        raise ValueError(f"Role {name} already exists with incompatible privileges or memberships.")
    if not exists:
        cursor.execute(sql.SQL("CREATE ROLE {} NOINHERIT {}").format(
            role, sql.SQL("LOGIN" if password is not None else "NOLOGIN"),
        ))
    if password is not None:
        verifier = cursor.connection.pgconn.encrypt_password(
            password.encode(), name.encode(), b"scram-sha-256",
        ).decode()
        cursor.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(role, sql.Literal(verifier)))


def database_identifier(cursor):
    cursor.execute("SELECT current_database()")
    return sql.Identifier(cursor.fetchone()[0])


def provision_roles(connection, migration, web):
    if len({migration.name, web.name, VIEW_OWNER}) != 3:
        raise ValueError("Migration, web and reporting roles must be distinct.")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL search_path = pg_catalog")
        cursor.execute("SELECT pg_advisory_xact_lock(594414)")
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        ensure_role(cursor, migration.name, migration.password)
        ensure_role(cursor, web.name, web.password)
        database = database_identifier(cursor)
        owner, writer = map(sql.Identifier, (migration.name, web.name))
        cursor.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(database, owner, writer))
        cursor.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        cursor.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(owner))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(writer))

        # The legacy Compose database has app objects owned by the bootstrap login.
        # Transfer in this database only. Extension objects stay bootstrap-owned.
        cursor.execute("""
            SELECT relname FROM pg_class
            WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p')
              AND NOT EXISTS (
                SELECT 1 FROM pg_depend WHERE classid = 'pg_class'::regclass
                    AND objid = pg_class.oid AND deptype = 'e'
              )
        """)
        for (table,) in cursor.fetchall():
            cursor.execute(sql.SQL("ALTER TABLE {} OWNER TO {}").format(sql.Identifier("public", table), owner))
        cursor.execute("SELECT to_regprocedure('public.commerce_reject_snapshot_change()') IS NOT NULL")
        if cursor.fetchone()[0]:
            cursor.execute(sql.SQL("ALTER FUNCTION public.commerce_reject_snapshot_change() OWNER TO {}").format(owner))

        for objects, privileges in (
            ("TABLES", "SELECT, INSERT, UPDATE, DELETE"),
            ("SEQUENCES", "USAGE, SELECT"),
        ):
            kind, grants = sql.SQL(objects), sql.SQL(privileges)
            cursor.execute(sql.SQL("GRANT {} ON ALL {} IN SCHEMA public TO {}").format(grants, kind, writer))
            cursor.execute(sql.SQL("""
                ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT {} ON {} TO {}
            """).format(owner, grants, kind, writer))


def provision_reporting(connection, readers, *, migration_name, web_name):
    role_names = {reader.name for reader in readers.values()}
    if len(role_names) != len(readers) or role_names & {VIEW_OWNER, migration_name, web_name}:
        raise ValueError("Each workspace needs a distinct reader login dedicated to analytics.")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL search_path = pg_catalog")
        cursor.execute("SELECT pg_advisory_xact_lock(594414)")
        database = database_identifier(cursor)
        ensure_role(cursor, VIEW_OWNER)
        owner = sql.Identifier(VIEW_OWNER)
        cursor.execute("CREATE SCHEMA IF NOT EXISTS reporting_private")
        cursor.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS reporting AUTHORIZATION {}").format(owner))
        cursor.execute("REVOKE ALL ON SCHEMA reporting_private, reporting FROM PUBLIC")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reporting_private.reader_scope (
                role_oid oid PRIMARY KEY,
                workspace_id bigint NOT NULL,
                active_workspace_id bigint UNIQUE REFERENCES public.accounts_workspace(id) ON DELETE SET NULL,
                CHECK (active_workspace_id IS NULL OR active_workspace_id = workspace_id)
            )
        """)
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public, reporting_private TO {}").format(owner))
        cursor.execute(sql.SQL("GRANT SELECT ON reporting_private.reader_scope TO {}").format(owner))
        cursor.execute(sql.SQL("""
            GRANT SELECT (id, workspace_id, shipping_city, placed_at, status) ON public.orders TO {};
            GRANT SELECT (id, workspace_id, order_id, category_slug, quantity, unit_price, line_discount)
                ON public.order_items TO {};
            GRANT SELECT (workspace_id, order_item_id, amount, recorded_at, status) ON public.refunds TO {};
        """).format(owner, owner, owner))
        cursor.execute(VIEW_SQL)
        for view in ("workspace_scope", *REPORTING_COLUMNS):
            cursor.execute(sql.SQL("ALTER VIEW {} OWNER TO {}").format(sql.Identifier("reporting", view), owner))

        cursor.execute("""
            SELECT pg_roles.rolname, scope.workspace_id FROM reporting_private.reader_scope AS scope
            JOIN pg_roles ON pg_roles.oid = scope.role_oid
        """)
        existing = dict(cursor.fetchall())
        # Scope changes require a new login. An old DSN must never acquire access to another workspace.
        for workspace_id, reader in readers.items():
            if existing.get(reader.name, workspace_id) != workspace_id:
                raise ValueError("Provision a new reader login when reassigning a workspace scope.")
        for name in existing.keys() - role_names:
            role = sql.Identifier(name)
            cursor.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA reporting FROM {}").format(role))
            cursor.execute(sql.SQL("REVOKE USAGE ON SCHEMA reporting FROM {}").format(role))

        cursor.execute("UPDATE reporting_private.reader_scope SET active_workspace_id = NULL")
        for workspace_id, reader in readers.items():
            ensure_role(cursor, reader.name, reader.password)
            role = sql.Identifier(reader.name)
            cursor.execute("""
                SELECT has_schema_privilege(%(reader)s, 'public', 'USAGE, CREATE')
                    OR has_schema_privilege(%(reader)s, 'reporting_private', 'USAGE, CREATE')
                    OR has_schema_privilege(%(reader)s, 'reporting', 'CREATE')
                    OR has_database_privilege(%(reader)s, current_database(), 'CREATE, TEMP')
            """, {"reader": reader.name})
            if cursor.fetchone()[0]:
                raise ValueError(f"Reader {reader.name} already has privileges outside its reporting grants.")
            cursor.execute("""
                INSERT INTO reporting_private.reader_scope (role_oid, workspace_id, active_workspace_id)
                VALUES (pg_catalog.to_regrole(%s)::oid, %s, %s)
                ON CONFLICT (role_oid) DO UPDATE SET active_workspace_id = EXCLUDED.active_workspace_id
            """, (reader.name, workspace_id, workspace_id))
            cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA reporting TO {}").format(role))
            relations = sql.SQL(", ").join(
                sql.Identifier("reporting", view) for view in ("workspace_scope", *REPORTING_COLUMNS)
            )
            cursor.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(relations, role))
            cursor.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET default_transaction_read_only = true").format(role, database))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("roles", "reporting"))
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", interpolate=False)
    try:
        admin_url = os.environ["POSTGRES_ADMIN_DATABASE_URL"]
        migration = login_for_url(os.environ["MIGRATION_DATABASE_URL"], admin_url)
        web = login_for_url(os.environ["DATABASE_URL"], admin_url)
        with psycopg.connect(admin_url) as connection:
            if args.step == "roles":
                provision_roles(connection, migration, web)
            else:
                urls = json.loads(os.environ.get("ANALYTICS_DATABASE_URLS") or "{}")
                if not isinstance(urls, dict) or any(
                    not key.isascii() or not key.isdecimal() or str(int(key)) != key or int(key) < 1
                    for key in urls
                ):
                    raise ValueError("Reader configuration must be keyed by workspace ID.")
                readers = {int(key): login_for_url(url, admin_url) for key, url in urls.items()}
                provision_reporting(connection, readers, migration_name=migration.name, web_name=web.name)
    except KeyError as exc:
        parser.exit(1, f"Missing database configuration {exc.args[0]}.\n")
    except (psycopg.Error, TypeError, ValueError) as exc:
        parser.exit(1, f"Database provisioning failed ({getattr(exc, 'sqlstate', None) or type(exc).__name__}).\n")
    print(f"Database provisioning complete for {args.step}.")


if __name__ == "__main__":
    main()
