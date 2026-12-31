from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.utils import timezone

from apps.accounts.models import Membership
from apps.accounts.permissions import Capability
from apps.assistant.providers import CLOUDFLARE_GENERATION_MODEL, GROQ_GENERATION_MODEL
from apps.assistant.run_models import InvestigationRun, RunTrace
from apps.assistant.runs import RunUnavailable, get_run, list_runs, record_run, save_run
from apps.assistant.runtime import Attempt
from apps.assistant.workflow import Investigation
from apps.knowledge.evaluation import ReturnPolicyComparison
from apps.knowledge.models import PolicyChunk, PolicyDocument
from apps.knowledge.retrieval import citation_for_chunk


def sample_run(user, workspace, **kwargs):
    return record_run(
        user_id=user.pk, workspace_id=workspace.pk, question="Private request for a checked total",
        result=Investigation("answered", "Checked total", columns=("total",), rows=((Decimal("-7.25"),),)), **kwargs,
    )


def test_saved_snapshot_is_shared_without_prompt_and_technical_trace(demo):
    _, analyst, viewer, first, second = demo
    run = sample_run(analyst, first)
    assert list(list_runs(user_id=analyst.pk, workspace_id=first.pk)) == [run]
    with pytest.raises(RunUnavailable):
        get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk)
    saved = save_run(user_id=analyst.pk, workspace_id=first.pk, run_id=run.pk)
    assert save_run(user_id=analyst.pk, workspace_id=first.pk, run_id=run.pk).saved_at == saved.saved_at
    snapshot = get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk)
    assert snapshot.result["rows"] == [["-7.25"]]
    assert snapshot.result["decimal_columns"] == [0]
    assert snapshot.run.question == ""
    assert not snapshot.trace and not snapshot.can_inspect and not snapshot.can_save
    assert list(list_runs(user_id=viewer.pk, workspace_id=first.pk, saved=True)) == [saved]
    assert not list_runs(user_id=viewer.pk, workspace_id=first.pk, saved=True, search="private request").exists()
    with pytest.raises(RunUnavailable):
        get_run(user_id=analyst.pk, workspace_id=second.pk, run_id=run.pk)
    with pytest.raises(PermissionDenied):
        get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk, capability=Capability.INSPECT_SQL)
    Membership.objects.filter(user=viewer, workspace=first).delete()
    with pytest.raises(PermissionDenied):
        get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk)


def test_trace_keeps_checked_shape_and_known_usage_without_raw_values(demo):
    _, analyst, _, first, _ = demo
    run = sample_run(analyst, first, duration_ms=42, trace={
        "sql": 'SELECT 8675309 AS customer_reference FROM reporting.order_lines WHERE order_lines.city = %(secret_city)s LIMIT 201 /* secret password */',
        "schema_source_ids": ["order_lines", "secret schema"], "sql_executions": 1, "query_duration_ms": 17,
        "diagnostics": "sensitive database diagnostic", "failure_category": "unreviewed diagnostic",
    }, attempts=(
        Attempt("cloudflare", CLOUDFLARE_GENERATION_MODEL, "rate limited"),
        Attempt("groq", GROQ_GENERATION_MODEL, "completed", 37, 14),
    ))
    snapshot = get_run(user_id=analyst.pk, workspace_id=first.pk, run_id=run.pk)
    assert snapshot.trace["duration_ms"] == 42 and snapshot.trace["row_count"] == 1
    assert snapshot.trace["query_duration_ms"] == 17 and snapshot.trace["sql_executions"] == 1
    assert snapshot.trace["schema_source_ids"] == ["order_lines"]
    assert snapshot.trace["fallback_reason"] == "rate limited"
    assert snapshot.trace["failure_category"] is None
    assert snapshot.trace["attempts"][-1]["input_tokens"] == 37
    assert snapshot.result["provider"] == {"provider": "groq", "model": GROQ_GENERATION_MODEL}
    assert "reporting.order_lines" in snapshot.trace["sql"]
    for sensitive in ("8675309", "customer_reference", "secret_city", "secret password", "sensitive database diagnostic"):
        assert sensitive not in str(snapshot.trace)


def test_policy_evidence_is_rechecked_and_stale_aggregate_is_withheld(demo):
    admin, analyst, viewer, first, _ = demo
    document = PolicyDocument.objects.create(
        workspace=first, document_id="POL-123", version=1, title="Returns", area="returns",
        effective_from=date(2025, 1, 1),
    )
    chunk = PolicyChunk.objects.create(
        document=document, position=0, section="2", text="Five business days", content_hash="a" * 64,
    )
    report = ReturnPolicyComparison(date(2025, 1, 1), ("Mumbai",), None, timezone.now(), 1, 2, {}, (citation_for_chunk(chunk),))
    run = record_run(
        user_id=analyst.pk, workspace_id=first.pk, question="Check approved returns",
        result=Investigation("answered", "Approved return timing", return_comparison=report),
    )
    save_run(user_id=analyst.pk, workspace_id=first.pk, run_id=run.pk)
    assert get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk).result["return_comparison"]["eligible"] == 3
    document.visibility = PolicyDocument.Visibility.ADMIN
    document.save(update_fields=("visibility",))
    assert not list_runs(user_id=viewer.pk, workspace_id=first.pk, saved=True).exists()
    with pytest.raises(RunUnavailable):
        get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk)
    assert get_run(user_id=admin.pk, workspace_id=first.pk, run_id=run.pk).citations[0].text == "Five business days"
    document.visibility = PolicyDocument.Visibility.WORKSPACE
    document.save(update_fields=("visibility",))
    PolicyChunk.objects.filter(pk=chunk.pk).update(revision=2, content_hash="b" * 64, text="Ten business days")
    changed = get_run(user_id=viewer.pk, workspace_id=first.pk, run_id=run.pk)
    assert changed.missing_citations == 1 and not changed.citations
    assert changed.result["return_comparison"] is None and changed.run.result["return_comparison"] is None
    assert InvestigationRun.objects.get(pk=run.pk).result["return_comparison"]["eligible"] == 3


def test_expired_history_and_trace_are_hidden_before_batch_pruning(demo):
    _, analyst, _, first, _ = demo
    unsaved = sample_run(analyst, first)
    saved = sample_run(analyst, first)
    save_run(user_id=analyst.pk, workspace_id=first.pk, run_id=saved.pk)
    InvestigationRun.objects.filter(pk__in=(unsaved.pk, saved.pk)).update(created_at=timezone.now() - timedelta(days=31))
    assert list(list_runs(user_id=analyst.pk, workspace_id=first.pk)) == [saved]
    with pytest.raises(RunUnavailable):
        get_run(user_id=analyst.pk, workspace_id=first.pk, run_id=unsaved.pk)
    assert get_run(user_id=analyst.pk, workspace_id=first.pk, run_id=saved.pk).trace == {}
    output = StringIO()
    call_command("prune_investigations", stdout=output)
    assert "Removed 1 expired unsaved runs and 1 additional expired traces." in output.getvalue()
    assert not InvestigationRun.objects.filter(pk=unsaved.pk).exists()
    assert InvestigationRun.objects.filter(pk=saved.pk, saved_at__isnull=False).exists()
    assert not RunTrace.objects.filter(run_id__in=(unsaved.pk, saved.pk)).exists()
