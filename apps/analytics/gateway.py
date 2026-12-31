import json
import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from math import floor
from time import monotonic

import psycopg
from django.conf import settings
from django.db import DatabaseError

from apps.accounts.models import Workspace
from .sql_validation import InvalidQuery, ROW_LIMIT, validate_query

logger = logging.getLogger(__name__)
OUTPUT_LIMIT_BYTES = 32 * 1024


class AnalyticsUnavailable(Exception):
    """The workspace does not have a usable restricted connection."""


class AnalyticsTimeout(AnalyticsUnavailable):
    """The database cancelled a statement that exceeded its time budget."""


class AnalyticsRepairable(AnalyticsUnavailable):
    """A validated read failed on correctable PostgreSQL syntax or schema usage."""


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    truncated: bool
    duration_ms: int
    sql_template: str | None = None
    database: str | None = None


def execute_exploratory_query(
    *, workspace_id: int, query: str, parameters: Mapping[str, object],
    allowed_relations: Collection[str] | None = None, allow_join: bool = True, snapshot: datetime | None = None,
    timeout_seconds: float | None = None,
) -> QueryResult:
    """Run a validated query for a workspace already authorized by the caller."""
    started = monotonic()
    outcome = "rejected"
    rows = []
    try:
        statement, bound = validate_query(
            query, parameters, allowed_relations=allowed_relations, allow_join=allow_join, snapshot=snapshot,
        )
        outcome = "unavailable"
        if type(workspace_id) is not int or workspace_id < 1:
            raise AnalyticsUnavailable("A workspace scope is required.")
        dsn = settings.ANALYTICS_DATABASE_URLS.get(str(workspace_id))
        if not dsn and settings.ANALYTICS_DATABASE_URLS_BY_SLUG:
            slug = Workspace.objects.filter(pk=workspace_id).values_list("slug", flat=True).first()
            dsn = settings.ANALYTICS_DATABASE_URLS_BY_SLUG.get(slug)
        if not dsn:
            raise AnalyticsUnavailable("Analytics is unavailable for this workspace.")
        if timeout_seconds is not None and timeout_seconds < 2:
            raise AnalyticsTimeout("There is not enough time to open the analytics connection.")
        connect_timeout = min(3, floor(timeout_seconds)) if timeout_seconds is not None else 3
        with psycopg.connect(dsn, connect_timeout=connect_timeout) as connection, connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            remaining = min(3, timeout_seconds - (monotonic() - started)) if timeout_seconds is not None else 3
            if remaining <= 0:
                raise AnalyticsTimeout("The analytics query exceeded its time budget.")
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", (str(max(1, int(remaining * 1000))),))
            cursor.execute("SET LOCAL search_path = pg_catalog")
            cursor.execute("SELECT workspace_id FROM reporting.workspace_scope")
            if cursor.fetchall() != [(workspace_id,)]:
                raise AnalyticsUnavailable("The analytics connection does not match the workspace.")
            try:
                if timeout_seconds is not None:
                    remaining = min(3, timeout_seconds - (monotonic() - started))
                    if remaining <= 0:
                        raise AnalyticsTimeout("The analytics query exceeded its time budget.")
                    cursor.execute("SELECT set_config('statement_timeout', %s, true)", (str(max(1, int(remaining * 1000))),))
                cursor.execute(statement, bound)
            except (psycopg.errors.SyntaxError, psycopg.errors.UndefinedColumn, psycopg.errors.GroupingError):
                outcome = "needs_correction"
                raise AnalyticsRepairable("Check SQL syntax, column names, and grouping against the reporting schema.") from None
            database = connection.info.dbname
            columns = tuple(column.name for column in cursor.description)
            output_bytes = len(json.dumps(columns, ensure_ascii=False).encode("utf-8")) + 2
            for row in cursor:
                size = len(json.dumps(row, ensure_ascii=False, default=str).encode("utf-8")) + 2
                if len(rows) >= ROW_LIMIT or output_bytes + size > OUTPUT_LIMIT_BYTES:
                    break
                rows.append(row)
                output_bytes += size
            else:
                outcome = "complete"
            if outcome != "complete":
                outcome = "truncated"
        return QueryResult(columns, tuple(rows), outcome == "truncated", round((monotonic() - started) * 1000), statement, database)
    except InvalidQuery:
        raise
    except psycopg.errors.QueryCanceled:
        outcome = "timeout"
        raise AnalyticsTimeout("The analytics query exceeded its time budget.") from None
    except (psycopg.Error, DatabaseError, ValueError):
        outcome = "unavailable"
        raise AnalyticsUnavailable("The analytics query could not be completed.") from None
    finally:
        logger.info("Analytics outcome=%s rows=%d duration_ms=%d", outcome, len(rows), round((monotonic() - started) * 1000))
