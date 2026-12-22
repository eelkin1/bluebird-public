"""The evening ladder's replayed night (level 4.1 segment 7; the plan's done-when "a replayed past
night produces the right pushes at the right times", and rule B5's fetch failing mid-ladder)."""

import subprocess

import pytest

from bb import rehearse_ladder as rl


@pytest.fixture(scope="module")
def results():
    repo = rl.REPO
    before = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
    out = {sc.id: rl.run_one(sc) for sc in rl.SCENARIOS}
    after = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
    return out, before, after


def test_every_scenario_pushes_what_it_should_when_it_should(results):
    out, _, _ = results
    assert [k for k, r in out.items() if not r["pass"]] == [], {k: r["problems"] for k, r in out.items() if not r["pass"]}


def test_the_golden_night_is_the_real_path(results):
    out, _, _ = results
    rows = out["golden-night"]["table"]
    assert [r["slot"] for r in rows] == ["1934", "2034", "2134", "2234", "2334", "0134"]   # Friday: 01:34
    assert {r["issuance"] for r in rows if r["slot"] >= "2134" or r["slot"] < "1200"} == {"21:34"}
    assert all(r["status"] == "ok" for r in rows)


def test_fetch_failure_mid_ladder_fails_once_and_recovers(results):
    out, _, _ = results
    rows = {r["slot"]: r for r in out["fetch-fails-mid-ladder"]["table"]}
    assert rows["2034"]["status"] == "failed" and rows["2034"]["fail_push"] == "sent"
    assert rows["2134"]["status"] == "ok" and rows["2134"]["push"] == "sent"
    two = {r["slot"]: r for r in out["two-failures"]["table"]}
    assert two["2134"]["fail_push"].startswith("not sent")


def test_rehearsal_writes_nothing_to_the_repo(results):
    _, before, after = results
    assert before == after


def test_dry_run_evening_replays(results):
    """Level 4.2 (B9): the golden night as a dry-run evening runs every slot with the reminders,
    and the flip script's pushes come at the same times, labelled."""
    out, _, _ = results
    rows = out["dry-run-golden"]["table"]
    assert all(r["status"] == "ok" and r["rehearsal_line"] for r in rows)
    assert [r["shown"] for r in rows] == [r["shown"] for r in out["golden-night"]["table"]]
    flips = [m for r in out["dry-run-flips"]["table"] for m in r["messages"]]
    assert len(flips) == 2 and all(m.startswith("<routine_summary>FORECAST: Dry run.") for m in flips)


def test_label_check_catches_an_unlabelled_push():
    sc = next(s for s in rl.SCENARIOS if s.id == "flip-night")
    r = rl.run_one(rl.Scenario(**{**sc.__dict__, "id": "x", "checks": [rl.pushes_labelled]}))
    assert not r["pass"] and "unlabelled" in r["problems"][0]
