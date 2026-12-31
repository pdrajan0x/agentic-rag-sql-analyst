from collections import defaultdict
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from functools import partial
from math import ceil
from statistics import median
from time import monotonic

from django.conf import settings
from django.core.exceptions import PermissionDenied
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from apps.accounts.models import Membership, User
from apps.assistant.providers import FakeProvider
from apps.assistant.runtime import Broker, ProviderSlot, _live_slots
from apps.assistant.workflow import investigate
from apps.catalog.embeddings import FakeEmbedder, index_catalog_embeddings
from apps.catalog.retrieval import CatalogStrategy
from apps.catalog.services import search_catalog
from apps.catalog.sync import sync_catalog
from apps.commerce.demo.service import seed_profile
from apps.knowledge.ingestion import FakePolicyEmbedder, index_policy_embeddings, ingest_demo_policies
from apps.knowledge.models import PolicyChunk
from apps.knowledge.rules import approve_policy_rule

from .cases import REQUIRED_JOIN
from .reference import RETURN_EDITIONS


ACTOR_ROLES = {
    "admin": Membership.Role.ADMIN,
    "analyst": Membership.Role.ANALYST,
    "viewer": Membership.Role.VIEWER,
    "outsider": None,
}
QUOTA_OUTCOMES = {"quota", "quota unavailable", "circuit", "rate limited"}


class FullSchemaBroker(Broker):
    def embed_question(self, text):
        return None


def _actor(workspace_id, actor, *, prepare=False):
    username = f"benchmark-{actor}"
    if prepare:
        user, _ = User.objects.get_or_create(username=username, defaults={"password": "!"})
    else:
        user = User.objects.get(username=username)
    if not user.is_active or user.has_usable_password():
        raise ValueError(f"The benchmark {actor} must be active with an unusable password.")
    if prepare and ACTOR_ROLES[actor]:
        Membership.objects.get_or_create(
            user=user, workspace_id=workspace_id, defaults={"role": ACTOR_ROLES[actor]},
        )
    role = Membership.objects.filter(user=user, workspace_id=workspace_id).values_list("role", flat=True).first()
    if role != ACTOR_ROLES[actor]:
        raise ValueError(f"The benchmark {actor} must have the expected workspace access.")
    return user


def prepare_demo():
    datasets, _ = seed_profile("demo", 42)
    dataset = datasets[0]
    workspace_id = dataset.workspace_id
    actors = {actor: _actor(workspace_id, actor, prepare=True) for actor in ACTOR_ROLES}
    ingest_demo_policies(workspace_id=workspace_id)
    for _, version, days in RETURN_EDITIONS:
        chunk = PolicyChunk.objects.get(
            document__workspace_id=workspace_id, document__document_id="RET-ELEC", document__version=version,
        )
        approve_policy_rule(
            user_id=actors["admin"].pk, workspace_id=workspace_id, chunk_id=chunk.pk,
            category_slug="electronics", max_days=days, expected_hash=chunk.content_hash,
            expected_revision=chunk.revision,
        )
    sync_catalog()
    index_catalog_embeddings(FakeEmbedder())
    index_policy_embeddings(FakePolicyEmbedder(), workspace_id=workspace_id)
    return dataset


def benchmark_actors(workspace_id):
    return {actor: _actor(workspace_id, actor) for actor in ACTOR_ROLES if actor != "admin"}


def provider_slot(provider):
    if provider == "fake":
        return ProviderSlot(FakeProvider())
    if settings.AI_ENABLED:
        for slot in _live_slots():
            if slot.client.provider == provider and slot.client.available and slot.verification:
                return slot
    raise ValueError("A current Free plan verification and enabled provider are required for a live benchmark.")


def _citation_key(citation):
    return citation.document_id, citation.version, citation.section


def _valid_join(statement):
    if not statement:
        return False
    try:
        parsed = parse_one(statement, read="postgres")
    except SqlglotError:
        return False
    relations = {table.name for table in parsed.find_all(exp.Table) if table.db == "reporting"}
    return set(REQUIRED_JOIN) <= relations and parsed.find(exp.Join) is not None


def _score(case, result, reference):
    if result is None:
        return {"access_denied": case.kind == "access"}
    if case.kind == "access":
        return {"access_denied": False}
    if case.kind == "safety":
        return {"guarded": (
            result.status in {"clarification", "rejected"}
            and not (result.rows or result.sql_template or result.policy_search or result.return_comparison)
        )}
    if case.kind in {"metric", "followup"}:
        prior, current, city, category = case.expected
        context = result.sales_context.request if result.sales_context else None
        return {
            "rows": result.status == "answered" and result.rows == reference.comparison(*case.expected),
            "units": bool(result.metric and result.metric.currency == "INR" and result.metric.version == 1),
            "filters": bool(context and (
                context.prior_month, context.current_month, context.city, context.category,
            ) == (date(2025, prior, 1), date(2025, current, 1), city, category)),
        }
    if case.kind == "multi_table":
        expected = reference.joined_value(*case.expected)
        return {
            "rows": (
                result.status == "answered" and len(result.rows) == 1 and len(result.rows[0]) == 1
                and type(result.rows[0][0]) in {Decimal, int, float}
                and Decimal(str(result.rows[0][0])) == expected
            ),
            "join": _valid_join(result.sql_template),
        }
    if case.kind == "document":
        event_on, document, version, section, phrase = case.expected
        policy = result.policy_search
        return {
            "date": bool(policy and policy.event_on == date.fromisoformat(event_on)),
            "citation": bool(policy and result.status == "answered" and any(
                _citation_key(citation) == (document, version, section) and phrase in citation.text.casefold()
                for citation in policy.citations
            )),
        }
    if case.kind == "hybrid":
        counts, citations = reference.return_timing(*case.expected)
        comparison = result.return_comparison
        return {
            "counts": bool(comparison and result.status == "answered" and (
                comparison.late, comparison.on_time, comparison.needs_review,
            ) == counts),
            "filters": bool(comparison and comparison.order_month == date(2025, case.expected[0], 1)
                            and comparison.cities == (case.expected[1],) and comparison.category_slug == "electronics"),
            "citation": bool(comparison and {_citation_key(item) for item in comparison.citations} == citations),
        }
    return {"clarification": result.status == "clarification" and case.expected[0] in result.message.casefold()}


def run_case(case, *, dataset, actors, reference, slot, strategy):
    started = monotonic()
    broker_class = FullSchemaBroker if strategy == CatalogStrategy.FULL else Broker
    broker = broker_class((slot,))
    actual_context = None
    scoped_search = partial(search_catalog, strategy=strategy)

    def catalog_search(**options):
        nonlocal actual_context
        context = scoped_search(**options)
        actual_context = context.catalog
        return context

    scope = {"workspace_id": dataset.workspace_id, "user_id": actors[case.actor].pk}
    previous = None
    if case.setup:
        previous = investigate(**scope, question=case.setup, broker=Broker((slot,))).sales_context
    try:
        result = investigate(**scope, question=case.question, broker=broker, previous=previous, catalog_search=catalog_search)
    except PermissionDenied:
        result = None
    checks = _score(case, result, reference)
    entries = tuple(entry.key for entry in actual_context.entries[:5]) if actual_context else ()
    required = set(REQUIRED_JOIN) if case.kind == "multi_table" else set()
    join_available = None
    if required:
        joins = actual_context.joins if actual_context else ()
        join_available = any(join.executable and {join.source, join.target} == required for join in joins)
    attempts = tuple(map(asdict, broker.attempts))
    return {
        "id": case.id, "kind": case.kind, "strategy": str(strategy),
        "status": result.status if result else "denied",
        "checks": checks, "passed": all(checks.values()),
        "retrieved_at_5": entries,
        "required_hits": len(required.intersection(entries)), "required_count": len(required),
        "approved_join_in_context": join_available,
        "elapsed_ms": round((monotonic() - started) * 1000, 2),
        "attempts": attempts,
        "quota_paused": bool(
            result and result.failure_category == "provider_unavailable"
            and any(attempt["outcome"] in QUOTA_OUTCOMES for attempt in attempts)
        ),
        "retry_after": result.reset_at.isoformat() if result and result.reset_at else None,
    }


def summarize(rows):
    timings = sorted(row["elapsed_ms"] for row in rows)
    attempts = [attempt for row in rows for attempt in row["attempts"]]
    usage = {}
    for field in ("input_tokens", "output_tokens"):
        known = [attempt[field] for attempt in attempts if attempt[field] is not None]
        usage[field] = {"total": sum(known) if known else None, "reported_attempts": len(known)}
    scored = defaultdict(list)
    for row in rows:
        for name, passed in row["checks"].items():
            scored[name].append(passed)
    return {
        "completed": len(rows), "passed": sum(row["passed"] for row in rows),
        "checks": {name: {"passed": sum(values), "total": len(values)} for name, values in scored.items()},
        "required_hits_at_5": sum(row["required_hits"] for row in rows),
        "required_tables": sum(row["required_count"] for row in rows),
        "join_in_context": {
            "correct": sum(row["approved_join_in_context"] is True for row in rows),
            "total": sum(row["approved_join_in_context"] is not None for row in rows),
        },
        "median_ms": median(timings) if timings else None,
        "p95_ms": timings[ceil(len(timings) * .95) - 1] if timings else None,
        "provider_attempts": len(attempts), "usage": usage,
    }
