"""Level 3.5 segment 1: bb ens, bb nbm and bb point follow the framed case's window (JC-80
follow-up), and show the coming night without a case. Offline: every fetch is stubbed."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from bb import casewindow, cli, ens, nbm, point

NOW = datetime(2026, 12, 8, 15, tzinfo=UTC)               # Tue 10:00 ET
TUE_S = datetime(2026, 12, 9, 0, tzinfo=UTC)               # Tue 7 pm ET
TUE_E = datetime(2026, 12, 9, 13, tzinfo=UTC)              # Wed 8 am ET


def _event(eid, station, lat, lon, start, end, var="air_temperature"):
    return {"id": eid, "variable": var, "statistic": "min", "threshold": {"op": "<", "units": "K", "value": 273.15},
            "place": {"kind": "station", "station": station, "lat": lat, "lon": lon, "name": station},
            "window": {"start_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "end_utc": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "tz": "America/New_York"}}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    from bb import config, net
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "t20261208T150000Z")
    monkeypatch.setenv("BLUEBIRD_CASE", "bos-tue")
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    net.reset_default(net.Session(None, use_cache=False, opener=lambda r, t: (_ for _ in ()).throw(AssertionError("network"))))
    yield tmp_path
    net.reset_default(None)


def _case(root, cid, evs):
    d = root / "cases" / cid
    d.mkdir(parents=True)
    (d / "question.json").write_text(json.dumps({"case": cid, "events": evs}))


def _rec(root, cid, command):
    for p in sorted((root / "cases" / cid / "data").glob("*.json")):
        r = json.loads(p.read_text())
        if r["command"] == command:
            return r
    raise AssertionError(f"no {command} record")


# ---- the helper -------------------------------------------------------------------------------

def test_window_is_union_of_matching_events_and_ignores_other_places(sandbox):
    _case(sandbox, "bos-tue", [_event("E1", "KBOS", 42.36, -71.01, TUE_S, TUE_E),
                               _event("E2", "KBOS", 42.36, -71.01, TUE_E, TUE_E + timedelta(hours=6)),
                               _event("E3", "KRDU", 35.88, -78.79, NOW, NOW + timedelta(hours=3))])
    places = __import__("bb.config", fromlist=["load"]).load("places")["places"]
    w = casewindow.window("bos-tue", "kbos", places["kbos"])
    assert (w.start, w.end, w.events) == (TUE_S, TUE_E + timedelta(hours=6), ("E1", "E2"))
    assert casewindow.default_place("bos-tue") == "kbos"
    assert casewindow.window("bos-tue", "khya", places["khya"]) is None


def test_no_case_or_scratch_means_coming_night(sandbox):
    assert casewindow.events(None) == [] and casewindow.events("scratch") == []
    assert casewindow.events("no-such-case") == []
    assert casewindow.default_place("no-such-case") is None


def test_temperature_only_skips_snow_events(sandbox):
    _case(sandbox, "bos-tue", [_event("S1", "KBOS", 42.36, -71.01, TUE_S, TUE_E, var="snowfall_amount")])
    places = __import__("bb.config", fromlist=["load"]).load("places")["places"]
    assert casewindow.window("bos-tue", "kbos", places["kbos"], temperature_only=True) is None
    assert casewindow.window("bos-tue", "kbos", places["kbos"]) is not None


def test_fhours_hourly_inside_window_never_before_now():
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    assert casewindow.fhours(init, TUE_S, TUE_E, 60) == list(range(12, 26))
    assert casewindow.fhours(init, NOW - timedelta(hours=5), NOW + timedelta(hours=2), 60, now=NOW) == [3, 4, 5]
    assert casewindow.fhours(init, TUE_S, TUE_E, 18) == list(range(12, 19))


# ---- the commands -----------------------------------------------------------------------------

def test_bb_ens_uses_case_window_and_case_place(sandbox, monkeypatch):
    _case(sandbox, "bos-tue", [_event("E1", "KBOS", 42.36, -71.01, TUE_S, TUE_E)])
    seen = {}

    def fake_geps(place, s, e):
        seen.update(lat=place["lat"], s=s, e=e)
        return {"source": "geps", "init_utc": "2026-12-08T00:00:00Z", "native_step_h": 3, "inst": {}, "period_min": {}}
    monkeypatch.setattr(ens, "pull_geps", fake_geps)
    assert cli.main(["ens", "--source", "geps"]) == 0
    assert (seen["s"], seen["e"], seen["lat"]) == (TUE_S, TUE_E, 42.3606)
    rec = _rec(sandbox, "bos-tue", "bb ens")
    assert rec["data"]["place"] == "kbos"
    assert rec["data"]["window"] == {"kind": "case", "events": ["E1"], "start_utc": "2026-12-09T00:00:00Z",
                                     "end_utc": "2026-12-09T13:00:00Z"}


def test_bb_ens_without_case_keeps_tonight(sandbox, monkeypatch):
    monkeypatch.setenv("BLUEBIRD_CASE", "scratch")
    seen = {}
    monkeypatch.setattr(ens, "pull_geps", lambda place, s, e: seen.update(s=s, e=e) or
                        {"source": "geps", "init_utc": None, "native_step_h": 3, "inst": {}, "period_min": {}})
    assert cli.main(["ens", "--source", "geps", "--place", "krdu"]) == 0
    assert (seen["s"], seen["e"]) == (datetime(2026, 12, 8, 23, tzinfo=UTC), datetime(2026, 12, 9, 13, tzinfo=UTC))
    assert _rec(sandbox, "scratch", "bb ens")["data"]["window"] == {"kind": "coming_night"}


def test_bb_nbm_case_window_fhours(sandbox, monkeypatch):
    _case(sandbox, "bos-tue", [_event("E1", "KBOS", 42.36, -71.01, TUE_S, TUE_E)])
    init = datetime(2026, 12, 8, 6, tzinfo=UTC)
    monkeypatch.setattr(nbm, "latest_cycle", lambda now, **k: nbm.Cycle(init))
    seen = {}

    class R:
        rows: tuple = ()
    monkeypatch.setattr(nbm, "pull_percentiles", lambda c, place, fh, pcts: seen.update(place=place, fh=fh) or R())
    assert cli.main(["nbm"]) == 0
    assert seen["place"] == "kbos"
    assert seen["fh"] == list(range(18, 32))           # 00Z Tue night .. 13Z, hourly from the 06Z run
    assert not _rec(sandbox, "bos-tue", "bb nbm")["gaps"]


def test_bb_nbm_window_past_limit_is_a_gap(sandbox, monkeypatch):
    far = TUE_S + timedelta(days=3)
    _case(sandbox, "bos-tue", [_event("E1", "KBOS", 42.36, -71.01, far, far + timedelta(hours=13))])
    monkeypatch.setattr(nbm, "latest_cycle", lambda now, **k: nbm.Cycle(datetime(2026, 12, 8, 6, tzinfo=UTC)))
    monkeypatch.setattr(nbm, "pull_percentiles", lambda *a: (_ for _ in ()).throw(AssertionError("no hours to pull")))
    assert cli.main(["nbm"]) == 0
    gaps = _rec(sandbox, "bos-tue", "bb nbm")["gaps"]
    assert any("past f060" in g for g in gaps) and any("no forecast hour" in g for g in gaps)


def test_bb_point_plans_to_case_end_and_pulls_window_hours(sandbox, monkeypatch):
    _case(sandbox, "bos-tue", [_event("E1", "KBOS", 42.36, -71.01, TUE_S, TUE_E)])
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    needs, jobs_seen = [], []

    def fake_plan(source, now, cycles, end, skip, exists=None):
        needs.append(end)
        return [point.Run(source, init)] if source == "hrrr" else []
    monkeypatch.setattr(point, "plan_runs", fake_plan)
    monkeypatch.setattr(point, "pull", lambda jobs, place, workers: jobs_seen.extend(jobs) or {"series": {}, "bytes": 0})
    assert cli.main(["point", "--source", "hrrr"]) == 0
    assert needs and set(needs) == {TUE_E}
    assert jobs_seen and all(fhs == list(range(12, 26)) for _, fhs, _ in jobs_seen)
    assert _rec(sandbox, "bos-tue", "bb point")["data"]["window"]["kind"] == "case"
