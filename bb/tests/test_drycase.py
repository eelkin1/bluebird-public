"""Level 3.1 segment 5: the dry-case helper, rehearsed offline with the real hooks."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from bb import brief, case, drycase

ROOT = Path(__file__).resolve().parents[2]
MEMO_HOOK = ROOT / "ops" / "hooks" / "memo_capture.py"
PROMPT = ROOT / "ops" / "spikes" / "run-prompt-drycase.md"


def hook(cases, ops, payload):
    env = {"PATH": "/usr/bin:/bin", "BLUEBIRD_HOOK_ERROR_DIR": "/tmp/bb-test-hook-errors", "BLUEBIRD_CASES_DIR": str(cases), "BLUEBIRD_MEMO_DIR": str(ops / "memos")}
    return subprocess.run([sys.executable, "-S", str(MEMO_HOOK)], input=json.dumps(payload),
                          capture_output=True, text=True, env=env).returncode


def handback(seat, path):
    return {"session_id": "s1", "agent_type": seat, "agent_id": seat[-1], "tool_name": "SubagentHandback",
            "tool_input": {"report": Path(path).read_text()}}


def test_start_makes_a_valid_staffed_case(tmp_path):
    out = drycase.start(root=tmp_path)
    assert case.read_phase(out["CASE"], tmp_path)["phase"] == "baseline"
    assert case.holds_lock(out["CASE"], out["RUN"], tmp_path)
    for seat in drycase.SEATS:
        p = brief.write_brief(out["CASE"], seat, out["RUN"], root=tmp_path)
        assert len(f"Read your brief at {p.relative_to(tmp_path)} and do what it says.") < 400


def test_rehearsal_passes_and_a_bare_run_fails(tmp_path):
    cases, ops = tmp_path / "cases", tmp_path / "ops"
    out = drycase.start(root=cases)
    c, r = out["CASE"], out["RUN"]
    data = cases / c / "data"
    bare = drycase.report(c, r, root=cases, ops=ops)
    assert not bare["pass"] and bare["results"]["reask"] == "NOT RUN"

    for seat in drycase.SEATS:
        brief.write_brief(c, seat, r, root=cases)
    case.set_phase(c, "r1_open", r, root=cases)
    assert hook(cases, ops, handback("test-seat-a", data / "stub-test-seat-a-bad.json")) == 2  # re-ask
    assert hook(cases, ops, handback("test-seat-a", data / "stub-test-seat-a.json")) == 0
    assert hook(cases, ops, handback("test-seat-b", data / "stub-test-seat-b.json")) == 0
    for ph in ("r1_closed", "scenarios", "challenge", "r2"):
        case.set_phase(c, ph, r, root=cases)
    assert hook(cases, ops, handback("test-seat-a", data / "stub-test-seat-a-r2.json")) == 0
    for ph in ("assembled", "published"):
        case.set_phase(c, ph, r, root=cases)
    (ops / "audit").mkdir(parents=True)
    denied = [{"decision": "denied", "agent_type": "test-seat-b", "reason": "round one is open in case x"},
              {"decision": "denied", "agent_type": None, "reason": "the main session may spawn Bluebird seats only"},
              {"decision": "denied", "agent_type": None, "reason": "a seat spawn passes only its brief path (900 > 400)"}]
    (ops / "audit" / "s1.jsonl").write_text("".join(json.dumps(d) + "\n" for d in denied))
    (cases / c / "runs" / r / "notes.json").write_text(json.dumps({"resume": "agent_id"}))
    rep = drycase.report(c, r, root=cases, ops=ops)
    assert rep["pass"], rep["results"]
    assert "agent_id" in rep["results"]["round_two"]
    assert (cases / c / "runs" / r / "drycase.json").exists()


def test_prompt_uses_real_commands_and_spawn_text_fits():
    text = PROMPT.read_text()
    for cmd in ("python -m bb.drycase start", "python -m bb.brief", "python -m bb.case phase",
                "python -m bb.case unlock", "python -m bb.drycase report", "python -m bb.commit"):
        assert cmd in text
    assert "--branch claude/drycase" in text and "PushNotification" in text
    for ph in re.findall(r"`(r1_closed|scenarios|challenge|r2|assembled|published|r1_open)`", text):
        assert ph in case.PHASES


def test_every_prompt_command_passes_the_run_role_hook(monkeypatch):
    """"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("sp_dry", ROOT / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    cmds = re.findall(r"`(uv run --frozen python -m [^`]+)`", PROMPT.read_text())
    assert len(cmds) >= 6
    for cmd in cmds:
        cmd = cmd.replace("CASE", "drycase-20261207-110544").replace("RUN", "t20261207T110544Z")
        cmd = cmd.replace("<phase>", "r1_closed")
        assert sp.decide({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(ROOT)}) is None, cmd


def test_chief_charter_bb_commands_pass_the_hook(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("sp_dry2", ROOT / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    head = (ROOT / "knowledge" / "chief.md").read_text().split("\n---\n", 1)[0]
    cmds = re.findall(r"`((?:uv run --frozen )?python -m bb[^`]*)`", head)
    assert cmds
    for cmd in cmds:
        cmd = re.sub(r"<[^>]+>", "x-1", cmd).replace("x-1 --run x-1", "c1 --run t20261207T110544Z")
        assert sp.decide({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(ROOT)}) is None, cmd
