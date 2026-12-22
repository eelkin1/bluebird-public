"""The lock (step 2 L1): what a held, a warn-mode and a blocked integrity check mean for the runs and the page."""

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from bb import briefing, config, desknext, doctor, lockstate, nightdesk, sweep

UTC = timezone.utc


def fake(code, **rec):
    return lambda root: (code, {"changed": [], **rec})


def test_locked_and_matching(monkeypatch):
    monkeypatch.setattr(lockstate, "CHECK", fake(0, status="match", mode="enforce"))
    s = lockstate.state()
    assert s["locked"] and not s["blocked"] and s["say"].startswith("K-ville locked")


def test_blocked_names_what_waits(monkeypatch):
    monkeypatch.setattr(lockstate, "CHECK", fake(3, status="differs", mode="enforce", changed_count=2,
                                                 changed=["bb/grace.py", ".claude/settings.json"],
                                                 changed_protected_count=1, changed_tier1_count=1))
    s = lockstate.state()
    assert s["blocked"] and s["night_desk_blocked"]
    assert s["say"].startswith("1 agent-permission file and 1 K-ville file changed") and "no agent run" in s["say"]


def test_kville_only_change_stops_only_the_night_desk(monkeypatch):
    """"""
    monkeypatch.setattr(lockstate, "CHECK", fake(5, status="differs", mode="enforce", changed_count=1,
                                                 changed=["bb/grace.py"], changed_protected_count=0,
                                                 changed_tier1_count=1))
    s = lockstate.state()
    assert not s["blocked"] and s["night_desk_blocked"]
    assert s["say"] == ("1 K-ville file changed without your approval; the night desk waits until that is fixed, "
                        "the rest of the desk runs")
    st = {"case": "c-x", "run": "b20261222T212200Z", "status": "ok", "step": "start", "notes": [], "log": []}
    desknext.step_start(st, datetime(2026, 12, 22, 21, 22, tzinfo=UTC))
    assert st.get("reason") != "locked"


def test_check_error_exit_never_blocks(monkeypatch):
    monkeypatch.setattr(lockstate, "CHECK", fake(6, status="error", mode="enforce", detail="git failed"))
    s = lockstate.state()
    assert not s["blocked"] and not s["night_desk_blocked"] and "nothing is blocked" in s["say"]


def test_a_check_that_cannot_run_never_blocks(monkeypatch):
    def boom(root):
        raise OSError("no git")
    monkeypatch.setattr(lockstate, "CHECK", boom)
    s = lockstate.state()
    assert not s["blocked"] and s["status"] == "error"


@pytest.fixture
def blocked(monkeypatch):
    monkeypatch.setattr(lockstate, "CHECK", fake(3, status="differs", mode="enforce", changed_count=1,
                                                 changed=[".claude/settings.json"], changed_protected_count=1))


def test_no_team_meets_while_blocked(blocked):
    st = {"case": "c-x", "run": "b20261222T212200Z", "status": "ok", "step": "start", "notes": [], "log": []}
    desknext.step_start(st, datetime(2026, 12, 22, 21, 22, tzinfo=UTC))
    assert st["status"] == "failed" and st["reason"] == "locked" and st["step"] == "fail_push"
    assert briefing.fail_line("locked", config.load("alerts"))[0] == "locked"


def test_night_desk_waits_while_blocked(blocked, tmp_path, monkeypatch):
    kv = config.load("kville")
    monkeypatch.setattr(nightdesk, "_kv", lambda: {**kv, "night_desk": {**kv["night_desk"], "mode": "on"}})
    code, out = nightdesk.start(date(2027, 1, 11), datetime(2027, 1, 12, 2, 40, tzinfo=UTC), root=tmp_path)
    assert code == 10 and out["fire"] is None and out["why"].startswith("lock: 1 agent-permission file changed")


def test_health_card_shows_the_lock(tmp_path):
    lock = {"blocked": False, "say": "K-ville locked: every protected file matches what was approved"}
    h = sweep.health(datetime(2026, 12, 22, 15, tzinfo=UTC), tmp_path, [], None, lock)
    item = [i for i in h["items"] if i["key"] == "lock"][0]
    assert item["ok"] and item["title"].startswith("K-ville locked")
    h = sweep.health(datetime(2026, 12, 22, 15, tzinfo=UTC), tmp_path, [], None, {**lock, "blocked": True, "say": "x"})
    assert not h["ok"]


def test_doctor_calls_a_blocked_lock_a_failure(blocked):
    f = doctor.check_integrity(Path("."))
    assert f[0].severity == "failure" and "lockstate approve" in f[0].fix


def test_night_desk_waits_on_a_kville_only_change(tmp_path, monkeypatch):
    monkeypatch.setattr(lockstate, "CHECK", fake(5, status="differs", mode="enforce", changed_count=1,
                                                 changed=["bb/grace.py"], changed_protected_count=0,
                                                 changed_tier1_count=1))
    kv = config.load("kville")
    monkeypatch.setattr(nightdesk, "_kv", lambda: {**kv, "night_desk": {**kv["night_desk"], "mode": "on"}})
    code, out = nightdesk.start(date(2027, 1, 11), datetime(2027, 1, 12, 2, 40, tzinfo=UTC), root=tmp_path)
    assert code == 10 and out["why"].startswith("lock: 1 K-ville file changed")
