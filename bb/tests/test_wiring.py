"""Hooks wired into .claude/settings.json, and agent files in the Agent Manual header format."""

import json
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = json.loads((ROOT / ".claude" / "settings.json").read_text())
POLICY = json.loads((ROOT / "ops" / "policy" / "seats.json").read_text())


def hooks(event):
    return [h for g in SETTINGS["hooks"].get(event, []) for h in g["hooks"]]


def script_of(command):
    words = shlex.split(command.replace("${CLAUDE_PROJECT_DIR}", str(ROOT)))
    return Path(words[-1])


@pytest.mark.parametrize("event,name", [("PreToolUse", "seat_policy.py"), ("PostToolUse", "audit_log.py"),
                                        ("Stop", "usage_meter.py"), ("SessionStart", "session_start.sh"),
                                        ("SessionStart", "session_log.py"), ("SubagentStop", "memo_capture.py")])
def test_hook_wired_and_present(event, name):
    found = [h for h in hooks(event) if name in h["command"]]
    assert len(found) == 1
    assert script_of(found[0]["command"]).is_file()
    assert '"${CLAUDE_PROJECT_DIR}/' in found[0]["command"]  # quoted placeholder (docs)


def test_seat_policy_fails_closed_and_covers_every_tool():
    group = SETTINGS["hooks"]["PreToolUse"][0]
    assert group["matcher"] == "*"
    assert group["hooks"][0]["onFailure"] == "block"
    assert SETTINGS["hooks"]["PostToolUse"][0]["matcher"] == "*"


AGENT_FILES = sorted((ROOT / ".claude" / "agents").glob("*.md"))


def header(path):
    text = path.read_text()
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, f"{path.name} has no header"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines())


def test_two_test_seats_exist():
    assert {p.stem for p in AGENT_FILES} >= {"test-seat-a", "test-seat-b"}


@pytest.mark.parametrize("path", AGENT_FILES, ids=lambda p: p.name)
def test_agent_header_format(path):
    h = header(path)
    assert list(h) == ["name", "description", "tools", "disallowedTools", "model", "effort", "maxTurns", "omitClaudeMd"]
    assert h["name"] == path.stem
    assert h["omitClaudeMd"] == "true"
    assert 20 <= int(h["maxTurns"]) <= 40
    assert h["effort"] in ("low", "medium", "high")
    assert "mcp__*" in h["disallowedTools"] and "Agent" in h["disallowedTools"]
    assert len(h["description"]) < 160
    # every agent file has a policy row (the night desk's frozen kville-v1-<seat> copies use their seat's row)
    row = POLICY["seats"][h["name"].removeprefix("kville-v1-")]
    assert [t.strip() for t in h["tools"].split(",")] == row["tools"]


def test_only_red_team_or_its_test_seat_pin_fable():
    # The hook checks the per-spawn model; this checks the pins in the seat files (S11).
    pinned = {p.stem.removeprefix("kville-v1-") for p in AGENT_FILES if "fable" in header(p)["model"].lower()}
    assert pinned <= {"red-team", "test-seat-fable"}
    for p in AGENT_FILES:
        if "fable" in header(p)["model"].lower():
            assert header(p)["model"] == "claude-fable-5-2"  # the `fable` alias resolves to 5.1
