import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import isfinite

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.utils import timezone
from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import SqlglotError

from apps.accounts.models import Membership, Workspace
from apps.accounts.permissions import Capability, allows, require_capability
from apps.analytics.gateway import OUTPUT_LIMIT_BYTES
from apps.analytics.relations import REPORTING_COLUMNS, REPORTING_SCHEMA
from apps.analytics.sql_validation import ROW_LIMIT, InvalidQuery, ReportingParser
from apps.knowledge.models import PolicyChunk, PolicyDocument
from apps.knowledge.retrieval import PolicyCitation, PolicyPassageUnavailable, get_citation

from .providers import CLOUDFLARE_EMBEDDING_MODEL, CLOUDFLARE_GENERATION_MODEL, GROQ_GENERATION_MODEL, FakeProvider
from .run_models import InvestigationRun, RunPolicySource, RunTrace

HISTORY_RETENTION = timedelta(days=30)
TRACE_RETENTION = timedelta(days=7)
MAX_POLICY_SOURCES = 200
MAX_TRACE_SQL_CHARS = 8192
MAX_TRACE_ATTEMPTS = 8

TRACE_MODELS = {
    "cloudflare": {CLOUDFLARE_GENERATION_MODEL, CLOUDFLARE_EMBEDDING_MODEL},
    "groq": {GROQ_GENERATION_MODEL},
    "fake": {FakeProvider.model},
}
TRACE_OUTCOMES = {
    "completed", "unavailable", "quota", "quota unavailable", "circuit", "rate limited",
    "invalid response", "rejected", "embedding unavailable", "timed out",
}
FAILURE_CATEGORIES = {
    "invalid_question", "read_only", "no_dataset", "catalog_unavailable", "evidence_unavailable", "provider_unavailable",
    "plan_rejected", "sql_rejected", "sql_timeout", "sql_unavailable", "sql_correction_failed",
    "investigation_limit", "inventory_limit", "inventory_unavailable",
}
SQL_IDENTIFIERS = {REPORTING_SCHEMA, *REPORTING_COLUMNS}.union(*(columns.keys() for columns in REPORTING_COLUMNS.values()))
SCHEMA_REFERENCES = set(REPORTING_COLUMNS) | {f"{REPORTING_SCHEMA}.{name}" for name in REPORTING_COLUMNS}


class RunUnavailable(Http404):
    """The requested run could not be opened in the current workspace."""


@dataclass(frozen=True)
class RunSnapshot:
    run: InvestigationRun
    result: dict
    citations: tuple[PolicyCitation, ...]
    missing_citations: int
    can_inspect: bool
    can_save: bool
    trace: dict


def _active_membership(user_id, workspace_id):
    return Membership.objects.filter(user_id=user_id, workspace_id=workspace_id, user__is_active=True)


def _locked_membership(user_id, workspace_id, capability):
    Workspace.objects.select_for_update(no_key=True).filter(pk=workspace_id).first()
    membership = _active_membership(user_id, workspace_id).first()
    require_capability(membership, capability)
    return membership


def _visible_runs(user_id, workspace_id, *, saved, search="", status=""):
    active = _active_membership(user_id, workspace_id)
    analysts = active.filter(role__in=(Membership.Role.ANALYST, Membership.Role.ADMIN))
    admins = active.filter(role=Membership.Role.ADMIN)
    restricted_sources = RunPolicySource.objects.filter(run_id=OuterRef("pk"), chunk__isnull=False).filter(
        Q(chunk__document__visibility=PolicyDocument.Visibility.ADMIN) | ~Q(chunk__document__workspace_id=workspace_id),
    )
    runs = InvestigationRun.objects.filter(workspace_id=workspace_id).filter(Exists(active)).alias(
        current_admin=Exists(admins), restricted_source=Exists(restricted_sources), current_analyst=Exists(analysts),
    ).filter(Q(current_admin=True) | Q(admin_only=False, restricted_source=False))
    if settings.PUBLIC_WORKSPACE:
        runs = runs.filter(owner_id=user_id)
    if saved is True:
        runs = runs.filter(saved_at__isnull=False)
    elif saved is False:
        runs = runs.filter(owner_id=user_id, current_analyst=True).filter(
            Q(saved_at__isnull=False) | Q(created_at__gte=timezone.now() - HISTORY_RETENTION),
        )
    else:
        runs = runs.filter(
            Q(saved_at__isnull=False) | Q(owner_id=user_id, current_analyst=True, created_at__gte=timezone.now() - HISTORY_RETENTION),
        )
    if search:
        search = search[:100]
        matches = Q(owner_id=user_id, question__icontains=search)
        if saved:
            matches |= Q(owner__username__icontains=search)
        runs = runs.filter(matches)
    if status:
        runs = runs.filter(status=status)
    return runs


def list_runs(*, user_id, workspace_id, saved=False, search="", status=""):
    require_capability(_active_membership(user_id, workspace_id).first(), Capability.READ_REPORTS if saved else Capability.ASK)
    return _visible_runs(user_id, workspace_id, saved=saved, search=search, status=status).select_related("owner").defer("result")


def _numeric_cell(value):
    if isinstance(value, Decimal):
        return format(value, "f") if value.is_finite() else None
    if type(value) is float:
        return value if isfinite(value) else None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if type(value) is str:
        return value.replace("\x00", "")
    return value if type(value) in (int, bool, type(None)) else None


def _snapshot_rows(columns, rows):
    display = []
    decimals = set(range(len(columns)))
    size = len(json.dumps(columns, ensure_ascii=False).encode("utf-8")) + 2
    for row in rows[:ROW_LIMIT]:
        if len(row) != len(columns):
            break
        clean_row = [_numeric_cell(value) for value in row]
        size += len(json.dumps(clean_row, ensure_ascii=False).encode("utf-8")) + 2
        if size > OUTPUT_LIMIT_BYTES:
            break
        display.append(clean_row)
        decimals.intersection_update(
            index for index, value in enumerate(row) if value is None or isinstance(value, Decimal)
        )
    return display, sorted(decimals) if display else []


def _snapshot_result(result, attribution):
    columns = [str(column)[:128] for column in result.columns[:16]]
    rows, decimal_columns = _snapshot_rows(columns, result.rows)
    report = result.return_comparison
    policy = result.policy_search
    change = result.sales_change
    return {
        "message": result.message,
        "prior_outputs": [
            {"message": item.message, "columns": item.columns, "rows": _snapshot_rows(item.columns, item.rows)[0],
             "source_note": item.source_note or (item.metric.description if item.metric else ""),
             "truncated": item.truncated}
            for item in result.prior_outputs
        ],
        "columns": columns,
        "rows": rows,
        "decimal_columns": decimal_columns,
        "truncated": result.truncated or len(rows) != len(result.rows),
        "metric": asdict(result.metric) if result.metric else None,
        "source_note": result.source_note,
        "filters": result.sales_context.serialize() if result.sales_context else None,
        "return_comparison": {
            "order_month": report.order_month.isoformat(), "cities": report.cities, "category_slug": report.category_slug,
            "late": report.late, "on_time": report.on_time, "eligible": report.eligible,
            "needs_review": report.needs_review, "reason_counts": report.reason_counts, "total_approved": report.total_approved,
        } if report else None,
        "policy": {"mode": policy.mode, "event_on": policy.event_on.isoformat(), "conflict_count": len(policy.conflicts)} if policy else None,
        "sales_change": {key: _numeric_cell(value) for key, value in {**asdict(change), "unexplained": change.unexplained}.items()} if change else None,
        "stock_alerts": result.stock_alerts,
        "findings": result.findings,
        "limitation": result.limitation,
        "retrieval_mode": result.retrieval_mode or (policy.mode if policy else None),
        "provider": attribution,
    }


def _trace_count(value):
    return min(value, 2**31 - 1) if type(value) is int and value >= 0 else None


def _redact_sql(statement):
    if not isinstance(statement, str) or len(statement) > MAX_TRACE_SQL_CHARS:
        return None
    try:
        dialect = Postgres()
        statements = ReportingParser(dialect=dialect).parse(dialect.tokenize(statement), statement)
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            return None
        tree = statements[0]
        aliases = {}
        placeholders = {}
        for node in list(tree.walk()):
            if isinstance(node, exp.Identifier) and node.this not in SQL_IDENTIFIERS:
                node.set("this", aliases.setdefault(node.this, f"alias_{len(aliases) + 1}"))
            elif isinstance(node, exp.Placeholder):
                node.set("this", placeholders.setdefault(node.this, f"parameter_{len(placeholders) + 1}"))
            elif isinstance(node, exp.Literal) and not (
                isinstance(node.parent, exp.Limit) and not node.is_string and node.this == str(ROW_LIMIT + 1)
            ):
                node.replace(exp.Placeholder(this="constant"))
        redacted = tree.sql(dialect="postgres", comments=False)
        return redacted if len(redacted) <= MAX_TRACE_SQL_CHARS else None
    except (InvalidQuery, SqlglotError, RecursionError):
        return None


def _attempt_details(attempts):
    return [
        {
            "provider": attempt.provider, "model": attempt.model,
            "outcome": attempt.outcome if attempt.outcome in TRACE_OUTCOMES else "unavailable",
            "input_tokens": _trace_count(attempt.input_tokens), "output_tokens": _trace_count(attempt.output_tokens),
        }
        for attempt in tuple(attempts)[:MAX_TRACE_ATTEMPTS]
        if attempt.model in TRACE_MODELS.get(attempt.provider, ())
    ]


def _trace_details(result, attempt_details, duration_ms, trace):
    schema_sources = trace.get("schema_source_ids")
    if not isinstance(schema_sources, (tuple, list)):
        schema_sources = ()
    fallback = None
    for attempt in attempt_details:
        if attempt["provider"] == "groq":
            break
        if attempt["provider"] == "cloudflare" and attempt["model"] != CLOUDFLARE_EMBEDDING_MODEL:
            fallback = attempt["outcome"] if attempt["outcome"] != "completed" else None
    else:
        fallback = None
    failure = trace.get("failure_category") or getattr(result, "failure_category", None)
    return {
        "duration_ms": _trace_count(duration_ms),
        "steps": trace.get("steps", []),
        "query_duration_ms": _trace_count(trace.get("query_duration_ms")),
        "row_count": len(result.rows),
        "schema_source_ids": sorted({key for key in schema_sources if isinstance(key, str) and key in SCHEMA_REFERENCES}),
        "sql_executions": _trace_count(trace.get("sql_executions")),
        "failure_category": failure if isinstance(failure, str) and failure in FAILURE_CATEGORIES else None,
        "fallback_reason": fallback,
        "attempts": attempt_details,
        "generated_sql": _redact_sql(result.generated_sql) if result.sql_template else None,
        "sql": _redact_sql(trace.get("sql")) if result.status == InvestigationRun.Status.ANSWERED else None,
    }


@transaction.atomic
def record_run(*, user_id, workspace_id, question, result, attempts=(), duration_ms=0, trace=None):
    membership = _locked_membership(user_id, workspace_id, Capability.ASK)
    report = result.return_comparison
    policy = result.policy_search
    citations = report.citations if report else policy.citations if policy else ()
    referenced = {citation.passage_id: citation for citation in citations}
    current_sources = dict(PolicyChunk.objects.filter(pk__in=referenced, document__workspace_id=workspace_id).values_list(
        "pk", "document__visibility",
    ))
    owns_admin_evidence = any(citation.visibility == PolicyDocument.Visibility.ADMIN for citation in citations) or (
        PolicyDocument.Visibility.ADMIN in current_sources.values()
    )
    if owns_admin_evidence:
        require_capability(membership, Capability.MANAGE_WORKSPACE)
    admin_conflict = bool(policy and policy.conflicts and allows(membership, Capability.MANAGE_WORKSPACE))
    attempt_details = _attempt_details(attempts)
    attribution = next((
        {"provider": attempt["provider"], "model": attempt["model"]}
        for attempt in reversed(attempt_details) if attempt["outcome"] == "completed"
    ), None)
    snapshot = _snapshot_result(result, attribution)
    if len(referenced) > MAX_POLICY_SOURCES:
        snapshot["omitted_policy_sources"] = len(referenced) - MAX_POLICY_SOURCES
    run = InvestigationRun.objects.create(
        workspace_id=workspace_id, owner_id=user_id, question=question.replace("\x00", "")[:500],
        status=result.status, result=snapshot, snapshot_at=result.snapshot,
        admin_only=owns_admin_evidence or admin_conflict,
    )
    RunPolicySource.objects.bulk_create([
        RunPolicySource(
            run=run, chunk_id=source_id if source_id in current_sources else None, source_id=source_id,
            source_revision=citation.source_revision, content_hash=citation.content_hash,
            event_on=policy.event_on if policy else None,
        )
        for source_id, citation in list(referenced.items())[:MAX_POLICY_SOURCES]
    ])
    RunTrace.objects.create(run=run, details=_trace_details(result, attempt_details, duration_ms, trace or {}))
    return run


def _current_citations(run, user_id):
    citations = []
    missing = run.result.get("omitted_policy_sources", 0)
    for source in run.policy_sources.order_by("pk"):
        if source.chunk_id != source.source_id:
            missing += 1
            continue
        try:
            citation = get_citation(user_id=user_id, workspace_id=run.workspace_id, passage_id=source.source_id, event_on=source.event_on)
        except PolicyPassageUnavailable:
            missing += 1
            continue
        if (citation.source_revision, citation.content_hash) != (source.source_revision, source.content_hash):
            missing += 1
            continue
        citations.append(citation)
    return tuple(citations), missing


@transaction.atomic
def get_run(*, user_id, workspace_id, run_id, capability=Capability.READ_REPORTS):
    membership = _locked_membership(user_id, workspace_id, capability)
    run = _visible_runs(user_id, workspace_id, saved=None).select_related("owner").filter(pk=run_id).first()
    if not run:
        raise RunUnavailable
    citations, missing = _current_citations(run, user_id)
    result = dict(run.result)
    if missing and result.get("return_comparison"):
        result.update(
            message="The saved return outcome is unavailable.", columns=[], rows=[], findings=[], decimal_columns=[],
            return_comparison=None, limitation="One or more sources changed or became unavailable after this run.",
        )
    if run.owner_id != user_id:
        run.question = ""
    # A caller should render the authorized result even if it accesses it via the model.
    run.result = result
    can_inspect = allows(membership, Capability.INSPECT_SQL)
    trace = {}
    if can_inspect and run.created_at >= timezone.now() - TRACE_RETENTION:
        trace = RunTrace.objects.filter(run=run).values_list("details", flat=True).first() or {}
        if trace:
            trace["policy_source_ids"] = [citation.passage_id for citation in citations]
    return RunSnapshot(
        run=run, result=result, citations=citations, missing_citations=missing, can_inspect=can_inspect,
        can_save=run.status == InvestigationRun.Status.ANSWERED and run.owner_id == user_id and missing == 0
        and allows(membership, Capability.SAVE_REPORTS), trace=trace,
    )


@transaction.atomic
def save_run(*, user_id, workspace_id, run_id):
    _locked_membership(user_id, workspace_id, Capability.SAVE_REPORTS)
    scoped = _visible_runs(user_id, workspace_id, saved=False).filter(pk=run_id, status=InvestigationRun.Status.ANSWERED)
    run = scoped.select_for_update().first()
    if not run:
        raise RunUnavailable
    if run.saved_at is None:
        _, missing = _current_citations(run, user_id)
        if missing:
            raise RunUnavailable
        run.saved_at = timezone.now()
        run.save(update_fields=("saved_at",))
    return run


@transaction.atomic
def prune_investigations(*, batch_size=1000):
    if not 1 <= batch_size <= 5000:
        raise ValueError("Batch size must be between 1 and 5,000.")
    now = timezone.now()
    expired_runs = list(InvestigationRun.objects.select_for_update(skip_locked=True).filter(
        saved_at__isnull=True, created_at__lt=now - HISTORY_RETENTION,
    ).order_by("created_at").values_list("pk", flat=True)[:batch_size])
    InvestigationRun.objects.filter(pk__in=expired_runs).delete()
    expired_traces = list(RunTrace.objects.select_for_update(of=("self",), skip_locked=True).filter(
        run__created_at__lt=now - TRACE_RETENTION,
    ).order_by("run__created_at").values_list("run_id", flat=True)[:batch_size])
    RunTrace.objects.filter(run_id__in=expired_traces).delete()
    return len(expired_runs), len(expired_traces)
