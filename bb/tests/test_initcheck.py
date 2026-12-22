"""bb initcheck (level 3.4 seg 4)"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import cli, config, initcheck, point

FIX = json.loads((Path(__file__).parent / "fixtures" / "initcheck" / "kville_20261207T18Z.json").read_text())["data"]
FLAG = config.load("initcheck")["flag_delta_k"]
NOW = datetime(2026, 12, 7, 19, 17, tzinfo=timezone.utc)
V = datetime(2026, 12, 7, 18, tzinfo=timezone.utc)


def rebuilt_models():
    a, s = FIX["analysis"], FIX["station_report"]
    out = []
    for r in FIX["models"]:
        out.append({k: r[k] for k in ("label", "source", "init_utc", "fhour")} | {
            "at_point": {"t2m_k": a["t2m_k"] + r["t_err_anl_k"], "td2m_k": a["td2m_k"] + r["td_err_anl_k"]},
            "at_station": {"t2m_k": s["t2m_k"] + r["t_err_stn_k"], "td2m_k": s["td2m_k"] + r["td_err_stn_k"]}})
    return out


def test_live_check_replays_flags_and_closest():
    res = initcheck.compare(FIX["analysis"], FIX["station_report"], rebuilt_models(), FLAG)
    assert [r["flag"] for r in res["models"]] == [r["flag"] for r in FIX["models"]] == [False, True, True, True]
    assert res["closest"] == "hrrr 20261207T17Z"
    for got, want in zip(res["models"], FIX["models"]):
        assert got["t_err_anl_k"] == pytest.approx(want["t_err_anl_k"], abs=0.011)


def test_flag_needs_both_references_and_same_direction():
    anl, stn = {"t2m_k": 280.0, "td2m_k": 270.0}, {"t2m_k": 280.0, "td2m_k": 270.0}

    def m(tp, ts):
        return {"label": "x", "source": "hrrr", "init_utc": "", "fhour": 1,
                "at_point": {"t2m_k": tp, "td2m_k": 270.0}, "at_station": {"t2m_k": ts, "td2m_k": 270.0}}
    flag = lambda tp, ts, a=anl, s=stn: initcheck.compare(a, s, [m(tp, ts)], FLAG)["models"][0]["flag"]
    assert flag(281.2, 281.2) is True            # 2.16 °F warm against both
    assert flag(281.2, 280.5) is False           # off from only one
    assert flag(281.2, 278.8) is False           # opposite directions: the references disagree
    assert flag(281.0, 281.0) is False           # 1.8 °F: inside 2 °F
    assert flag(281.2, 281.2, s=None) is False   # no station: never flagged on one reference


def test_dew_point_is_reported_not_flagged():
    anl = stn = {"t2m_k": 280.0, "td2m_k": 270.0}
    r = initcheck.compare(anl, stn, [{"label": "x", "source": "rrfs", "init_utc": "", "fhour": 2,
                                      "at_point": {"t2m_k": 280.0, "td2m_k": 275.0}}], FLAG)["models"][0]
    assert r["td_err_anl_k"] == 5.0 and r["flag"] is False


def test_nearest_station_report_within_tolerance():
    rows = [{"valid_utc": "2026-12-07T16:51:00Z", "t2m_k": 1.0}, {"valid_utc": "2026-12-07T17:51:00Z", "t2m_k": 2.0},
            {"valid_utc": "2026-12-07T18:05:00Z", "t2m_k": None}]
    assert initcheck.nearest_report(rows, V, 40)["t2m_k"] == 2.0
    assert initcheck.nearest_report(rows[:1], V, 40) is None


@pytest.fixture
def fetchers(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    calls = {"anl": [], "pull_places": []}

    def anl_point(kind, valid, lat, lon, getter=None):
        calls["anl"].append((kind, valid))
        if kind == "rtma" and valid > V:
            raise OSError("not yet")
        return {"kind": kind, "valid_utc": valid.strftime("%Y%m%d%H00"), "t2m_k": 295.0, "td2m_k": 283.0, "grid_km": 1.0}

    def asos(key, start, end, getter=None, **k):
        return {"rows": [{"valid_utc": "2026-12-07T17:51:00Z", "t2m_k": 296.0, "td2m_k": 283.0}]}

    def plan_runs(src, now, count, need_valid, exists=None, max_back_h=12):
        inits = [datetime(2026, 12, 7, h, tzinfo=timezone.utc) for h in (18, 17, 16)]
        return [point.Run(src, i) for i in inits][:count]

    def pull(jobs, place, getter=None):
        calls["pull_places"].append(place["lat"])
        return {"series": {r.label: {"source": r.source, "init_utc": r.init.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                     "rows": [{"fhour": f[0], "t2m_k": 295.5, "td2m_k": 283.5}]}
                           for r, f, _ in jobs}}
    monkeypatch.setattr(initcheck.analysis, "point", anl_point)
    monkeypatch.setattr(initcheck.obs, "asos", asos)
    monkeypatch.setattr(initcheck.point, "plan_runs", plan_runs)
    monkeypatch.setattr(initcheck.point, "pull", pull)
    return calls


def test_gather_uses_newest_analysis_and_runs_started_before_it(fetchers):
    d, gaps = initcheck.gather("kville", "krdu", NOW)
    assert gaps == [] and d["valid_utc"] == "2026-12-07T18:00:00Z"
    assert [(r["label"], r["fhour"]) for r in d["models"]] == [
        ("hrrr 20261207T17Z", 1), ("hrrr 20261207T16Z", 2), ("rrfs 20261207T17Z", 1), ("rrfs 20261207T16Z", 2)]
    assert len(fetchers["pull_places"]) == 2            # point and station read separately
    assert d["flagged"] == []


def test_same_place_reads_models_once_and_run_writes_record(fetchers, tmp_path):
    code, text = initcheck.run("krdu", "krdu", "c1", NOW)
    assert code == 0 and len(fetchers["pull_places"]) == 1
    assert "closest to observed now:" in text and "°F" in text
    rec = json.loads(next((tmp_path / "cases" / "c1" / "data").glob("*.json")).read_text())
    assert rec["data"]["models"][0]["t_err_anl_k"] == 0.5


def test_no_analysis_is_a_gap(fetchers, monkeypatch):
    monkeypatch.setattr(initcheck.analysis, "point", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    d, gaps = initcheck.gather("krdu", "krdu", NOW)
    assert d["analysis"] is None and any("rtma" in g for g in gaps) and any("urma" in g for g in gaps)


def test_apply_is_the_night_check_and_unknown_place(capsys, monkeypatch):
    from bb import initcheck
    monkeypatch.setattr(initcheck, "apply_main", lambda night: 7)   # level 4.1: --apply is the 9:45 pm check
    assert cli.main(["initcheck", "--apply", "--night", "2027-01-14"]) == 7
    assert cli.main(["initcheck", "--place", "atlantis"]) == 2


def test_hook_refuses_apply_for_seats_and_allows_the_check():
    import importlib.util
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("sp_ic", root / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    policy = sp.load_policy()
    row = policy["seats"]["observations-analyst"]
    sp.check_bash("observations-analyst", row, policy, {"command": "uv run --frozen bb initcheck --point kville --case c1"})
    with pytest.raises(sp.Deny):
        sp.check_bash("observations-analyst", row, policy, {"command": "uv run --frozen bb initcheck --apply"})
