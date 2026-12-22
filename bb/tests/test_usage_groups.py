"""Step 3 Q0: every usage record names its run step; this week's use by kind of run, against one ceiling."""

import json
from datetime import datetime, timezone

from bb import budget, config, scoretab, usage

NOW = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)


def test_the_run_step_comes_from_the_routines_prompt(tmp_path):
    t = tmp_path / "s.jsonl"
    t.write_text("\n".join(json.dumps(x) for x in [
        {"type": "summary"},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "Read ops/run-steps/watchdog.md in OWNER_LOGIN/bluebird and follow it exactly."}]}},
        {"type": "user", "message": {"content": "ops/run-steps/smoke.md"}}]) + "\n")
    assert usage.run_step(t) == "watchdog"
    t.write_text(json.dumps({"type": "user", "message": {"content": "hello"}}) + "\n")
    assert usage.run_step(t) is None
    assert usage.run_step(tmp_path / "missing.jsonl") is None


def _rec(folder, sid, run, out_tokens, at="2026-12-21T10:00:00Z"):
    (folder / f"{sid}.json").write_text(json.dumps({
        "session_id": sid, "measured_utc": at, "run": run,
        "by_model": {"claude-sonnet-5-5": {"input_tokens": 0, "output_tokens": out_tokens}}}))


def test_week_by_group_counts_each_session_once_in_its_group(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    d = tmp_path / "ops" / "runs" / "usage"
    d.mkdir(parents=True)
    _rec(d, "a", "watchdog", 2_000_000)
    _rec(d, "b", "morning-brief", 1_000_000)
    _rec(d, "c", "dispatch-ladder", 400_000)
    _rec(d, "e", None, 100_000)
    _rec(d, "f", "something-new", 100_000)
    _rec(d, "old", "watchdog", 9_000_000, at="2026-12-10T10:00:00Z")      # outside the 7 days
    w = budget.week_by_group(NOW)
    assert w["sessions"] == 5 and w["total"] == 18_000_000
    assert [g["group"] for g in w["groups"]] == ["hourly", "morning", "kville", "other", "unlabelled"]
    assert w["groups"][0] == {"group": "hourly", "label": "hourly refresh", "tokens": 10_000_000, "sessions": 1}


def test_the_line_names_each_kind_and_warns_near_the_one_ceiling():
    week = {"total": 45_000_000, "sessions": 30, "groups": [
        {"group": "hourly", "label": "hourly refresh", "tokens": 30_000_000, "sessions": 24},
        {"group": "kville", "label": "K-ville", "tokens": 15_000_000, "sessions": 6}]}
    line, share = scoretab.usage_line(week, None, 0.8)
    assert share is None and line.endswith("No weekly ceiling is set yet.")
    assert "hourly refresh 30 million, K-ville 15 million" in line
    line, share = scoretab.usage_line(week, 50_000_000, 0.8)
    assert line.startswith("Near the weekly ceiling.") and "(90% used)" in line and "K-ville included" in line
    line, _ = scoretab.usage_line(week, 100_000_000, 0.8)
    assert not line.startswith("Near") and "(45% used)" in line


def test_the_warning_says_when_old_unlabelled_runs_are_in_the_week():
    """Review S8: while pre-slim-down runs are in the window, the warning says so."""
    week = {"total": 70_000_000, "sessions": 30, "groups": [
        {"group": "hourly", "label": "hourly refresh", "tokens": 20_000_000, "sessions": 10},
        {"group": "unlabelled", "label": "unlabelled", "tokens": 50_000_000, "sessions": 20}]}
    line, _ = scoretab.usage_line(week, 60_000_000, 0.8)
    assert line.startswith("Over the weekly ceiling.") and line.endswith("before 21 Dec's slim-down.")
