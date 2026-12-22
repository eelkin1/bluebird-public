"""Offline tests for the audit-log PostToolUse hook and the usage-meter Stop hook."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "ops" / "hooks" / "audit_log.py"
METER = ROOT / "ops" / "hooks" / "usage_meter.py"
FIX = Path(__file__).parent / "fixtures" / "transcripts"


def run(script, payload, env):
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(script)], input=stdin, capture_output=True, text=True,
                          env=dict(os.environ, **env))


def test_audit_line(tmp_path):
    env = {"BLUEBIRD_AUDIT_DIR": str(tmp_path)}
    payload = {"session_id": "sess_9", "agent_type": "red-team", "agent_id": "a42", "tool_name": "Read",
               "tool_input": {"file_path": "cases/c1/data/secret-email-text.json"},
               "tool_response": {"content": "Dear Owner ..."}, "hook_event_name": "PostToolUse"}
    out = run(AUDIT, payload, env)
    assert out.returncode == 0 and out.stdout == "" and out.stderr == ""
    run(AUDIT, dict(payload, tool_name="Bash", tool_response="Error: exit 1"), env)
    lines = [json.loads(l) for l in (tmp_path / "sess_9.jsonl").read_text().splitlines()]
    assert [l["decision"] for l in lines] == ["ran", "ran_error"]
    assert lines[0]["agent_type"] == "red-team" and lines[0]["tool"] == "Read" and lines[0]["ts"].endswith("Z")
    text = json.dumps(lines)
    assert "secret-email-text" not in text and "Dear Owner" not in text  # no inputs or results


def test_audit_main_session_and_bad_ids(tmp_path):
    env = {"BLUEBIRD_AUDIT_DIR": str(tmp_path)}
    run(AUDIT, {"session_id": "../../etc/passwd", "tool_name": "Bash"}, env)
    line = json.loads((tmp_path / "unknown.jsonl").read_text())
    assert line["agent_type"] is None and line["session_id"] == "unknown"


def test_audit_never_fails(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    for payload in ("not json", "[]", "{}"):
        assert run(AUDIT, payload, {"BLUEBIRD_AUDIT_DIR": str(blocker / "sub")}).returncode == 0


def test_usage_meter_sums_fixture(tmp_path):
    env = {"BLUEBIRD_USAGE_DIR": str(tmp_path)}
    payload = {"session_id": "sess_meter", "transcript_path": str(FIX / "sess_meter.jsonl"),
               "hook_event_name": "Stop", "stop_hook_active": False}
    out = run(METER, payload, env)
    assert out.returncode == 0 and out.stdout == ""
    rec = json.loads((tmp_path / "sess_meter.json").read_text())
    opus, sonnet = rec["by_model"]["claude-opus-5-5"], rec["by_model"]["claude-sonnet-5-5"]
    # msg_a counted once despite two content-block entries.
    assert opus == {"input_tokens": 13, "output_tokens": 250, "cache_creation_input_tokens": 1000,
                    "cache_read_input_tokens": 11200, "messages": 2, "subagent_messages": 0}
    assert sonnet["output_tokens"] == 400 and sonnet["subagent_messages"] == 2
    assert rec["totals"]["output_tokens"] == 650
    assert rec["transcripts"] == 2 and rec["bad_lines"] == 1
    # Stop fires each turn: a second run rewrites the same file with the same totals.
    run(METER, payload, env)
    assert json.loads((tmp_path / "sess_meter.json").read_text())["totals"] == rec["totals"]
    assert not list(tmp_path.glob(".*tmp"))


def test_usage_meter_missing_transcript(tmp_path):
    env = {"BLUEBIRD_USAGE_DIR": str(tmp_path)}
    assert run(METER, {"session_id": "s1", "transcript_path": str(tmp_path / "nope.jsonl")}, env).returncode == 0
    assert json.loads((tmp_path / "s1.json").read_text())["error"] == "transcript not found"
    assert run(METER, {"session_id": "s2"}, env).returncode == 0
    assert "no transcript_path" in json.loads((tmp_path / "s2.json").read_text())["error"]
    assert run(METER, "garbage", env).returncode == 0
