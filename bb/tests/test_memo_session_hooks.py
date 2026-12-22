"""SubagentStop memo capture and SessionStart session log (level 1.4, spikes S4 and S4b)."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MEMO = ROOT / "ops" / "hooks" / "memo_capture.py"
SLOG = ROOT / "ops" / "hooks" / "session_log.py"


def run(script, payload, env_key, folder):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    p = subprocess.run([sys.executable, "-S", str(script)], input=text, capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "BLUEBIRD_HOOK_ERROR_DIR": "/tmp/bb-test-hook-errors", env_key: str(folder)})
    return p.returncode


def test_memo_saved_verbatim_from_last_assistant_message(tmp_path):
    memo = '{"seat": "test-seat-a", "verdict": "rain"}\n  trailing spaces kept  '
    code = run(MEMO, {"session_id": "s1", "agent_type": "test-seat-a", "agent_id": "a1",
                      "last_assistant_message": memo}, "BLUEBIRD_MEMO_DIR", tmp_path)
    assert code == 0
    saved = (tmp_path / "s1" / "test-seat-a-a1.txt").read_bytes()
    assert saved == memo.encode()
    line = json.loads((tmp_path / "s1" / "index.jsonl").read_text())
    assert line["sha256"] == hashlib.sha256(memo.encode()).hexdigest()
    assert line["source"] == "last_assistant_message" and line["bytes"] == len(memo.encode())


def test_memo_falls_back_to_transcript_last_assistant_text(tmp_path):
    tr = tmp_path / "agent.jsonl"
    entries = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "first"}]}},
        {"type": "user", "message": {"content": "tool result"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "final "}, {"type": "text", "text": "memo"}]}},
    ]
    tr.write_text("\n".join(json.dumps(e) for e in entries) + "\nnot json\n")
    out = tmp_path / "out"
    run(MEMO, {"session_id": "s2", "agent_type": "test-seat-b", "agent_id": "b9",
               "agent_transcript_path": str(tr)}, "BLUEBIRD_MEMO_DIR", out)
    assert (out / "s2" / "test-seat-b-b9.txt").read_text() == "final memo"
    assert json.loads((out / "s2" / "index.jsonl").read_text())["source"] == "agent_transcript_path"


def test_memo_hook_never_blocks(tmp_path):
    assert run(MEMO, "not json", "BLUEBIRD_MEMO_DIR", tmp_path) == 0
    assert run(MEMO, {"agent_type": None}, "BLUEBIRD_MEMO_DIR", tmp_path) == 0
    assert run(MEMO, {"agent_type": "x", "agent_transcript_path": "/no/such"}, "BLUEBIRD_MEMO_DIR", tmp_path) == 0
    assert not any(tmp_path.rglob("*.txt"))


def test_memo_unsafe_ids_are_neutralised(tmp_path):
    run(MEMO, {"session_id": "../../etc", "agent_type": "../x", "agent_id": "a/b",
               "last_assistant_message": "m"}, "BLUEBIRD_MEMO_DIR", tmp_path)
    files = list(tmp_path.rglob("*.txt"))
    assert [f.relative_to(tmp_path).as_posix() for f in files] == ["unknown/unknown-unknown.txt"]


def test_session_log_records_start_fields(tmp_path):
    code = run(SLOG, {"session_id": "abc", "source": "startup", "model": "claude-opus-5-5",
                      "agent_type": "chief", "transcript_path": "/t/abc.jsonl", "prompt": "secret text"},
               "BLUEBIRD_SESSION_DIR", tmp_path)
    assert code == 0
    rec = json.loads((tmp_path / "abc.json").read_text())
    assert rec["model"] == "claude-opus-5-5" and rec["agent_type"] == "chief" and rec["source"] == "startup"
    assert rec["transcript_path"] == "/t/abc.jsonl"
    assert "secret text" not in json.dumps(rec)  # values outside KEEP are never stored
    assert "prompt" in rec["input_keys"]


def test_session_log_model_object_and_bad_input(tmp_path):
    run(SLOG, {"session_id": "m", "model": {"id": "claude-sonnet-5-5", "display_name": "Sonnet"}},
        "BLUEBIRD_SESSION_DIR", tmp_path)
    assert json.loads((tmp_path / "m.json").read_text())["model"] == "claude-sonnet-5-5"
    assert run(SLOG, "garbage", "BLUEBIRD_SESSION_DIR", tmp_path) == 0


def test_handback_saved_from_pretooluse(tmp_path):
    memo = '{"seat": "test-seat-a", "g_blocked": 25}'
    code = run(MEMO, {"hook_event_name": "PreToolUse", "session_id": "s3", "agent_type": "test-seat-a",
                      "agent_id": "a7", "tool_name": "SubagentHandback",
                      "tool_input": {"summary": "short", "report": memo}}, "BLUEBIRD_MEMO_DIR", tmp_path)
    assert code == 0
    assert (tmp_path / "s3" / "test-seat-a-a7.handback.txt").read_text() == memo
    line = json.loads((tmp_path / "s3" / "index.jsonl").read_text())
    assert line["source"] == "handback:report"
