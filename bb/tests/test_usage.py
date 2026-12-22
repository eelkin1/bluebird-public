"""bb.usage snapshot (S7): the run saves its own usage before committing."""

import json
import os
from pathlib import Path

from bb import usage

FIX = Path(__file__).parent / "fixtures" / "transcripts"


def setup(tmp_path, monkeypatch, sessions):
    sdir, udir = tmp_path / "sessions", tmp_path / "usage"
    sdir.mkdir()
    for i, (sid, tp) in enumerate(sessions):
        p = sdir / f"{sid}.json"
        p.write_text(json.dumps({"session_id": sid, "transcript_path": tp}))
        os.utime(p, (1000 + i, 1000 + i))
    monkeypatch.setenv("BLUEBIRD_SESSION_DIR", str(sdir))
    monkeypatch.setenv("BLUEBIRD_USAGE_DIR", str(udir))
    return udir


def test_snapshot_latest_session(tmp_path, monkeypatch, capsys):
    udir = setup(tmp_path, monkeypatch, [("old", "/nope.jsonl"), ("sess_meter", str(FIX / "sess_meter.jsonl"))])
    assert usage.main(["snapshot"]) == 0
    rec = json.loads((udir / "sess_meter.json").read_text())
    assert rec["source"] == "snapshot" and rec["totals"]["output_tokens"] == 650
    assert "output 650" in capsys.readouterr().out


def test_snapshot_named_session_and_errors(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, [("gone", "/nope.jsonl"), ("sess_meter", str(FIX / "sess_meter.jsonl"))])
    assert usage.main(["snapshot", "--session", "gone"]) == 1
    assert usage.main(["snapshot", "--session", "missing"]) == 1


def test_snapshot_no_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("BLUEBIRD_SESSION_DIR", str(tmp_path / "none"))
    assert usage.main(["snapshot"]) == 1
