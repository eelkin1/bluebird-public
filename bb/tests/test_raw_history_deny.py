"""Offline tests"""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("seat_policy_raw", ROOT / "ops" / "hooks" / "seat_policy.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

RAW = "data/kville/history/raw"
RAW_FILE = f"{RAW}/2025-26/all_messages.csv"
DERIVED_FILE = "data/kville/history/derived/kville_nights_labels_v2.csv"


def seat(name, **tool_input):
    return {"agent_type": "decision-analyst", "tool_name": name, "tool_input": tool_input, "cwd": str(ROOT)}


def main(name, **tool_input):
    return {"tool_name": name, "tool_input": tool_input, "cwd": str(ROOT)}


@pytest.fixture
def run_role(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")


# ---- Settings deny rule ------------------------------------------------------------------

def test_settings_denies_raw_read():
    deny = json.loads((ROOT / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    assert "Read(data/kville/history/raw/**)" in deny


# ---- Seats -------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [RAW_FILE, RAW, f"{RAW}/", str(ROOT / RAW_FILE),
                                  "data/kville/history/derived/../raw/2024-25/images.md"])
def test_seat_read_raw_denied(path):
    assert "closed to runtime agents" in sp.decide(seat("Read", file_path=path))


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_seat_search_inside_raw_denied(tool):
    assert "closed to runtime agents" in sp.decide(seat(tool, pattern="grace", path=RAW))


def test_seat_read_derived_allowed():
    assert sp.decide(seat("Read", file_path=DERIVED_FILE)) is None
    assert sp.decide(seat("Grep", pattern="grace", path="data/kville/history/derived")) is None


def test_seat_content_grep_from_above_denied():
    reason = sp.decide(seat("Grep", pattern="grace", path="data/kville", output_mode="content"))
    assert "would reach data/kville/history/raw" in reason


def test_seat_paths_only_grep_from_above_allowed():
    assert sp.decide(seat("Grep", pattern="grace", path="data/kville")) is None
    assert sp.decide(seat("Grep", pattern="grace", path="data/kville", output_mode="files_with_matches")) is None


def test_seat_bb_arg_naming_raw_denied():
    data = {"agent_type": "decision-analyst", "tool_name": "Bash",
            "tool_input": {"command": f"bb point --file {RAW_FILE}"}}
    assert "raw K-ville Slack text" in sp.decide(data)


# ---- Main session, run role ---------------------------------------------------------------

def test_main_read_raw_denied(run_role):
    assert "closed to runtime agents" in sp.decide(main("Read", file_path=RAW_FILE))
    assert "closed to runtime agents" in sp.decide(main("Glob", pattern="**/*.csv", path=RAW))


def test_main_read_derived_allowed(run_role):
    assert sp.decide(main("Read", file_path=DERIVED_FILE)) is None


@pytest.mark.parametrize("command", [
    f"cat {RAW_FILE}",
    f"head -5 {RAW}/2024-25/kville_grace_events.csv",
    "cd data/kville/history/raw && cat 2025-26/images.md",
    "grep -rn grace .",
    "grep -r grace data/kville",
    "grep -Rni tent",
    "rg grace",
    "rg grace data",
    "find . -name '*.csv'",
    "uv run --frozen bb point && grep -r grace data",
])
def test_main_bash_raw_denied(run_role, command):
    assert sp.decide(main("Bash", command=command)) is not None


@pytest.mark.parametrize("command", [
    f"cat {DERIVED_FILE}",
    "grep grace data/kville/history/derived/summary_2025-26.md",
    "grep -rn grace cases",
    "rg grace data/kville/history/derived",
    "find cases -name '*.json'",
    "ls data/kville/history",
    "uv run --frozen bb point --place durham",
])
def test_main_bash_allowed(run_role, command):
    assert sp.decide(main("Bash", command=command)) is None


def test_build_role_may_read_raw(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_ROLE", "build")
    assert sp.decide(main("Read", file_path=RAW_FILE)) is None
    assert sp.decide(main("Bash", command=f"cat {RAW_FILE}")) is None


# ---- Files and checksums -----------------------------------------------------------------

def test_history_checksums_match():
    lines = (ROOT / "data" / "kville" / "history" / "SHA256SUMS").read_text().splitlines()
    assert len(lines) == 27
    for line in lines:
        digest, path = line.split("  ", 1)
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest, path


def test_derived_history_under_one_megabyte():
    derived = ROOT / "data" / "kville" / "history" / "derived"
    assert sum(p.stat().st_size for p in derived.rglob("*") if p.is_file()) < 1_000_000
