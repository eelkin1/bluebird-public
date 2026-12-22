""""""

import json
from datetime import date

import yaml

from bb import config, triage
from bb.tests.test_triage_expected import HB, MAIN, WN, Refs

FIX = config.ROOT / "bb" / "tests" / "fixtures" / "triage"
DAY = date(2026, 12, 22)
SLOTS = [("1934", "2026-12-23T00:34:00Z"), ("2034", "2026-12-23T01:34:00Z"), ("2134", "2026-12-23T02:34:00Z"),
         ("2234", "2026-12-23T03:34:00Z"), ("2334", "2026-12-23T04:34:00Z"), ("0034", "2026-12-23T05:34:00Z")]


def day_files():
    """"""
    smoke = json.loads((FIX / "smoke_d20261209T212118Z.json").read_text())
    smoke.update(run="d20261222T160712Z", case="smoke-20261222", lint_tries=1, finished_utc="2026-12-22T16:20:00Z",
                 steps=[s for s in smoke["steps"] if s != "lint: exit 1"])
    main = {"ops/smoke/d20261222T160712Z.json": json.dumps(smoke),
            "watch/runs/m20261222T121230Z.json": "{}", "cases/morning-20261222/question.json": "{}",
            **{f"watch/refresh/w2026122{d}T{h:02d}2730Z.json": "{}" for d in (1, 2, 3) for h in range(0, 24, 4)},
            "ops/runs/watchdog/w20261222T052700Z.json": "{}", "ops/runs/watchdog/w20261223T052700Z.json": "{}",
            "plans/runs/c20261222T120530Z.json": json.dumps({"run_id": "c20261222T120530Z", "status": "ok"}),
            "ops/runs/slots/da-20261222.json": json.dumps({"slot": "da-20261222", "claimed_utc": "2026-12-22T21:23:00Z"}),
            "ops/runs/dispatch/a20261222T212230Z.json": json.dumps(
                {"run": "a20261222T212230Z", "slot": "da-20261222", "status": "ok", "step": "done", "push": "sent",
                 "cards": "written", "records": "pushed", "notes": [], "partial": [], "updated_utc": "2026-12-22T21:30:00Z"})}
    pct = [20, 22, 25, 24, 26, 27]
    for (hhmm, utc), p in zip(SLOTS, pct):
        sid = f"ld-20261222-{hhmm}"
        main[f"ops/runs/ladder/2026-12-22/{sid}.json"] = json.dumps(
            {"slot": sid, "slot_utc": utc, "shown_pct": p, "p_raw": p / 100, "wn3_run": "2026-12-22T18Z",
             "shadow_q": {"S12": 0.2, "S18": 0.21}, "decision": {"push": False}})
        run = "a" + utc[:10].replace("-", "") + "T" + utc[11:16].replace(":", "") + "30Z"
        main[f"ops/runs/ladder/{run}.json"] = json.dumps(
            {"run": run, "slot": sid, "night": "2026-12-22", "status": "ok", "step": "done", "push": "none",
             "notes": [], "partial": [], "updated_utc": utc[:17] + "50Z"})
    return {MAIN: main, HB: {"ops/runs/slots/hb-20261222.json": "{}", "ops/runs/slots/hb-20261223.json": "{}"},
            WN: {f"2026122{d}T{h:02d}Z/x.npz": "" for d in (2, 3) for h in (0, 6, 12, 18)}}


def plants():
    return yaml.safe_load((config.ROOT / triage.PLANTS).read_text())["plants"]


def test_clean_day_has_no_findings_and_every_plant_is_found_once_with_its_label():
    rep = triage.replay(DAY, Refs(day_files()), plants())
    assert rep["baseline"] == [], rep["baseline"]
    bad = [r for r in rep["plants"] if r["result"] != "pass"]
    assert bad == [] and rep["passed"] == rep["applicable"] == len(plants())


def test_a_plant_with_no_target_is_not_applicable():
    f = day_files()
    f[MAIN] = {k: v for k, v in f[MAIN].items() if not k.startswith("ops/runs/dispatch/")}
    rep = triage.replay(DAY, Refs(f), [p for p in plants() if p["id"].startswith("afternoon")])
    assert {r["result"] for r in rep["plants"]} == {"not applicable"} and rep["applicable"] == 0


def test_a_flaw_the_code_cannot_see_fails_the_replay():
    blind = {"id": "blind", "op": "set", "path": "ops/runs/dispatch/a{ymd}T*.json", "set": {"colour": "red"},
             "expect": {"run": "afternoon", "kind": "failed", "label": "fix_alone"}}
    rep = triage.replay(DAY, Refs(day_files()), [blind])
    assert rep["plants"][0]["result"] == "FAIL" and rep["plants"][0]["new"] == []


def test_overlay_adds_changes_and_deletes():
    base = Refs({MAIN: {"a": "1", "b": "2"}})
    ov = triage.Overlay(base, {MAIN: {"a": None, "b": "3", "c": "4"}})
    assert ov.files(MAIN) == ["b", "c"] and ov.read(MAIN, "b") == "3" and ov.read(MAIN, "a") is None


def test_cli_replay(monkeypatch, capsys):
    monkeypatch.setattr(triage, "GitRefs", lambda: Refs(day_files()))
    assert triage.main(["replay", "--day", "2026-12-22", "--no-fetch"]) == 0
    out = capsys.readouterr().out
    assert f"plants {len(plants())}/{len(plants())} pass" in out


def test_a_flaw_the_real_day_already_has_is_not_counted():
    f = day_files()
    s = json.loads(f[MAIN]["ops/smoke/d20261222T160712Z.json"])
    s["lint_tries"] = 2
    f[MAIN]["ops/smoke/d20261222T160712Z.json"] = json.dumps(s)
    rep = triage.replay(DAY, Refs(f), [p for p in plants() if p["id"] == "smoke-retry"])
    assert [b["kind"] for b in rep["baseline"]] == ["retry"]
    assert rep["plants"][0]["result"] == "not applicable" and "already" in rep["plants"][0]["why"]
