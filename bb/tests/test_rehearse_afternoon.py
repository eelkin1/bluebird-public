"""The afternoon run's offline rehearsal (level 4.1 segment 2, rule B5): every scenario ends where
it says, pushes pass the run-role push hook, and nothing is written to the repo."""

import subprocess

import pytest

from bb import config, rehearse_afternoon as ra, smoke


@pytest.fixture(scope="module")
def results():
    before = subprocess.run(["git", "status", "--porcelain"], cwd=ra.REPO, capture_output=True, text=True).stdout
    out = [ra.run_one(sc) for sc in ra.SCENARIOS]
    after = subprocess.run(["git", "status", "--porcelain"], cwd=ra.REPO, capture_output=True, text=True).stdout
    return out, before, after


def test_every_scenario_passes(results):
    out, _, _ = results
    assert [r["id"] for r in out if not r["pass"]] == [], [r for r in out if not r["pass"]]


def test_scenarios_cover_the_failure_classes(results):
    out, _, _ = results
    ends = {r["outcome"] for r in out}
    assert {"ok", "ok+push", "failed:grace_failed", "failed:taps_failed", "failed:cards_failed",
            "failed:records_failed"} <= ends


def test_rehearsal_writes_nothing_in_the_repo(results):
    _, before, after = results
    assert before == after


def test_smoke_files_the_afternoon_result(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    started = smoke.start("d20261210T160700Z")
    case = started["case"]
    monkeypatch.setattr(ra, "SCENARIOS", ra.SCENARIOS[:1])
    from bb import drill
    monkeypatch.setattr(drill, "DRILLS", [])          # level 5.1 drills: test_drill
    assert smoke.afternoon(case) == 0
    st = {"case": case, "run": "d20261210T160700Z", "status": "ok", "notes": [], "seats": {}, "log": []}
    summ = smoke.summary(st)
    assert summ["afternoon"] == {"passed": 2, "total": 2}     # the scenario and the B10 guard (level 5.1)
    monkeypatch.setattr(ra, "run_one", lambda sc: {"id": sc.id, "pass": False, "outcome": "crashed", "problems": ["x"]})
    smoke.afternoon(case)
    assert "afternoon rehearsal failed: quiet-night" in smoke.summary(st)["problems"]
    assert smoke.afternoon("not-a-smoke-case") == 1
