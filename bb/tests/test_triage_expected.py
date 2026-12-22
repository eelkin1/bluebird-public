""""""

import json
from datetime import datetime, timedelta, timezone

from bb import triage


class Refs:
    def __init__(self, files):
        self.data = files                       # {ref: {path: text}}

    def files(self, ref):
        return sorted(self.data.get(ref, {}))

    def read(self, ref, path):
        return self.data.get(ref, {}).get(path)


def cfg(**over):
    c = triage.settings()
    # the hourly Now refresh's stale check has its own tests (test_nowrefresh); off here so a fixture day
    # needn't carry a refresh record every few hours
    fl = {**c["flaws"], "now_refresh": {**c["flaws"]["now_refresh"], "from_utc": None}}
    return {**c, "start_date": "2026-12-20", "lookback_days": 2, "flaws": fl, **over}


MAIN, HB, WN = "origin/main", "origin/claude/heartbeat", "origin/wn3-cache"


def full_day(d="20261222", night="2026-12-22"):
    main = {f"ops/smoke/d{d}T160712Z.json": "{}", f"ops/runs/slots/da-{d}.json": "{}",
            f"plans/runs/c{d}T120530Z.json": "{}", f"watch/runs/m{d}T121230Z.json": "{}",
            f"ops/runs/watchdog/w{d}T052700Z.json": "{}", f"cases/morning-{d}/question.json": "{}"}
    if d == "20261220":                                                 # a Sunday: the look-ahead (level 4.5)
        main["ops/runs/slots/dl-20261220.json"] = "{}"
    for hhmm in ("1934", "2034", "2134", "2234", "2334"):
        main[f"ops/runs/ladder/{night}/ld-{d}-{hhmm}.json"] = "{}"
    return main


def test_a_clean_dry_run_day_has_nothing_missing():
    now = datetime(2026, 12, 23, 4, 30, tzinfo=timezone.utc)          # 11:30 pm ET on the 22nd
    refs = Refs({MAIN: {**full_day("20261220", "2026-12-20"), **full_day("20261221", "2026-12-21"), **full_day()},
                 HB: {f"ops/runs/slots/hb-2026122{i}.json": "{}" for i in (0, 1, 2)},
                 WN: {f"2026122{d}T{h:02d}Z/x.npz": "" for d in (0, 1, 2) for h in (0, 6, 12, 18)}})
    # the pre-shift slots of nights 20 and 21 are on the next dates
    refs.data[MAIN]["ops/runs/ladder/2026-12-20/ld-20261220-0034.json"] = "{}"
    refs.data[MAIN]["ops/runs/ladder/2026-12-21/ld-20261221-0034.json"] = "{}"
    rows = triage.expected(now, refs, cfg())
    assert [r.as_dict() for r in rows if r.status == "missing"] == []
    assert {r.run for r in rows} == {"smoke", "watch", "lookahead", "afternoon", "plans", "ladder", "wn3_fetch", "watchdog", "brief"}
    assert not any(r.slot == "ld-20261222-2334" for r in rows)      # not due until 00:24 ET


def test_missing_records_are_named():
    now = datetime(2026, 12, 23, 4, 30, tzinfo=timezone.utc)
    main = full_day()
    del main["ops/runs/ladder/2026-12-22/ld-20261222-2134.json"]
    del main["ops/smoke/d20261222T160712Z.json"]
    del main["watch/runs/m20261222T121230Z.json"]
    rows = triage.expected(now, Refs({MAIN: main}), cfg(start_date="2026-12-22"))
    miss = {(r.run, r.slot) for r in rows if r.status == "missing"}
    assert ("ladder", "ld-20261222-2134") in miss and ("smoke", "2026-12-22") in miss
    assert ("watch", "2026-12-22") in miss and ("wn3_fetch", "20261222T12Z") in miss
    assert ("afternoon", "2026-12-22") not in miss


def test_off_season_night_expects_no_ladder_but_a_recorded_shift_does():
    now = datetime(2027, 1, 13, 4, 30, tzinfo=timezone.utc)
    st = {"shifts": {"2027-01-12": "night"}, "grace_nights": []}
    main = {"ops/runs/dispatch/a20270112T212230Z.json": json.dumps(st)}
    rows = triage.expected(now, Refs({MAIN: main}), cfg(start_date="2027-01-11"))
    nights = {r.night for r in rows if r.run == "ladder"}
    assert nights == {"2027-01-12"}


def test_grace_tap_stops_expecting_later_slots():
    now = datetime(2026, 12, 23, 5, 30, tzinfo=timezone.utc)
    led = json.dumps({"kind": "outcome_call", "night": "2026-12-22", "called": True,
                      "tapped_utc": "2026-12-23T02:40:00Z", "checkpoint": "s"})        # 9:40 pm ET
    rows = triage.expected(now, Refs({MAIN: {"ledger/2026/12/22/a.jsonl": led}}), cfg(start_date="2026-12-22"))
    slots = [r.slot for r in rows if r.run == "ladder"]
    assert slots == ["ld-20261222-1934", "ld-20261222-2034", "ld-20261222-2134"]   # 9:34 ran before the 9:40 tap
    st = {"shifts": {}, "grace_nights": ["2026-12-22"]}
    rows = triage.expected(now, Refs({MAIN: {"ops/runs/dispatch/a.json": json.dumps(st)}}), cfg(start_date="2026-12-22"))
    assert not [r for r in rows if r.run == "ladder"]


def test_dst_change_keeps_wall_times():
    now = datetime(2027, 3, 15, 23, tzinfo=timezone.utc)
    rows = triage.expected(now, Refs({}), cfg(start_date="2027-03-13"))
    smoke = {r.slot: r.due_utc for r in rows if r.run == "smoke"}
    assert smoke["2027-03-13"].hour == 17 and smoke["2027-03-14"].hour == 16      # 11:07 + 90 min, EST then EDT


def test_plans_run_expected_daily_from_its_first_date():
    now = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    rows = [r for r in triage.expected(now, Refs({}), cfg(start_date="2026-12-11", lookback_days=5)) if r.run == "plans"]
    assert [r.slot for r in rows] == ["2026-12-13", "2026-12-14"]              # nothing before from_date
    assert rows[-1].due_utc == datetime(2026, 12, 14, 13, 35, tzinfo=timezone.utc)   # 7:05 ET + 90 min


def test_wn3_slots_past_the_cache_window_are_not_judged():
    """Fix t20261212T124720Z"""
    now = datetime(2026, 12, 23, 12, 47, tzinfo=timezone.utc)
    wn = {f"2026122{d}T{h:02d}Z/x.npz": "" for d in (1, 2, 3) for h in (0, 6, 12, 18)
          if datetime(2026, 12, 20 + d, h, tzinfo=timezone.utc) >= now - timedelta(hours=48)}
    rows = [r for r in triage.expected(now, Refs({WN: wn}), cfg(start_date="2026-12-20")) if r.run == "wn3_fetch"]
    assert [r.slot for r in rows if r.status == "missing"] == []
    assert "20261221T18Z" in {r.slot for r in rows}               # 42.8 h old: still judged


def test_wn3_age_limit_stays_inside_the_cache_window():
    from bb import config
    r = triage.settings()["runs"]["wn3_fetch"]
    assert r["due_after_init_h"] < r["max_age_h"] < int(config.load("wn3")["cache"]["keep_h"])


def test_weekly_until_and_disabled_runs(monkeypatch):
    from datetime import datetime, timezone
    from bb import triage
    cfg = {"tz": "America/New_York", "lookback_days": 8, "start_date": "2026-12-01", "runs": {
        "la": {"kind": "weekly", "weekday": 6, "local_time": "19:12", "due_minutes": 60, "ref": "r", "pattern": "dl-{date:%Y%m%d}"},
        "old": {"kind": "daily", "local_time": "07:12", "until_date": "2026-12-20", "ref": "r", "pattern": "hb-{date:%Y%m%d}"},
        "off": {"kind": "daily", "local_time": "07:12", "enabled": False, "ref": "r", "pattern": "x"}}}
    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    names = [(e.run, e.slot) for e in triage.expected(now, Refs({}), cfg)]
    assert ("la", "2026-12-20") in names and not any(n == "la" and k != "2026-12-20" for n, k in names)
    assert all(k <= "2026-12-20" for n, k in names if n == "old") and not any(n == "off" for n, _ in names)
