import os
import subprocess
from pathlib import Path

import pytest

from apps.accounts.models import Membership
from apps.catalog.sync import sync_catalog
from apps.commerce.demo.service import seed_profile
from apps.knowledge.ingestion import ingest_demo_policies


@pytest.mark.browser
def test_authenticated_shell_in_chromium(live_server, demo):
    datasets, _ = seed_profile("tiny", 42)
    admin, analyst, *_ = demo
    Membership.objects.bulk_create([
        Membership(user=admin, workspace=datasets[0].workspace, role=Membership.Role.ADMIN),
        Membership(user=analyst, workspace=datasets[0].workspace, role=Membership.Role.ANALYST),
    ])
    ingest_demo_policies(workspace_id=datasets[0].workspace_id)
    sync_catalog()
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "node_modules/@playwright/test/cli.js", "test"],
        cwd=root,
        env={**os.environ, "ANALYST_BROWSER_URL": live_server.url},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
