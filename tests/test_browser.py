import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.browser
def test_authenticated_shell_in_chromium(live_server, demo):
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
