import json
import os
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from apps.analytics import gateway
from apps.analytics.gateway import AnalyticsRepairable, AnalyticsTimeout, AnalyticsUnavailable, execute_exploratory_query
from apps.analytics.sql_validation import InvalidQuery, validate_query
from deploy.database import Login, provision_reporting, provision_roles


@pytest.mark.parametrize("query", [
    "DELETE FROM reporting.order_lines",
    "SELECT city FROM order_lines; SELECT city FROM order_lines",
    "SELECT city INTO copied FROM order_lines",
    "SELECT city FROM order_lines FOR UPDATE",
    "SELECT * FROM order_lines",
    "SELECT customer_id FROM order_lines",
    "SELECT orders.city FROM public.orders",
    "SELECT rolname FROM pg_catalog.pg_roles",
    "SELECT workspace_id FROM reporting.workspace_scope",
    "SELECT city FROM order_lines WHERE city IN (SELECT name FROM public.customers)",
    "WITH support AS (SELECT body FROM ticket_messages) SELECT city FROM order_lines",
    "WITH x AS (DELETE FROM orders RETURNING id) SELECT city FROM order_lines",
    "SELECT current_user FROM order_lines",
    "SELECT pg_sleep(1) FROM order_lines",
    "SELECT 'Mumbai' FROM order_lines",
    "SELECT city FROM order_lines CROSS JOIN refund_allocations",
    "SELECT city FROM order_lines o JOIN refund_allocations r ON o.quantity = r.amount",
    "SELECT a.city FROM order_lines a JOIN order_lines b ON a.line_id = b.line_id",
    "WITH s AS (SELECT quantity AS line_id FROM order_lines) "
    "SELECT r.amount FROM s JOIN refund_allocations r ON s.line_id = r.line_id",
    "WITH RECURSIVE s AS (SELECT city FROM order_lines) SELECT city FROM s",
    "SELECT city FROM order_lines OFFSET 1",
])
def test_disallowed_queries_fail_before_connecting(query, monkeypatch):
    def no_connection(*args, **kwargs):
        pytest.fail("A rejected query reached the database connection.")

    monkeypatch.setattr(gateway.psycopg, "connect", no_connection)
    with pytest.raises(InvalidQuery):
        execute_exploratory_query(workspace_id=1, query=query, parameters={})


@pytest.mark.parametrize("parameters", [{}, {"city": ["Mumbai"]}, {"city": "ok", "unused": 1}])
def test_parameters_require_matching_names_and_bounded_scalar_values(parameters):
    with pytest.raises(InvalidQuery):
        validate_query("SELECT city FROM order_lines WHERE city = :city", parameters)


def test_unsupported_statement_is_redacted(caplog):
    with pytest.raises(InvalidQuery):
        execute_exploratory_query(workspace_id=1, query="VACUUM redaction_test_marker", parameters={})
    assert "redaction_test_marker" not in caplog.text


@pytest.fixture(scope="module")
def scoped_database():
    bootstrap = os.environ["POSTGRES_ADMIN_DATABASE_URL"]
    database = "p04_test_" + secrets.token_hex(6)
    migration, web, reader_a, reader_b = (
        Login(f"{database}_{kind}", secrets.token_urlsafe(24)) for kind in ("m", "w", "a", "b")
    )
    test_admin = make_conninfo(bootstrap, dbname=database)

    def login_url(login):
        return make_conninfo(test_admin, user=login.name, password=login.password)

    def django_url(login):
        # The local bootstrap and web URLs use the same loopback PostgreSQL host and port.
        parts = urlsplit(bootstrap)
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        host = f"{host}:{parts.port}" if parts.port else host
        return urlunsplit(parts._replace(netloc=f"{login.name}:{login.password}@{host}", path=f"/{database}"))

    with psycopg.connect(bootstrap, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            with psycopg.connect(test_admin) as connection:
                provision_roles(connection, migration, web)
            env = {
                **os.environ, "DATABASE_URL": django_url(web), "MIGRATION_DATABASE_URL": django_url(migration),
                "ANALYTICS_DATABASE_URLS": "{}",
            }
            for command in (
                ["migrate", "--settings=config.settings.migration", "--noinput"],
                ["seed_demo", "--profile", "tiny", "--seed", "42", "--settings=config.settings.local"],
            ):
                subprocess.run([sys.executable, "manage.py", *command], env=env, check=True, capture_output=True)
            with psycopg.connect(test_admin) as connection:
                a, b = [row[0] for row in connection.execute("SELECT id FROM public.accounts_workspace ORDER BY id")]
                provision_reporting(connection, {a: reader_a, b: reader_b}, migration_name=migration.name, web_name=web.name)
            yield test_admin, login_url(web), {a: login_url(reader_a), b: login_url(reader_b)}, (reader_a, reader_b), migration, web
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))
            for role in (reader_a, reader_b, migration, web):
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role.name)))


def test_role_isolation_and_web_permissions(scoped_database):
    admin_dsn, web_dsn, readers, _, _, _ = scoped_database
    with psycopg.connect(web_dsn, autocommit=True) as web:
        assert web.execute("SELECT count(*) FROM public.accounts_workspace").fetchone() == (2,)
        web.execute("UPDATE public.accounts_workspace SET name = name")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute("CREATE TABLE public.extra (n int)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute("SELECT * FROM reporting.order_lines")

    with psycopg.connect(admin_dsn) as admin:
        flags = admin.execute("""
            SELECT rolcanlogin, rolsuper, rolbypassrls, c.reloptions
            FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner
            WHERE c.oid = 'reporting.order_lines'::regclass
        """).fetchone()
        assert flags == (False, False, False, ["security_barrier=true"])
        privileges = admin.execute("""
            SELECT has_column_privilege('analyst_reporting_owner', 'public.orders', 'shipping_city', 'SELECT'),
                   has_column_privilege('analyst_reporting_owner', 'public.orders', 'customer_id', 'SELECT'),
                   has_table_privilege('analyst_reporting_owner', 'public.payments', 'SELECT')
        """).fetchone()
        assert privileges == (True, False, False)

    for workspace_id, reader_dsn in readers.items():
        with psycopg.connect(reader_dsn, autocommit=True) as reader:
            assert reader.execute("SHOW transaction_read_only").fetchone() == ("on",)
            assert reader.execute("SELECT * FROM reporting.workspace_scope").fetchall() == [(workspace_id,)]
            role = reader.execute("SELECT current_user").fetchone()[0]
            assert reader.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = %s", (role,)).fetchone() == (False,)
            reader.execute("SET default_transaction_read_only = off")
            for statement in (
                "SELECT * FROM public.accounts_user",
                "SELECT * FROM public.orders",
                "SELECT * FROM public.payments",
                "SELECT * FROM public.ticket_messages",
                "SELECT * FROM reporting_private.reader_scope",
                "UPDATE public.order_items SET quantity = 2",
                "CREATE TEMP TABLE extra (n int)",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    reader.execute(statement)
            assert reader.execute("SELECT has_table_privilege('reporting.order_lines', 'UPDATE')").fetchone() == (False,)
            with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
                reader.execute("UPDATE reporting.order_lines SET quantity = 2")


def test_all_workbench_examples_execute_on_the_scoped_reader(scoped_database, settings):
    from apps.workspace.query_views import EXAMPLES

    _, _, readers, _, _, _ = scoped_database
    workspace = next(iter(readers))
    settings.ANALYTICS_DATABASE_URLS = {str(workspace): readers[workspace]}
    assert len(EXAMPLES) >= 5
    for example in EXAMPLES:
        result = execute_exploratory_query(
            workspace_id=workspace, query=example["query"], parameters=json.loads(example["params"] or "{}"),
            snapshot=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        assert result.columns, example["title"]


def test_gateway_keeps_alternating_workspace_results_separate(scoped_database, settings, caplog):
    _, _, readers, _, _, _ = scoped_database
    a, b = readers
    settings.ANALYTICS_DATABASE_URLS = {str(workspace): dsn for workspace, dsn in readers.items()}
    caplog.set_level("INFO", logger="apps.analytics.gateway")
    query = """
        WITH successful AS (
            SELECT line_id, SUM(amount) AS refunded FROM refund_allocations GROUP BY line_id
        )
        SELECT SUM(o.quantity * o.unit_price - o.line_discount - COALESCE(r.refunded, 0)) AS net
        FROM order_lines o LEFT JOIN successful r ON o.line_id = r.line_id
        WHERE o.order_status = :status AND o.city IN (SELECT city FROM order_lines WHERE city = :city)
    """
    for workspace_id, expected in ((a, "17200.00"), (b, "48000.00"), (a, "17200.00")):
        result = execute_exploratory_query(workspace_id=workspace_id, query=query, parameters={"status": "completed", "city": "Mumbai"})
        assert result.rows == ((Decimal(expected),),)
        assert result.columns == ("net",)
        assert not result.truncated
    assert "outcome=complete" in caplog.text
    assert "Mumbai" not in caplog.text and "SELECT" not in caplog.text

    settings.ANALYTICS_DATABASE_URLS[str(a)] = readers[b]
    with pytest.raises(AnalyticsUnavailable, match="does not match"):
        execute_exploratory_query(workspace_id=a, query=query, parameters={"status": "completed", "city": "Mumbai"})
    with pytest.raises(AnalyticsUnavailable, match="unavailable for this workspace"):
        execute_exploratory_query(workspace_id=b + 1, query=query, parameters={"status": "completed", "city": "Mumbai"})


def test_gateway_bounds_output_and_recovers_from_timeout(scoped_database, settings):
    admin_dsn, _, readers, _, _, _ = scoped_database
    workspace = next(iter(readers))
    settings.ANALYTICS_DATABASE_URLS = {str(workspace): readers[workspace]}
    with psycopg.connect(admin_dsn) as admin:
        new_ids = [row[0] for row in admin.execute("""
            INSERT INTO public.order_items (workspace_id, order_id, variant_id, category_slug,
                                            category_name, quantity, unit_price, line_discount)
            SELECT workspace_id, order_id, variant_id, category_slug, category_name, quantity, unit_price, line_discount
            FROM (SELECT * FROM public.order_items WHERE workspace_id = %s ORDER BY id LIMIT 1) item
            CROSS JOIN generate_series(1, 210) RETURNING id
        """, (workspace,))]
    try:
        result = execute_exploratory_query(workspace_id=workspace, query="SELECT line_id FROM order_lines ORDER BY line_id", parameters={})
        assert len(result.rows) == 200 and result.truncated
        query = "SELECT " + ", ".join(f":label AS column_{n}" for n in range(16)) + " FROM order_lines"
        result = execute_exploratory_query(workspace_id=workspace, query=query, parameters={"label": "🙂" * 200})
        size = len(json.dumps((result.columns, result.rows), ensure_ascii=False).encode("utf-8"))
        assert len(result.rows) == 2 and result.truncated and size <= 32 * 1024
    finally:
        with psycopg.connect(admin_dsn) as admin:
            admin.execute("DELETE FROM public.order_items WHERE id = ANY(%s)", (new_ids,))

    query = "SELECT count(*) AS lines FROM order_lines"
    with psycopg.connect(admin_dsn) as admin:
        admin.execute("LOCK TABLE public.orders IN ACCESS EXCLUSIVE MODE")
        started = monotonic()
        with pytest.raises(AnalyticsTimeout):
            execute_exploratory_query(workspace_id=workspace, query=query, parameters={})
        assert 2.5 <= monotonic() - started < 8
    assert execute_exploratory_query(workspace_id=workspace, query=query, parameters={}).rows == ((4,),)


def test_investigation_binds_snapshot_and_distinguishes_correctable_reader_errors(scoped_database, settings):
    _, _, readers, _, _, _ = scoped_database
    workspace = next(iter(readers))
    settings.ANALYTICS_DATABASE_URLS = {str(workspace): readers[workspace]}
    scope = {"workspace_id": workspace, "allowed_relations": {"order_lines"}, "allow_join": False}
    as_of = datetime(2025, 11, 1, tzinfo=timezone.utc)
    result = execute_exploratory_query(
        query="SELECT COUNT(*) AS lines FROM order_lines WHERE placed_at >= :reporting_as_of",
        parameters={"reporting_as_of": datetime(2025, 10, 1, tzinfo=timezone.utc)}, snapshot=as_of, **scope,
    )
    assert result.rows == ((1,),)

    with pytest.raises(AnalyticsRepairable):
        execute_exploratory_query(query="SELECT city, COUNT(*) AS lines FROM order_lines", parameters={}, snapshot=as_of, **scope)
    fixed = execute_exploratory_query(
        query="SELECT city, COUNT(*) AS lines FROM order_lines GROUP BY city", parameters={}, snapshot=as_of, **scope,
    )
    assert fixed.rows == (("Mumbai", 1),)


def test_reader_scope_revocation_and_reassignment(scoped_database):
    admin_dsn, _, readers, (reader_a, reader_b), migration, web = scoped_database
    a, b = readers
    with psycopg.connect(admin_dsn) as connection:
        with pytest.raises(ValueError, match="new reader login"):
            provision_reporting(connection, {b: reader_a}, migration_name=migration.name, web_name=web.name)
        provision_reporting(connection, {b: reader_b}, migration_name=migration.name, web_name=web.name)
    try:
        with psycopg.connect(readers[a]) as reader:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute("SELECT city FROM reporting.order_lines")
        with psycopg.connect(admin_dsn) as connection:
            with pytest.raises(ValueError, match="new reader login"):
                provision_reporting(connection, {b: reader_a}, migration_name=migration.name, web_name=web.name)
    finally:
        with psycopg.connect(admin_dsn) as connection:
            provision_reporting(connection, {a: reader_a, b: reader_b}, migration_name=migration.name, web_name=web.name)
