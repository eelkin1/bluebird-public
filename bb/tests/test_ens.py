"""bb.ens: native-step member selection, in-night period minima, own percentiles, GEPS subsample."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bb import cli, ens, grib, units

FIX = Path(__file__).parent / "fixtures" / "ens"
UTC = timezone.utc
INIT = datetime(2026, 11, 29, 12, tzinfo=UTC)
START = datetime(2026, 11, 29, 23, tzinfo=UTC)   # 18:00 EST
END = datetime(2026, 11, 30, 13, tzinfo=UTC)     # 08:00 EST


def test_night_fhours_native_three_hourly():
    assert ens.night_fhours(INIT, START, END, 3) == [12, 15, 18, 21, 24]  # 00Z ... 12Z


def test_night_window_matches_local_hours_and_dst():
    s, e = cli.night_window(datetime(2026, 11, 29, 21, tzinfo=UTC), "America/New_York", 18, 8)
    assert (s, e) == (START, END)
    s, e = cli.night_window(datetime(2027, 3, 13, 20, tzinfo=UTC), "America/New_York", 18, 8)
    assert s == datetime(2027, 3, 13, 23, tzinfo=UTC) and e == datetime(2027, 3, 14, 12, tzinfo=UTC)  # EDT by morning


def test_urls():
    assert ens.url("gefs", INIT, 12, "gep05").endswith("gefs.20261129/12/atmos/pgrb2sp25/gep05.t12z.pgrb2s.0p25.f012")
    assert ens.url("ecmwf", INIT, 12).endswith("20261129/12z/ifs/0p25/enfo/20261129120000-12h-enfo-ef.grib2")


def test_gefs_jobs_use_instant_and_only_in_night_tmin():
    text = (FIX / "gefs_gep01_sp25_t12z_f012.idx").read_text()
    s = {"members": ["gep01"], "instant": {"var": "TMP", "level": "2 m above ground"},
         "period_min": {"var": "TMIN", "level": "2 m above ground"}, "bucket": "https://x", "path": "{mem}{f3}"}
    cfg = {"sources": {"gefs": s}}
    jobs = ens.gefs_jobs(INIT, [12], START, END, {("gep01", 12): text}, cfg)
    assert [(j[1], j[4].var) for j in jobs] == [("instant", "TMP")]  # TMIN 6-12 = 18Z-00Z reaches before 23Z
    late = text.replace("12 hour fcst", "18 hour fcst").replace("6-12 hour min", "12-18 hour min")
    jobs = ens.gefs_jobs(INIT, [18], START, END, {("gep01", 18): late}, cfg)
    assert [j[1] for j in jobs] == ["instant", "min12-18"]  # 00Z-06Z is inside the night


def test_ecmwf_jobs_50_members_and_in_night_mn2t3():
    text = (FIX / "ecmwf_enfo_t12z_12h.index").read_text()
    jobs = ens.ecmwf_jobs(INIT, [12], START, END, {12: text})
    inst = [j for j in jobs if j[1] == "instant"]
    assert len(inst) == 50 and len({j[0] for j in inst}) == 50
    assert all(j[4].nbytes > 100_000 for j in inst)
    assert not [j for j in jobs if j[1] != "instant"]  # mn2t3 09Z-12Z... ends 00Z: starts 21Z, outside
    jobs15 = ens.ecmwf_jobs(INIT, [15], START, END, {15: text.replace('"step": "12"', '"step": "15"')})
    assert len([j for j in jobs15 if j[1] == "min12-15"]) == 50


def test_parse_geps_keeps_native_three_hour_times_only():
    text = (FIX / "openmeteo_geps_20261129.json").read_text()
    s, e = datetime(2026, 11, 29, 0, tzinfo=UTC), datetime(2026, 11, 29, 12, tzinfo=UTC)
    m = ens.parse_geps(text, s, e)
    assert len(m) == 21 and "control" in m
    times = sorted(m["member01"])
    assert times == [f"2026-11-29T{h:02d}:00:00Z" for h in (0, 3, 6, 9, 12)]
    assert m["member01"]["2026-11-29T00:00:00Z"] == pytest.approx(units.to_si(9.8, "degC", "temperature"))


def test_summarize_percentiles_minima_fractions():
    k31 = units.f_to_k(31)
    inst = {f"m{i}": {"t1": 270.0 + i, "t2": 268.0 + i} for i in range(10)}
    pmin = {"m0": [265.0]}
    s = ens.summarize(inst, pmin, [10, 50, 90], {"le_31f": k31})
    assert s["rows"][0]["valid_utc"] == "t1" and s["rows"][0]["members"] == 10
    assert s["rows"][0]["p50_k"] == pytest.approx(274.5)
    assert s["member_min_k"]["m0"] == 265.0 and s["member_min_k"]["m3"] == 271.0
    # minima 265, 269..277: k31 = 272.59 -> m0, m1(269), m2(270), m3(271), m4(272) = 5 of 10
    assert s["night_min"]["frac_le"]["le_31f"] == 0.5


def test_pull_grib_ecmwf_offline_with_byte_cap():
    text = (FIX / "ecmwf_enfo_t12z_12h.index").read_text()

    def getter(u, rng):
        if u.endswith(".index"):
            f = int(u.split("-")[-3].rstrip("h"))
            return text.replace('"step": "12"', f'"step": "{f}"').encode()
        a, b = rng.split("=")[1].split("-")
        return b"GRIB" + b"\0" * (int(b) - int(a) - 3)

    def decode(msg, lat, lon):
        return grib.PointValue(270.0 + len(msg) % 7, lat, lon, 10.0, "2t", "K", "202611300000")

    with pytest.raises(ens.OverBudget):
        ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter, decode=decode, max_bytes=10)
    r = ens.pull_grib("ecmwf", INIT, START, END, {"lat": 36, "lon": -79}, getter=getter, decode=decode)
    assert r["native_step_h"] == 3 and r["fhours"] == [12, 15, 18, 21, 24] and len(r["inst"]) == 50


# ----- GEPS run time from Open-Meteo metadata (level 2.3 segment 1) ---------------------
META = (FIX / "openmeteo_geps_meta_20261130.json").read_text()
GEPS = (FIX / "openmeteo_geps_20261129.json").read_text()


def _meta(init_ts: int) -> str:
    import json as _j
    d = _j.loads(META)
    d["last_run_initialisation_time"] = init_ts
    return _j.dumps(d)


def test_parse_geps_meta_names_the_run():
    m = ens.parse_geps_meta(META)
    assert m["init_utc"] == "2026-11-30T00:00:00Z"
    assert m["available_utc"] == "2026-11-30T08:09:39Z"


def test_parse_geps_meta_rejects_missing_init():
    with pytest.raises(ValueError):
        ens.parse_geps_meta('{"data_end_time": 1}')


def _getter(metas):
    calls = []

    def g(u, _r):
        calls.append(u)
        return (metas.pop(0) if "meta.json" in u else GEPS).encode()
    return g, calls


S29, E29 = datetime(2026, 11, 29, 0, tzinfo=UTC), datetime(2026, 11, 29, 12, tzinfo=UTC)


def test_pull_geps_stamps_init_when_run_is_stable():
    g, calls = _getter([META, META])
    out = ens.pull_geps({"lat": 36.0, "lon": -78.94}, S29, E29, getter=g)
    assert out["init_utc"] == "2026-11-30T00:00:00Z" and "gap" not in out
    assert len(out["inst"]) == 21 and len(calls) == 3


def test_pull_geps_retries_when_run_changes_mid_pull():
    new = _meta(1795996800 + 12 * 3600)
    g, calls = _getter([META, new, new, new])
    out = ens.pull_geps({"lat": 36.0, "lon": -78.94}, S29, E29, getter=g)
    assert out["init_utc"] == "2026-11-30T12:00:00Z" and len(calls) == 6


def test_pull_geps_gap_when_run_never_settles():
    t = 1795996800
    g, _ = _getter([_meta(t), _meta(t + 1), _meta(t + 2), _meta(t + 3)])
    out = ens.pull_geps({"lat": 36.0, "lon": -78.94}, S29, E29, getter=g)
    assert out["init_utc"] is None and "run changed" in out["gap"]
    assert len(out["inst"]) == 21  # members still returned, flagged


def test_pull_geps_gap_when_meta_unreadable():
    g, _ = _getter(['{"x": 1}'])
    out = ens.pull_geps({"lat": 36.0, "lon": -78.94}, S29, E29, getter=g)
    assert out["init_utc"] is None and "metadata unreadable" in out["gap"]


def test_geps_is_marked_live_only_for_the_backtest():
    assert ens._src("geps")["backtest"] is False


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    import json as _j  # noqa: F401
    from bb import config, net
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("BLUEBIRD_RUN_ID", "t20261129T000000Z")
    monkeypatch.setenv("BLUEBIRD_CASE", "test-case")
    net.reset_default(net.Session(None, use_cache=False, opener=lambda r, t: (_ for _ in ()).throw(AssertionError("network"))))
    yield tmp_path
    net.reset_default(None)


@pytest.mark.parametrize("init,gap", [("2026-11-29T00:00:00Z", None), (None, "geps: run changed during the pull (a -> b)")])
def test_bb_ens_geps_gap_only_when_run_unknown(sandbox, monkeypatch, capsys, init, gap):
    import json as _j
    raw = {"source": "geps", "init_utc": init, "native_step_h": 3,
           "inst": ens.parse_geps(GEPS, S29, E29), "period_min": {}}
    if gap:
        raw["gap"] = gap
    monkeypatch.setattr(ens, "pull_geps", lambda place, s, e: raw)
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 11, 28, 20, tzinfo=UTC))
    assert cli.main(["ens", "--source", "geps"]) == 0
    rec = _j.loads(next((sandbox / "cases" / "test-case" / "data").glob("*.json")).read_text())
    geps_gaps = [g for g in rec["gaps"] if g.startswith("geps")]
    assert geps_gaps == ([gap] if gap else [])
    if init:
        assert rec["model_run_utc"].startswith("2026-11-29T00:00")


def test_geps_days_reach_the_window_end():
    # Level 3.5: the request was fixed at 3 days, so a Friday window asked on Tuesday came back empty.
    now = datetime(2026, 12, 8, 17, tzinfo=UTC)
    assert ens.geps_days(datetime(2026, 12, 12, 18, tzinfo=UTC), now) == 6   # one day of margin
    assert ens.geps_days(datetime(2026, 12, 9, 13, tzinfo=UTC), now) == 3
    assert ens.geps_days(datetime(2027, 1, 30, tzinfo=UTC), now) == 16
    assert "forecast_days=6" in ens.geps_url({"lat": 35.9, "lon": -78.8}, end=datetime(2026, 12, 12, 18, tzinfo=UTC), now=now)
