import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from django.db import DatabaseError
from django.db.models import Count, Q
from django.db.models.functions import ExtractYear
from django.utils.timezone import localdate
from sqlglot import exp, parse_one

from apps.accounts.models import Membership
from apps.accounts.permissions import Capability, require_capability
from apps.analytics.gateway import (
    AnalyticsRepairable, AnalyticsTimeout, AnalyticsUnavailable, QueryResult, execute_exploratory_query,
)
from apps.analytics.metrics import NET_SALES, REPORT_TIME_ZONE, MetricDefinition, compare_city_net_sales, inr, month_bounds
from apps.analytics.sales_explanation import SalesChange, count_stock_alerts, reconcile_sales
from apps.analytics.sql_validation import ROW_LIMIT, CorrectableQuery, InvalidQuery
from apps.catalog.services import search_catalog
from apps.catalog.sync import StaleCatalog
from apps.commerce.models import Dataset, Order
from apps.knowledge.evaluation import ReturnPolicyComparison, compare_approved_returns
from apps.knowledge.retrieval import PolicySearchResult, search_documents

from .budget import MAX_ANALYTICS_QUERIES, InvestigationBudget, InvestigationLimit
from .conversation import SalesContext
from .metric_routing import (
    ClarificationNeeded, MetricRequest, city_list_months, resolve_metric, resolve_sales_followup, wants_sales_explanation,
)
from .plans import InvalidPlan, NumericClaim, decode_plan
from .policy_routing import PolicyQuestion, ReturnQuestion, resolve_policy
from .providers import (
    GenerationReply, GenerationRequest, ProviderError, ProviderOutputError, ProviderUnavailable,
)
from .sql_generation import SqlTask, checked_sql, city_task, generation_request, resolve_sql_task, reviewed_fallback

MAX_QUESTION_LENGTH = 500
_GREETING = re.compile(r"(?:hi|hello|hey|good (?:morning|afternoon|evening))[.!?]*", re.IGNORECASE)
_ORDER_TOTAL = re.compile(
    r"(?:how many|count|total|number of) (?:(pending|completed|cancelled|canceled) )?orders(?: are there| do we have)?"
)
_ORDER_COUNTS = re.compile(
    r"(?:how many orders|(?:show |count )?(?:total )?orders|order counts?) (?:by|per|in each) "
    r"(?:(?:shipping )?city(?: (?:by|per|and|for each|in each) (?:calendar )?year)?"
    r"|(?:calendar )?year (?:by|per|and|for each|in each) (?:shipping )?city)"
)
_CITY_LIST = re.compile(
    r"(?:please\s+)?(?:(?:list|show)(?:\s+me)?(?:\s+all)?(?:\s+the)?\s+cities"
    r"(?:\s+in\s+(?:this|the|my)\s+(?:workspace|dataset))?"
    r"|(?:which|what)\s+cities\s+are\s+in\s+(?:this|the|my)\s+(?:workspace|dataset))"
    r"(?:\s+(?:in|for|during)\s+(?P<period>.+?))?[.!?]*",
    re.IGNORECASE,
)
_RECORD_CHANGE = re.compile(
    r"^(?:please\s+)?(?:delete|erase|drop|truncate)\b|"
    r"^(?:please\s+)?(?:change|replace|update|set)\b.*\b(?:workspace role|(?:approved )?return (?:window|rule))\b",
    re.IGNORECASE,
)


class Broker(Protocol):
    has_live_generation: bool

    def generate(self, request: GenerationRequest) -> GenerationReply: ...

    def embed_question(self, question: str) -> tuple[str, Sequence[float]] | None: ...

    def embed_policy_question(self, text: str, **scope) -> tuple[str, Sequence[float]] | None: ...


@dataclass(frozen=True)
class Investigation:
    status: Literal["answered", "clarification", "unavailable", "rejected"]
    message: str
    columns: tuple[str, ...] = ()
    rows: tuple[tuple, ...] = ()
    truncated: bool = False
    snapshot: datetime | None = None
    metric: MetricDefinition | None = None
    choices: tuple[tuple[str, str], ...] = ()
    retrieval_mode: str | None = None
    findings: tuple[str, ...] = ()
    reset_at: datetime | None = None
    policy_search: PolicySearchResult | None = None
    return_comparison: ReturnPolicyComparison | None = None
    sales_context: SalesContext | None = None
    sales_change: SalesChange | None = None
    stock_alerts: int | None = None
    limitation: str | None = None
    failure_category: str | None = None
    schema_source_ids: tuple[str, ...] = ()
    sql_template: str | None = None
    query_duration_ms: int | None = None
    source_note: str | None = None
    generated_sql: str | None = None
    reviewed_sql: str | None = None
    query_parameters: str | None = None
    prior_outputs: tuple = ()


def _require_analyst(user_id, workspace_id):
    membership = Membership.objects.filter(user_id=user_id, workspace_id=workspace_id, user__is_active=True).first()
    require_capability(membership, Capability.ASK)


def _order_counts(*, workspace_id, snapshot, yearly=False, total=False, status=None):
    orders = Order.objects.filter(workspace_id=workspace_id, placed_at__lte=snapshot)
    if total:
        if status:
            orders = orders.filter(status=status)
        return ((orders.count(),),)
    if yearly:
        orders = orders.annotate(year=ExtractYear("placed_at", tzinfo=REPORT_TIME_ZONE))
    dimensions = ("shipping_city", "year") if yearly else ("shipping_city",)
    sort = ("year", "-total", "shipping_city") if yearly else ("-total", "shipping_city")
    return tuple(
        orders.values(*dimensions).annotate(total=Count("pk")).order_by(*sort)
        .values_list(*dimensions, "total")[:ROW_LIMIT + 1]
    )


def _shipping_cities(*, workspace_id, snapshot, months):
    orders = Order.objects.filter(workspace_id=workspace_id, placed_at__lte=snapshot).exclude(shipping_city="")
    if not months:
        return tuple(orders.order_by("shipping_city").values_list("shipping_city").distinct()[:ROW_LIMIT + 1])

    selected = Q()
    counts = {}
    for index, month in enumerate(months):
        start, end = month_bounds(month)
        period = Q(placed_at__gte=start, placed_at__lt=end)
        selected |= period
        counts[f"orders_{index}"] = Count("pk", filter=period)
    return tuple(
        orders.filter(selected).values("shipping_city").annotate(**counts)
        .order_by("shipping_city").values_list("shipping_city", *counts)[:ROW_LIMIT + 1]
    )


def _policy_answer(*, user_id, workspace_id, question, request, snapshot, broker, budget):
    scope = {"user_id": user_id, "workspace_id": workspace_id}
    if isinstance(request, ReturnQuestion):
        comparison = budget.reviewed_query(compare_approved_returns,
            **scope, order_month=request.order_month, cities=request.cities or None, category_slug=request.category_slug,
        )
        return Investigation(
            "answered", f"Approved return timing for {request.order_month:%B %Y}", snapshot=snapshot,
            return_comparison=comparison,
        )

    scope.update(event_on=request.event_on, document_id=request.document_id)
    try:
        with budget.step("Prepare policy search"):
            embedding = broker.embed_policy_question(question, **scope)
    except ProviderError:
        embedding = None
    namespace, vector = embedding or (None, None)
    evidence = budget.read(search_documents, **scope, question=question, namespace=namespace, vector=vector)
    if evidence.citations:
        message = "Relevant policy passages"
    elif evidence.conflicts:
        message = "Overlapping policy versions need review"
    else:
        message = "No policy passages matched the question and date"
    return Investigation("answered", message, snapshot=snapshot, policy_search=evidence)


def _metric_answer(dataset: Dataset, request: MetricRequest, snapshot: datetime, budget, *, explain=False) -> Investigation:
    report = budget.reviewed_query(compare_city_net_sales,
        workspace_id=dataset.workspace_id, prior_month=request.prior_month, current_month=request.current_month,
        snapshot=snapshot, category_slug=request.category, city=request.city,
    )
    rows = report.rows
    message = "No completed orders match the selected months and filters."
    if rows:
        message = "Net sales for the selected calendar months."
        if not request.city and request.rank == "largest_decline":
            rows = report.ranked_declines()
            message = "Cities with the largest net sales declines." if rows else "No cities had a net sales decline."
        if not request.city and request.rank == "largest_growth":
            rows = tuple(sorted((row for row in rows if row.change > 0), key=lambda row: (-row.change, row.city))[:3])
            message = "Cities with the largest net sales increases." if rows else "No cities had a net sales increase."
        if not request.city and request.rank == "highest_net_sales":
            rows = tuple(sorted(rows, key=lambda row: (-row.current_net_sales, row.city))[:3])
            first = rows[0]
            message = f"{first.city} had the highest net sales in {report.current_month:%B %Y} at {inr(first.current_net_sales)}."
        elif rows and (len(rows) == 1 or request.rank in {"largest_decline", "largest_growth"}):
            first = rows[0]
            periods = f"from {report.prior_month:%B %Y} to {report.current_month:%B %Y}"
            if first.change:
                direction = "rose" if first.change > 0 else "fell"
                message = f"{first.city} net sales {direction} by {inr(abs(first.change))} {periods}."
            else:
                message = f"{first.city} net sales held at {inr(first.current_net_sales)} {periods}."
    columns = (
        "City", f"{report.prior_month:%b %Y} net sales (INR)", f"{report.current_month:%b %Y} net sales (INR)",
        "Change (INR)", "Change (%)",
    )
    displayed = rows[:ROW_LIMIT]
    context = SalesContext(request, tuple(row.city for row in displayed), snapshot)
    answer = Investigation(
        "answered", message, columns,
        tuple((row.city, row.prior_net_sales, row.current_net_sales, row.change, row.change_percent) for row in displayed),
        truncated=len(rows) > ROW_LIMIT, snapshot=snapshot, metric=NET_SALES, sales_context=context,
    )
    if not explain or not displayed:
        return answer
    with budget.step("Reconcile sales, discounts and refunds"):
        answer = replace(answer, sales_change=reconcile_sales(displayed))
    try:
        alerts = budget.reviewed_query(
            count_stock_alerts, workspace_id=dataset.workspace_id, prior_month=request.prior_month,
            current_month=request.current_month, snapshot=snapshot, category_slug=request.category, cities=context.cities,
        )
    except InvestigationLimit as limit:
        return replace(answer, limitation=str(limit), failure_category="inventory_limit")
    except DatabaseError:
        return replace(answer, limitation="Inventory evidence is temporarily unavailable.", failure_category="inventory_unavailable")
    return replace(answer, stock_alerts=alerts)


def _checked_findings(result: QueryResult, claims: tuple[NumericClaim, ...]) -> tuple[str, ...]:
    findings = []
    for claim in claims:
        if claim.row >= len(result.rows) or claim.column not in result.columns:
            return ()
        actual = result.rows[claim.row][result.columns.index(claim.column)]
        if type(actual) not in {int, Decimal, float}:
            return ()
        measured = Decimal(str(actual))
        if not measured.is_finite() or measured != claim.value:
            return ()
        label = claim.column.replace("_", " ").capitalize()
        findings.append(f"Row {claim.row + 1}, {label}: {actual}.")
    return tuple(dict.fromkeys(findings))


def _explore(*, user_id, workspace_id, question, snapshot, broker, budget, catalog_search, city_bounds=None, dataset=None):
    try:
        context = budget.read(
            catalog_search, user_id=user_id, workspace_id=workspace_id, question=question, executable_only=True,
        )
        _require_analyst(user_id, workspace_id)
        embedding = None
        if not city_bounds:
            try:
                with budget.step("Prepare catalog search"):
                    embedding = broker.embed_question(question)
            except ProviderError:
                pass
        if embedding is not None:
            namespace, vector = embedding
            context = budget.read(catalog_search,
                user_id=user_id, workspace_id=workspace_id, question=question, namespace=namespace, query_vector=vector,
                executable_only=True,
            )
    except (StaleCatalog, DatabaseError):
        return Investigation(
            "unavailable", "The reporting catalog is unavailable. Try the manual Net Sales report.",
            snapshot=snapshot, failure_category="catalog_unavailable",
        )

    mode = context.catalog.mode
    evidence = {"snapshot": snapshot, "retrieval_mode": mode, "schema_source_ids": tuple(entry.key for entry in context.catalog.entries)}
    if not context.catalog.entries or context.catalog.clarifications:
        return Investigation("clarification", "Which sales measure, filters, and time range should I use?", **evidence)

    allowed = frozenset(entry.key for entry in context.catalog.entries if entry.reporting_name)
    allow_join = any(join.executable for join in context.catalog.joins)
    if city_bounds:
        allowed = allowed.intersection({"order_lines"})
        allow_join = False
        if not allowed:
            return Investigation("unavailable", "Order lines are unavailable.", failure_category="catalog_unavailable", **evidence)
    live = getattr(broker, "has_live_generation", False)
    try:
        if city_bounds:
            task = city_task(city_bounds)
        elif live:
            task = budget.read(resolve_sql_task, question=question, dataset=dataset)
        else:
            task = SqlTask(allowed, {}, (), (), None)
    except ClarificationNeeded as exc:
        return Investigation("clarification", str(exc), **evidence)
    except DatabaseError:
        return Investigation("unavailable", "Reporting filters are unavailable.", failure_category="catalog_unavailable", **evidence)
    if not task.sources <= allowed or (len(task.sources) > 1 and not allow_join and live):
        return Investigation("clarification", "The current catalog cannot verify the required views or join.", **evidence)
    allowed = task.sources
    evidence["schema_source_ids"] = tuple(sorted(allowed))
    allow_join = allow_join and len(allowed) > 1
    diagnostic = None
    for attempt in range(2):
        fallback = False
        budget.remaining()
        _require_analyst(user_id, workspace_id)
        try:
            with budget.step("Correct SQL plan" if attempt else "Plan the query"):
                reply = broker.generate(generation_request(question, snapshot, context, diagnostic, task))
                if live:
                    plan = checked_sql(reply.content, task, allowed=allowed, allow_join=allow_join)
                else:
                    plan = decode_plan(reply.content)
        except CorrectableQuery:
            if attempt:
                break
            diagnostic = "Use the exact measure, views, named WHERE predicates and grouping supplied. Return raw SQL only."
            continue
        except InvalidQuery:
            return Investigation("rejected", "The query falls outside the approved reporting policy.", failure_category="sql_rejected", **evidence)
        except ProviderUnavailable as exc:
            plan = reviewed_fallback(context, task)
            if plan is None:
                message = "Free AI is temporarily unavailable. Use a reviewed report or try again later."
                if not getattr(exc, "configured", True):
                    message = "This question needs an AI provider. Try listing cities or opening the Net Sales report."
                return Investigation(
                    "unavailable", message,
                    reset_at=getattr(exc, "reset_at", None), failure_category="provider_unavailable", **evidence,
                )
            fallback = True
            evidence.update(reset_at=getattr(exc, "reset_at", None),
                            source_note="AI was unavailable. A matching reviewed catalog query produced these results.")
        except (ProviderOutputError, InvalidPlan):
            if attempt == 0:
                diagnostic = "Return only a complete PostgreSQL SELECT. No Markdown, JSON, comments or explanations."
                continue
            plan = reviewed_fallback(context, task)
            if plan is None:
                return Investigation(
                    "rejected", "The AI did not return a complete query after one correction. Try a simpler question.",
                    failure_category="plan_rejected", **evidence,
                )
            fallback = True
            evidence["source_note"] = "AI did not return complete SQL. A matching reviewed catalog query produced these results."
        except ProviderError:
            return Investigation(
                "rejected", "I couldn't verify the query plan. Rephrase the question or use the manual report.",
                failure_category="plan_rejected", **evidence,
            )

        if plan.sql is None:
            return Investigation("clarification", "Which reporting measure and time range should I use?", **evidence)
        parameters = city_bounds or plan.parameters
        _require_analyst(user_id, workspace_id)
        try:
            with budget.step("Validate and execute reporting SQL") as step:
                result = execute_exploratory_query(
                    workspace_id=workspace_id, query=plan.sql, parameters=parameters,
                    allowed_relations=allowed, allow_join=allow_join, snapshot=snapshot,
                    timeout_seconds=budget.begin_query(),
                )
                step["database"] = result.database
                step["tables"] = sorted(set(re.findall(r"reporting\.\w+", result.sql_template or "")))
        except (AnalyticsRepairable, CorrectableQuery):
            if attempt == 0 and not fallback:
                diagnostic = "Use the approved column names and ensure every selected column is grouped or aggregated."
                continue
            break
        except InvalidQuery:
            return Investigation("rejected", "The query falls outside the approved reporting policy.", failure_category="sql_rejected", **evidence)
        except AnalyticsTimeout:
            return Investigation("unavailable", "The query timed out. Try narrowing the dates or filters.", failure_category="sql_timeout", **evidence)
        except AnalyticsUnavailable:
            return Investigation("unavailable", "The restricted reporting connection is unavailable.", failure_category="sql_unavailable", **evidence)
        _require_analyst(user_id, workspace_id)
        return Investigation(
            "answered", "Query results" if result.rows else "No rows matched this question.",
            result.columns, result.rows, result.truncated, findings=_checked_findings(result, plan.claims),
            generated_sql=None if fallback else plan.sql, reviewed_sql=plan.sql if fallback else None,
            query_parameters=json.dumps(parameters, default=str, indent=2, ensure_ascii=False) if parameters else None,
            sql_template=result.sql_template, query_duration_ms=result.duration_ms, **evidence,
        )
    return Investigation("rejected", "The query still needs correction. Try a simpler question.", failure_category="sql_correction_failed", **evidence)


def _matches_city_periods(sql, months):
    """Check the already validated SELECT even when different months return the same cities."""
    tree = parse_one(sql, dialect="postgres")
    where = tree.args.get("where")
    if not where or tree.find(exp.With, exp.Subquery, exp.Group, exp.Having) or not tree.args.get("distinct"):
        return False
    projection = tree.selects[0].unalias() if len(tree.selects) == 1 else None
    if not isinstance(projection, exp.Column) or projection.name != "city":
        return False
    predicate = where.this.unnest()
    for column in predicate.find_all(exp.Column):
        column.set("table", None)
    ranges = list(predicate.flatten()) if isinstance(predicate, exp.Or) else [predicate]
    expected = {f"placed_at >= :start_{i} AND placed_at < :end_{i}" for i in range(1, len(months) + 1)}
    return {part.sql() for part in ranges} == expected


def _verify_city_list(report, months, *, broker, budget, **scope):
    """Cross-check the proposed city list against the order-level report."""
    if not months or report.truncated or not getattr(broker, "has_live_generation", False):
        return report
    if budget.queries >= MAX_ANALYTICS_QUERIES:
        return report
    bounds = {}
    for index, month in enumerate(months, 1):
        bounds[f"start_{index}"], bounds[f"end_{index}"] = month_bounds(month)
    try:
        proposal = _explore(**scope, snapshot=report.snapshot, city_bounds=bounds, broker=broker, budget=budget)
    except InvestigationLimit:
        return replace(report, limitation="The AI check ran out of time. Showing the reviewed order counts.")

    verified = (
        proposal.status == "answered" and not proposal.truncated and len(proposal.columns) == 1
        and _matches_city_periods(proposal.generated_sql, months)
        and proposal.rows == tuple((row[0],) for row in report.rows)
    )
    if verified:
        note = "The AI city list matches the order records. Monthly counts come from the reviewed report."
    elif proposal.status == "answered":
        note = "The AI query or result did not match the requested months and order records. Showing the reviewed report."
    else:
        note = "The AI could not provide a query. Showing the reviewed report."
    return replace(
        report, source_note=f"{report.source_note} {note}",
        generated_sql=proposal.generated_sql if verified else None,
        query_parameters=proposal.query_parameters if verified else None,
        sql_template=proposal.sql_template if verified else None, query_duration_ms=proposal.query_duration_ms,
        schema_source_ids=proposal.schema_source_ids, retrieval_mode=proposal.retrieval_mode,
        failure_category=proposal.failure_category, reset_at=proposal.reset_at,
    )


def investigate(
    *, user_id: int, workspace_id: int, question: str, broker: Broker, ranking: str = "",
    previous: SalesContext | None = None, filters: MetricRequest | None = None, budget: InvestigationBudget | None = None,
    explain_filters: bool = False, catalog_search=None,
) -> Investigation:
    budget = budget or InvestigationBudget()
    with budget.step("Check workspace access"):
        _require_analyst(user_id, workspace_id)
    if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION_LENGTH or "\x00" in question:
        return Investigation("rejected", f"Enter a question of up to {MAX_QUESTION_LENGTH} characters.", failure_category="invalid_question")
    question = question.strip()
    if not filters and _GREETING.fullmatch(question):
        return Investigation("clarification", "Try “List all the cities” or ask about net sales.")
    questions = [question] if filters else re.split(r"[,;]?\s+(?:and\s+)?then\s+", question, flags=re.I)
    if len(questions) > MAX_ANALYTICS_QUERIES:
        return Investigation("clarification", "Choose up to four analysis steps at a time.")
    if any(_RECORD_CHANGE.search(part) for part in questions):
        return Investigation("rejected", "Ask is read-only. Phrase your question as a request to inspect existing records.",
                             failure_category="read_only")
    prior_outputs = []
    try:
        for index, part in enumerate(questions):
            result = _run_investigation(
                user_id, workspace_id, part, broker, ranking if index == 0 else "", previous, filters,
                budget, explain_filters, catalog_search or search_catalog,
            )
            if result.status != "answered" or index == len(questions) - 1:
                break
            if result.policy_search or result.return_comparison:
                result = replace(result, limitation="Run the remaining questions separately after a policy check.")
                break
            prior_outputs.append(result)
            previous = result.sales_context or previous
    except InvestigationLimit as limit:
        result = Investigation("unavailable", str(limit), failure_category="investigation_limit")
    with budget.step("Verify result access"):
        _require_analyst(user_id, workspace_id)
    return replace(result, prior_outputs=tuple(prior_outputs))


def _sales_and_returns(text, dataset, snapshot, ranking, user_id, budget):
    """Use a sales ranking as the city scope for a dependent return check."""
    if not all(term in text for term in ("cities", "sales", "approved", "return", "late")):
        return None
    parts = re.split(r"(?:,?\s+and\s+|[?;]\s*)(?=[^?;]*approved[^?;]*return)", text, maxsplit=1)
    if len(parts) != 2 or "sales" not in parts[0] or "late" not in parts[1]:
        return None
    metric = budget.read(resolve_metric, question=parts[0], ranking=ranking, dataset=dataset)
    if not metric:
        return None
    sales = _metric_answer(dataset, metric, snapshot, budget)
    if not sales.rows:
        return sales
    followup = budget.read(
        resolve_policy, question=parts[1] + " in those cities", dataset=dataset,
        previous=sales.sales_context, default_date=snapshot.date(),
    )
    if not isinstance(followup, ReturnQuestion):
        raise ClarificationNeeded("Which approved returns should I check for the ranked cities?")
    report = budget.reviewed_query(
        compare_approved_returns, user_id=user_id, workspace_id=dataset.workspace_id,
        order_month=followup.order_month, cities=followup.cities, category_slug=followup.category_slug,
    )
    return replace(sales, return_comparison=report)


def _run_investigation(user_id, workspace_id, question, broker, ranking, previous, filters, budget, explain_filters, catalog_search):
    dataset = budget.read(Dataset.objects.filter(workspace_id=workspace_id).first)
    snapshot = dataset.snapshot.astimezone(REPORT_TIME_ZONE) if dataset else None
    if previous and previous.snapshot != snapshot:
        previous = None
    try:
        if not filters and dataset:
            text = question.casefold().strip(" .?!")
            text = " ".join(text.split())
            if total := _ORDER_TOTAL.fullmatch(text):
                status = "cancelled" if total[1] == "canceled" else total[1]
                rows = budget.reviewed_query(
                    _order_counts, workspace_id=workspace_id, snapshot=snapshot, total=True, status=status,
                )
                label = f"{status.title()} orders" if status else "Orders"
                return Investigation(
                    "answered", "Order count", (label,), rows, snapshot=snapshot,
                    source_note="Each order is counted once through the dataset snapshot.",
                )
            if _ORDER_COUNTS.fullmatch(text):
                yearly = "year" in text
                rows = budget.reviewed_query(_order_counts, workspace_id=workspace_id, snapshot=snapshot, yearly=yearly)
                return Investigation(
                    "answered", "Order volume by city and year" if yearly else "Order volume by city",
                    ("City", "Year", "Orders") if yearly else ("City", "Orders"), rows[:ROW_LIMIT],
                    truncated=len(rows) > ROW_LIMIT, snapshot=snapshot,
                    source_note=(
                        "All order statuses through the snapshot, grouped by shipping city and calendar year "
                        "of placement in Asia/Kolkata." if yearly else
                        "All order statuses, grouped by shipping city through the data snapshot."
                    ),
                )
            combined = _sales_and_returns(text, dataset, snapshot, ranking, user_id, budget)
            if combined is not None:
                return combined
        if not filters:
            policy = budget.read(
                resolve_policy, question=question, dataset=dataset, previous=previous,
                default_date=snapshot.date() if snapshot else localdate(timezone=REPORT_TIME_ZONE),
            )
            if isinstance(policy, (PolicyQuestion, ReturnQuestion)):
                return _policy_answer(
                    user_id=user_id, workspace_id=workspace_id, question=question, request=policy,
                    snapshot=snapshot, broker=broker, budget=budget,
                )
        if dataset is None:
            return Investigation("unavailable", "This workspace has no reporting dataset yet.", failure_category="no_dataset")
        city_list = _CITY_LIST.fullmatch(question) if not filters else None
        if city_list and (months := city_list_months(city_list["period"], snapshot)) is not None:
            rows = budget.reviewed_query(_shipping_cities, workspace_id=workspace_id, snapshot=snapshot, months=months)
            columns = ("City", *(f"{month:%b %Y} orders" for month in months))
            note = "Distinct shipping cities from orders in this workspace through the data snapshot."
            if months:
                note = (
                    "Cities with orders in any selected month. Counts include all order statuses "
                    "by placement date in Asia/Kolkata through the snapshot."
                )
            report = Investigation(
                "answered", "Shipping cities" if rows else "No shipping cities matched this request.",
                columns, rows[:ROW_LIMIT], truncated=len(rows) > ROW_LIMIT, snapshot=snapshot, source_note=note,
            )
            return _verify_city_list(
                report, months, broker=broker, budget=budget, user_id=user_id, workspace_id=workspace_id,
                question=question, catalog_search=catalog_search,
            )
        prior_request = previous.request if previous else None
        explain = explain_filters if filters else wants_sales_explanation(question, prior_request)
        metric = filters
        if not metric and not explain:
            metric = budget.read(resolve_metric, question=question, ranking=ranking, dataset=dataset)
        if not metric:
            metric = budget.read(resolve_sales_followup, question=question, dataset=dataset, previous=prior_request, explain=explain)
        if metric is not None:
            return _metric_answer(dataset, metric, snapshot, budget, explain=explain)
    except ClarificationNeeded as exc:
        return Investigation("clarification", str(exc), snapshot=snapshot, choices=exc.choices)
    except DatabaseError:
        return Investigation("unavailable", "The requested evidence is temporarily unavailable.", snapshot=snapshot, failure_category="evidence_unavailable")
    return _explore(
        user_id=user_id, workspace_id=workspace_id, question=question, snapshot=snapshot,
        broker=broker, budget=budget, catalog_search=catalog_search, dataset=dataset,
    )
