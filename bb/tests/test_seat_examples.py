"""Level 3.5 pre-flight"""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("seat_policy_examples", ROOT / "ops" / "hooks" / "seat_policy.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

SEATS = ["ensemble-analyst", "local-analyst", "observations-analyst", "red-team"]
FILL = {"<key>": "krdu", "<case>": "zz-preflight", "<id>": "E1", "<station key>": "krdu", "<point key>": "kville",
        "<start>": "2027-01-15T07:00", "<end>": "2027-01-15T19:00"}   # bb rain (4.4a)


def told_to_run(text: str) -> list[str]:
    """Commands from the tool bullets, the 'for example' line and the WN3 'work(s)' sentence."""
    cmds = []
    for line in text.splitlines():
        if re.match(r"^  - `bb ", line):
            cmds += re.findall(r"`(bb [^`]+)`", line.split(":")[0] if "`:" in line else line)
    m = re.search(r"for example\s+`([^`]+)`", text)
    if m:
        cmds.append(m.group(1))
    m = re.search(r"\*\*WeatherNext 3 today:\*\*(.*?)\bworks?\b", text, re.S)
    if m:
        cmds += re.findall(r"`((?:uv run --frozen )?bb wn3 [^`]+)`", m.group(1))
    out = []
    for c in cmds:
        for k, v in FILL.items():
            c = c.replace(k, v)
        out.append(c if c.startswith("uv run") else "uv run --frozen " + c)
    return out


@pytest.mark.parametrize("seat", SEATS)
def test_every_command_a_seat_is_told_to_run_is_allowed(seat, monkeypatch):
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    cmds = told_to_run((ROOT / ".claude" / "agents" / f"{seat}.md").read_text())
    assert len(cmds) >= 4, cmds
    refused = {c: sp.decide({"agent_type": seat, "tool_name": "Bash", "tool_input": {"command": c}}) for c in cmds}
    assert {c: r for c, r in refused.items() if r is not None} == {}
