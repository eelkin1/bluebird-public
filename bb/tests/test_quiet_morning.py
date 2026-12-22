"""Step 4 Q3: the quiet-morning team (bb.staff) and the rehearsal that runs only when due (bb.smoke)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import config, morningbrief, plans, smoke, staff, triage

NOW = datetime(2026, 12, 26, 11, 15, tzinfo=timezone.utc)
CFG = config.load("staffing")


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def q(case="morning-20261226", plan_id=None, lead_h=0, hours=18):
    a = NOW + timedelta(hours=lead_h)
    return {"case": case, "asked_utc": iso(NOW), "tier": "full", "playbook": "winter_storm", "plan_id": plan_id,
            "events": [{"id": "E1", "window": {"start_utc": iso(a), "end_utc": iso(a + timedelta(hours=hours))}}]}


def plan(days, lat=42.36, lon=-71.01):
    return {"id": "p1", "type": "trip", "start": iso(NOW + timedelta(days=days)),
            "end": iso(NOW + timedelta(days=days + 1)), "place": {"name": "X", "lat": lat, "lon": lon}}


def card(place="kbos", level="watching", first="2026-12-26", last="2026-12-26"):
    return {"place": place, "level": level, "group": "snow", "first": first, "last": last}


@pytest.fixture
def world(monkeypatch):
    w = {"plans": [], "cards": []}
    monkeypatch.setattr(plans, "upcoming", lambda now, root=None, c=None: w["plans"])
    monkeypatch.setattr(morningbrief, "_screen", lambda root: {
        "cards": w["cards"], "places": [{"id": "kbos", "role": "home"}, {"id": "p1", "role": "plan", "plan_id": "p1"}]})
    return w


def why(p=(0.02, 0.95), **kw):
    return staff.full_team_why(q(**kw), list(p) if p is not None else None, CFG)


def test_a_settled_morning_with_no_plan_is_quiet(world):
    assert why() is None


@pytest.mark.parametrize("p", [(0.02, 0.15), (0.5,), (0.85, 0.99), None])
def test_doubt_or_no_number_brings_everyone(world, p):
    assert why(p)


@pytest.mark.parametrize("days,full", [(-0.5, True), (4.9, True), (5.0, True), (5.1, False), (9, False)])
def test_a_plan_within_five_days_brings_everyone(world, days, full):
    world["plans"] = [plan(days)]
    assert bool(why()) is full


def test_a_plan_abroad_does_not_count_and_one_with_no_place_does(world):
    world["plans"] = [plan(2, 51.51, -0.13)]
    assert why() is None
    world["plans"] = [dict(plan(2), place=None)]
    assert why()


def test_an_open_alert_on_the_days_briefed_brings_everyone(world):
    world["cards"] = [card()]
    assert "alert" in why()
    world["cards"] = [card(first="2026-12-29", last="2026-12-29")]       # days away at home: not today's question
    assert why() is None
    world["cards"] = [card(level="quiet")]
    assert why() is None
    world["cards"] = [card(place="p1", first="2027-01-02", last="2027-01-02")]     # the briefed plan's own days
    assert why() is None
    assert "alert" in why(plan_id="p1", lead_h=6 * 24, hours=48)


def test_a_question_he_asks_always_gets_everyone(world):
    assert staff.full_team_why(q(case="bos-snow-20261226"), [0.02], CFG) == "he asked for it"


def test_anything_unreadable_brings_everyone(world, monkeypatch):
    monkeypatch.setattr(morningbrief, "_screen", lambda root: None)
    assert "couldn't check" in why()
    monkeypatch.setattr(plans, "upcoming", lambda *a, **k: 1 / 0)
    assert "couldn't check" in why()


def test_the_quiet_team():
    full = staff.staff(q(), CFG, p_base=[0.02])
    small = staff.staff(q(), CFG, p_base=[0.02], quiet=True)
    names = {s["seat"]: s["model"] for s in small["seats"]}
    assert names == {"observations-analyst": "sonnet", "local-analyst": "opus", "red-team": "opus",
                     "standards-editor": "sonnet"}
    assert set(small["rested"]) == {"mesoscale-analyst", "wildcard", "scout"} and small["quiet"]
    assert not full["quiet"] and "mesoscale-analyst" in {s["seat"] for s in full["seats"]}
    far = {s["seat"] for s in staff.staff(q(lead_h=144), CFG, p_base=[0.02], quiet=True)["seats"]}
    assert far == {"ensemble-analyst", "local-analyst", "red-team", "standards-editor"}


def test_the_night_desk_is_never_trimmed():
    a, b = (staff.staff(None, CFG, night_desk=True, quiet=x) for x in (True, False))
    assert a["seats"] == b["seats"] and not a["quiet"]


# ---- the rehearsal's gate ---------------------------------------------------------------------------

@pytest.fixture
def rec(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, "fingerprint", lambda: "abc")

    def put(name="d1", **kw):
        r = {"pass": True, "risky": "abc", "finished_utc": iso(NOW - timedelta(days=2))} | kw
        (tmp_path / f"{name}.json").write_text(json.dumps(r))
    put.dir = tmp_path
    return put


def test_nothing_due_after_a_recent_pass(rec):
    rec()
    assert smoke.due(NOW, rec.dir) is None


def test_due_when_old_failed_changed_or_unknown(rec, monkeypatch):
    assert smoke.due(NOW, rec.dir)                                             # none yet
    for kw in ({"finished_utc": iso(NOW - timedelta(days=7) + timedelta(minutes=8))}, {"pass": False},
               {"risky": "old"}, {"risky": None}, {"finished_utc": None}):
        rec(**kw)
        assert smoke.due(NOW, rec.dir), kw
    rec()
    monkeypatch.setattr(smoke, "fingerprint", lambda: None)
    assert smoke.due(NOW, rec.dir)


def test_a_skip_or_pause_never_hides_the_last_real_run(rec):
    rec("d1", **{"pass": False})
    rec("d2", skipped=True, finished_utc=iso(NOW - timedelta(days=1)))
    rec("d3", paused=True, finished_utc=iso(NOW - timedelta(hours=1)))
    assert "failed" in smoke.due(NOW, rec.dir)
    rec("t4", finished_utc=iso(NOW - timedelta(hours=2)))                       # a builder's test fire counts
    assert smoke.due(NOW, rec.dir) is None


def test_a_skip_leaves_a_record_the_watcher_accepts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    out = smoke.skip("d20261226T160700Z", NOW, do_commit=False)
    r = json.loads((tmp_path / "ops/smoke/d20261226T160700Z.json").read_text())
    assert out["skip"] and r["skipped"]
    assert triage.smoke_flaws(r, "x", triage.settings()["flaws"]) == []


def test_every_risky_path_exists_and_the_fingerprint_reads():
    for p in config.load("smoke")["risky"]:
        assert (smoke.REPO / p).exists(), p
    assert smoke.fingerprint()


def test_the_briefing_says_a_smaller_team_wrote_it_and_the_line_passes_the_checks(tmp_path, monkeypatch):
    import shutil
    from bb import case as bbcase, lint, skeleton
    case, run = "morning-20261222", "d20261222T111610Z"
    src = config.ROOT / "cases" / case
    shutil.copytree(src, tmp_path / case)
    monkeypatch.setattr(bbcase, "cases_root", lambda root=None: tmp_path)
    f = bbcase.run_dir(case, run) / "staff.json"
    assert str(f).startswith(str(tmp_path))
    assert skeleton.QUIET_LINE not in skeleton.build(case, run)[0]
    f.write_text(json.dumps(json.loads(f.read_text()) | {"quiet": True}))
    assert skeleton.QUIET_LINE in skeleton.build(case, run)[0]
    assert lint.check(skeleton.QUIET_LINE, case, run) == []


@pytest.mark.parametrize("votes, apart", [({"noaa": 0.60, "ecmwf": 0.0, "canada": 0.0}, True), ({"noaa": 0.42, "ecmwf": 0.02}, False),
                                          ({"noaa": 0.43, "ecmwf": 0.02}, True), ({"noaa": 0.9}, False), (None, False)])
def test_centres_far_apart_are_doubt(votes, apart):
    e = {"p_base": 0.1, **({"snow_blend": {"votes": votes}} if votes else {})}
    assert staff.votes_apart({"events": [{"p_base": 0.02}, e]}, CFG) is apart


def test_disagreement_brings_everyone_on_a_quiet_morning(world, tmp_path, monkeypatch, capsys):
    from bb import case as bbcase
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(bbcase, "case_path", lambda c: tmp_path / "cases" / c)
    monkeypatch.setattr(bbcase, "run_dir", lambda c, r: tmp_path / "cases" / c / "runs" / r)
    r = tmp_path / "cases" / "morning-20261226" / "runs" / "d1"
    r.mkdir(parents=True)
    (r.parent.parent / "question.json").write_text(json.dumps(q()))
    for votes, want in (({"noaa": 0.3, "ecmwf": 0.0, "canada": 0.0}, None), ({"noaa": 0.42, "ecmwf": 0.0, "canada": 0.0}, "the models disagree")):
        (r / "baseline.json").write_text(json.dumps({"events": [{"p_base": 0.14, "snow_blend": {"votes": votes}}]}))
        assert staff.main(["--case", "morning-20261226", "--run", "d1"]) == 0
        rec = json.loads((r / "staff.json").read_text())
        assert rec["full_team_why"] == want and rec["quiet"] is (want is None)


def test_every_risky_path_exists():
    for p in config.load("smoke")["risky"]:
        assert (smoke.REPO / p).exists(), p
