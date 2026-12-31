import csv
from decimal import Decimal
from io import StringIO

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Membership
from apps.analytics.metrics import NET_SALES
from apps.assistant.models import InvestigationRun, QuotaAccount, QuotaReservation
from apps.assistant.runs import record_run
from apps.assistant.workflow import Investigation
from apps.commerce.demo.service import seed_profile
from apps.workspace import report_views


def run_url(name, run):
    return reverse(f"workspace:run_{name}", kwargs={"run_id": run.pk})


@pytest.fixture
def completed(demo):
    _, owner, _, first, _ = demo
    return record_run(
        user_id=owner.pk, workspace_id=first.pk, question="Private discussion about forecasts",
        result=Investigation(
            "answered", "Approved order totals", columns=("=Heading", "Revenue"),
            rows=(("  =untrusted text", Decimal("-42.50")), ("Ordinary text", Decimal("19.25"))),
            snapshot=timezone.now(), metric=NET_SALES,
        ),
        duration_ms=21, trace={"sql": "SELECT city FROM reporting.order_lines", "sql_executions": 1},
    )


def test_save_is_post_csrf_protected_and_idempotent(demo, completed):
    _, owner, _, _, _ = demo
    client = Client(enforce_csrf_checks=True)
    client.force_login(owner)
    save, detail = run_url("save", completed), run_url("detail", completed)
    assert client.get(save).status_code == 405
    assert client.post(save).status_code == 403
    assert client.get(detail).status_code == 200
    token = client.cookies["csrftoken"].value
    response = client.post(save, {"csrfmiddlewaretoken": token})
    assert response.status_code == 302 and response.url == detail
    completed.refresh_from_db()
    saved_at = completed.saved_at
    assert saved_at is not None
    response = client.post(save, {"csrfmiddlewaretoken": token}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200 and response["HX-Redirect"] == detail
    completed.refresh_from_db()
    assert completed.saved_at == saved_at


def test_history_search_date_and_status(demo, client, completed):
    admin, owner, _, first, _ = demo
    failure = record_run(
        user_id=owner.pk, workspace_id=first.pk, question="Which plan?",
        result=Investigation("clarification", "Choose a comparison."),
    )
    client.force_login(owner)
    url = reverse("workspace:run_history")
    response = client.get(url, {"q": "forecasts", "status": "answered"})
    assert completed.question.encode() in response.content and failure.question.encode() not in response.content
    assert b"no-store" in response["Cache-Control"].encode()
    response = client.get(url, {"start": "2099-01-01"})
    assert completed.question.encode() not in response.content
    client.force_login(admin)
    assert completed.question.encode() not in client.get(url).content
    assert client.get(run_url("detail", completed)).status_code == 404


def test_rerun_saved_net_sales_preserves_filters_and_creates_a_new_snapshot(demo):
    _, owner, viewer, _, _ = demo
    datasets, _ = seed_profile("tiny", 42)
    workspace = datasets[0].workspace
    Membership.objects.bulk_create([
        Membership(user=owner, workspace=workspace, role=Membership.Role.ANALYST),
        Membership(user=viewer, workspace=workspace, role=Membership.Role.VIEWER),
    ])
    client = Client(enforce_csrf_checks=True)
    client.force_login(owner)
    client.get(reverse("workspace:workspaces"))
    csrf = {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}
    assert client.post(reverse("workspace:workspaces"), {"workspace": workspace.slug, **csrf}).status_code == 302
    ask = reverse("workspace:ask")
    page = client.get(ask)
    response = client.post(ask, {
        "question": "Which cities had the biggest decline in net sales in November 2025 versus October 2025?",
        "context_token": page.context["context_token"],
        **csrf,
    })
    original = response.context["investigation_run"]
    rerun = run_url("rerun", original)
    assert client.get(rerun).status_code == 405
    assert client.post(rerun).status_code == 403
    assert client.post(rerun, csrf).status_code == 404
    assert client.post(run_url("save", original), csrf).status_code == 302

    response = client.post(rerun, csrf)
    assert response.status_code == 302
    new_run = InvestigationRun.objects.exclude(pk=original.pk).get()
    assert response.url == run_url("detail", new_run)
    assert new_run.saved_at is None
    assert new_run.result["filters"] == original.result["filters"]
    assert new_run.result["rows"] == original.result["rows"]
    assert new_run.result["rows"][0][0] == "Mumbai"
    original.refresh_from_db()
    assert original.saved_at is not None

    client.force_login(viewer)
    client.get(reverse("workspace:workspaces"))
    csrf = {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}
    assert client.post(reverse("workspace:workspaces"), {"workspace": workspace.slug, **csrf}).status_code == 302
    assert client.post(rerun, csrf).status_code == 403
    assert InvestigationRun.objects.count() == 2


def test_workspace_settings_requires_admin_and_reads_no_quota_reservation(demo, client, settings):
    admin, owner, viewer, _, _ = demo
    url = reverse("workspace:workspace_settings")
    settings.AI_ENABLED = False
    settings.AI_FAKE_ENABLED = True
    for user in (owner, viewer):
        client.force_login(user)
        assert client.get(url).status_code == 403

    client.force_login(admin)
    response = client.get(url)
    assert response.status_code == 200
    assert b"Offline fake mode" in response.content
    assert b"Access settings" in response.content
    assert b"Return policy rules" in response.content
    assert "no-store" in response["Cache-Control"]
    assert not QuotaAccount.objects.exists()
    assert not QuotaReservation.objects.exists()


def test_viewer_can_open_saved_snapshot_without_prompt_trace_or_csv(demo, client, completed):
    _, owner, viewer, first, _ = demo
    client.force_login(viewer)
    assert client.get(run_url("detail", completed)).status_code == 404
    assert client.get(reverse("workspace:run_history")).status_code == 403
    client.force_login(owner)
    assert client.post(run_url("save", completed)).status_code == 302
    evidence_url = run_url("evidence", completed)
    full = client.get(evidence_url)
    assert b"Back to investigation" in full.content
    assert b"SELECT city FROM reporting.order_lines" in full.content
    fragment = client.get(evidence_url, HTTP_HX_REQUEST="true")
    assert b'id="run-evidence-content"' in fragment.content and b"<!doctype" not in fragment.content.lower()
    restored = client.get(evidence_url, HTTP_HX_REQUEST="true", HTTP_HX_HISTORY_RESTORE_REQUEST="true")
    assert b"<!doctype" in restored.content.lower()

    client.force_login(viewer)
    index = client.get(reverse("workspace:saved_reports"))
    assert b"Saved investigation" in index.content and completed.question.encode() not in index.content
    assert b"Net sales by city" in index.content
    detail = client.get(run_url("detail", completed))
    assert b"Approved order totals" in detail.content and completed.question.encode() not in detail.content
    assert b"Technical trace" not in detail.content and b"Download CSV" not in detail.content
    evidence = client.get(evidence_url)
    assert b"Net sales" in evidence.content and b"SELECT" not in evidence.content
    assert client.post(run_url("save", completed)).status_code == 403
    assert client.get(run_url("export", completed)).status_code == 403
    printed = client.get(run_url("print", completed))
    assert b'run-print.css" media="print"' in printed.content and b"Approved order totals" in printed.content
    assert b"SELECT" not in printed.content and completed.question.encode() not in printed.content

    Membership.objects.filter(workspace=first, user=viewer).delete()
    for name in ("detail", "evidence", "print", "export"):
        assert client.get(run_url(name, completed)).status_code in (403, 404)
    assert client.get(reverse("workspace:saved_reports")).status_code == 403


def test_csv_guards_formula_cells_exact_decimals_and_workspace(demo, client, completed, monkeypatch):
    _, owner, _, _, second = demo
    client.force_login(owner)
    url = run_url("export", completed)
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert "attachment" in response["Content-Disposition"] and "no-store" in response["Cache-Control"]
    assert list(csv.reader(StringIO(response.content.decode()))) == [
        ["'=Heading", "Revenue"], ["'  =untrusted text", "-42.50"], ["Ordinary text", "19.25"],
    ]
    with monkeypatch.context() as patch:
        patch.setattr(report_views, "CSV_MAX_ROWS", 1)
        assert client.get(url).status_code == 413
    with monkeypatch.context() as patch:
        patch.setattr(report_views, "CSV_MAX_BYTES", 1)
        assert client.get(url).status_code == 413

    assert client.post(reverse("workspace:workspaces"), {"workspace": second.slug}).status_code == 302
    for name in ("detail", "evidence", "print", "export"):
        assert client.get(run_url(name, completed)).status_code == 404


@pytest.mark.parametrize("value", ["+text", "-text", "@text", "\ttext", "\rtext", "\ntext", "\ufeff＝text", "\u200b   +text"])
def test_csv_invisible_and_unicode_formula_prefixes_are_neutralized(value):
    assert report_views._csv_field(value) == "'" + value
