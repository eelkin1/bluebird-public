"""The app's assist module (level R1 segment 13): app/assist.js, tested offline with node's own test runner."""

import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_assist_module():
    r = subprocess.run(["node", "--test", str(APP / "tests" / "assist.test.js")], capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout and "# pass 0" not in r.stdout
