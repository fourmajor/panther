"""Smoke test: the shared Chrome launcher's request allowlist (runs the node test, no Chrome needed)."""

from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1] / "tools/procedural-video"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_request_allowlist():
    proc = subprocess.run(
        ["node", "--test", "tools/browser.test.js"], cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
