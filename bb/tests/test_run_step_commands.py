"""Every command a run step or shortcut command tells a run to type passes the seat-policy hook
in the run role (gotcha from levels 3.1-3.3: test every prompt command against the hook)."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("seat_policy_steps", ROOT / "ops" / "hooks" / "seat_policy.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

FILES = sorted((ROOT / "ops" / "run-steps").glob("*.md")) + sorted((ROOT / ".claude" / "commands").glob("*.md"))
CMD = re.compile(r"`((?:uv run|python|date|ls|tail|cat)\b[^`]*)`")


def commands():
    out = []
    for f in FILES:
        for c in CMD.findall(f.read_text()):
            out.append((f.name, c))
    return out


def test_found_commands():
    names = {f for f, _ in commands()}
    assert {"intake.md", "desk-briefing.md"} <= names


@pytest.mark.parametrize("fname,command", commands())
def test_run_step_command_passes_hook(monkeypatch, fname, command):
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    verdict = sp.decide({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(ROOT)})
    assert verdict is None, f"{fname}: {command!r} -> {verdict}"
