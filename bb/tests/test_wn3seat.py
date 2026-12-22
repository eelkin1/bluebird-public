import pytest
"""bb wn3 point / trend (W-N2 segment 6): read the cache and guidance history, print with code."""
from datetime import datetime, timezone

from bb import config, wn3cache, wn3fetch, wn3seat
from bb.tests import wn3_synth as syn
from bb.tests.test_wn3fetch import FetchFake, _case, _repo

@pytest.fixture(autouse=True)
def _krdu_only(monkeypatch):
    """The synthetic store covers North Carolina only; KBOS, KHYA and KEWR joined the real fetch
    places in level 4.4a (JC-139; multi-place reads are tested in test_wn3_multiplace.py)."""
    from bb import config as _c
    monkeypatch.setitem(_c.load("wn3")["fetch"], "places", ["krdu"])


UTC = timezone.utc


def _cache(tmp_path, monkeypatch, cases=None):
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    files, _ = syn.build(init, real_layout=True)
    work, _ = _repo(tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    rep = wn3fetch.run(datetime(2026, 12, 8, 20, 30, tzinfo=UTC), repo=work, session=FetchFake(files),
                       run_id="w20261208T203000Z", cases_root=cases or tmp_path / "none")
    return wn3cache.load(work), rep


def test_point_station_and_surface(tmp_path, monkeypatch):
    cache, _ = _cache(tmp_path, monkeypatch)
    d, gaps, init = wn3seat.point_data(cache, "krdu", "station", 3)
    assert gaps == [] and init == datetime(2026, 12, 8, 12, tzinfo=UTC)
    assert d["rows"][0]["lead_h"] == 11 and len(d["rows"]) == 14
    lines = wn3seat.point_lines(d)
    assert lines[0].startswith("WN3 12Z station-head 2 m temperature at krdu")
    assert "°F" in lines[2] and lines[-1].startswith("Includes Google DeepMind WeatherNext 3")
    d, gaps, _ = wn3seat.point_data(cache, "krdu", "surface", 6)
    assert [r["lead_h"] for r in d["rows"]][:3] == [1, 7, 13]        # sub-sampled native hours
    text = "\n".join(wn3seat.point_lines(d))
    assert "mph" in text and "%" in text


def test_point_gap_for_unfetched_place(tmp_path, monkeypatch):
    cache, _ = _cache(tmp_path, monkeypatch)
    d, gaps, init = wn3seat.point_data(cache, "kbos", "station", 3)
    assert init is None and "fetched only for krdu" in gaps[0]


def test_trend_shows_wn3_only(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    _case(cases, "rdu-tonight", "2026-12-09T00:00:00Z", "2026-12-09T12:00:00Z")
    _cache(tmp_path, monkeypatch, cases)
    d, gaps = wn3seat.trend_data("rdu-tonight", "E1", 6, datetime(2026, 12, 8, 21, tzinfo=UTC))
    assert gaps == [] and list(d["systems"]) == ["wn3"] and len(d["systems"]["wn3"]["runs"]) == 1
    d, gaps = wn3seat.trend_data("rdu-tonight", "E1", 6, datetime(2026, 12, 20, tzinfo=UTC))
    assert "no WN3 record yet" in gaps[0]


def test_cli_routes_seat_commands(monkeypatch, capsys):
    from bb import wn3cli
    monkeypatch.delenv("BLUEBIRD_CASE", raising=False)
    assert wn3cli.main(["point", "krdu"]) == 2          # no case named
    assert wn3cli.main(["trend", "--event", "E1"]) == 2


def _surface_cache(cloud, wind10, wind100):
    import numpy as np
    from bb import wn3
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    n = len(cloud)
    s = wn3.PointSeries("krdu", init, np.arange(1, n + 1))
    for var, base in (("total_cloud_cover", cloud), ("low_cloud_cover", cloud), ("wind_speed_10m", wind10),
                      ("wind_speed_100m", wind100)):
        b = np.array(base, float)
        s.values[f"{var}_p10"], s.values[f"{var}_p50"], s.values[f"{var}_p90"] = b * 0.8, b, np.minimum(b * 1.3, 100)
    c = wn3cache.Cache()
    c.products[("20261208T12Z", "krdu", "surface")] = s
    return c


def test_cloud_arrival_and_clearing_on_native_hours():
    cloud = [0.1] * 5 + [0.8] * 6 + [0.2] * 10              # leads 1-5 clear, 6-11 cloudy, 12+ clear
    d, gaps, _ = wn3seat.cloud_data(_surface_cache(cloud, [5.0] * 21, [9.0] * 21), "krdu")
    c = d["cloud"]["total_cloud_cover"]
    assert gaps == [] and c["p50"]["arrives_utc"] == "2026-12-08T18:00:00Z"   # lead 6
    assert c["p50"]["clears_utc"] == "2026-12-09T00:00:00Z"                   # lead 12
    assert c["p90"]["arrives_utc"] == "2026-12-08T18:00:00Z"
    lines = wn3seat.cloud_lines(d)
    assert "not a crossing time" in lines[0] and any("Tue 13:00" in ln for ln in lines)   # 18Z = 1 pm ET


def test_wind_drop_off_needs_two_calm_hours():
    w10 = [4.0] * 6 + [2.0] + [3.0] + [2.0, 1.5, 1.0] + [1.0] * 5
    d, _, _ = wn3seat.wind_data(_surface_cache([0.2] * 16, w10, [8.0] * 16), "krdu")
    assert d["wind"]["p50"]["drops_utc"] == "2026-12-08T21:00:00Z"            # lead 9, not the lone lead 7
    assert d["wind"]["p50"]["ratio_10_100"] == 0.25
    assert "mph" in "\n".join(wn3seat.wind_lines(d))


def test_compare_lines_up_the_newest_run_per_system(tmp_path, monkeypatch):
    import json
    from bb import events, guidance
    cases = tmp_path / "cases"
    _case(cases, "rdu-tonight", "2026-12-09T00:00:00Z", "2026-12-09T12:00:00Z")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    ev = events.parse(json.loads((cases / "rdu-tonight/question.json").read_text())["events"][0])
    sig = guidance.signature(ev)
    d = tmp_path / "ledger/guidance/2026/12/08"
    d.mkdir(parents=True)
    recs = [("baseline", "2026-12-08T12:00:00Z", 0.30), ("ecmwf", "2026-12-08T00:00:00Z", 0.25),
            ("wn3", "2026-12-08T06:00:00Z", 0.10), ("wn3", "2026-12-08T12:00:00Z", 0.20)]
    (d / "w1.jsonl").write_text("".join(json.dumps({"sig": sig, "system": s, "cycle_utc": c, "p": p,
                                                    "recorded_utc": c, "pcts": None}) + "\n" for s, c, p in recs))
    out, gaps = wn3seat.compare_data("rdu-tonight", "E1", datetime(2026, 12, 8, 21, tzinfo=UTC))
    assert gaps == [] and [r["system"] for r in out["rows"]] == ["baseline", "ecmwf", "wn3"]
    assert out["rows"][-1]["p"] == 0.20 and out["wn3_minus_baseline"] == -0.1
    assert any("-10 points" in ln for ln in wn3seat.compare_lines(out))


# ---- level 4.4b: bb wn3 precip and bb wn3 runs ---------------------------------------------------

def _rain_cache(p50):
    import numpy as np
    from bb import wn3
    c = _surface_cache([0.5] * len(p50), [3.0] * len(p50), [6.0] * len(p50))
    s = c.products[("20261208T12Z", "krdu", "surface")]
    b = np.array(p50, float)
    s.values["total_precipitation_1hr_p10"] = b * 0.2
    s.values["total_precipitation_1hr_p50"] = b
    s.values["total_precipitation_1hr_p90"] = b * 3
    return c


def test_precip_onset_end_and_total_on_native_hours():
    # leads 1-3 dry, 4-7 wet (p50 0.25 mm/h), 8+ dry; p90 = 3x so it turns wet at lead 2 (0.0001 x 3)
    p50 = [0.0, 0.0001, 0.0, 0.00025, 0.00025, 0.00025, 0.00025, 0.0, 0.0, 0.0]
    d, gaps, _ = wn3seat.precip_data(_rain_cache(p50), "krdu")
    p = d["precip"]
    assert gaps == [] and p["p50"]["onset_utc"] == "2026-12-08T16:00:00Z"      # lead 4
    assert p["p50"]["end_utc"] == "2026-12-08T19:00:00Z" and p["p50"]["wet_hours"] == 4   # lead 7
    assert p["p90"]["onset_utc"] == "2026-12-08T14:00:00Z"                      # wetter side starts earlier
    assert p["p10"]["onset_utc"] is None
    assert abs(d["sum_p50_m"] - 0.0011) < 1e-9 and d["unevaluated"] is False
    text = "\n".join(wn3seat.precip_lines(d))
    assert "percentiles don't add" in text and "in" in text and "not within window" in text


def test_precip_flags_the_unevaluated_range():
    d, _, _ = wn3seat.precip_data(_rain_cache([0.0005, 0.003, 0.0005]), "krdu")   # p90 9 mm in an hour
    assert d["unevaluated"] is True and "unevaluated range" in "\n".join(wn3seat.precip_lines(d))


def test_runs_lists_cycles_arrival_and_lateness():
    from datetime import timedelta
    c = _surface_cache([0.1] * 3, [3.0] * 3, [6.0] * 3)
    init = datetime(2026, 12, 8, 12, tzinfo=UTC)
    c.arrivals = {int(init.timestamp()): [int((init + timedelta(hours=10)).timestamp()), 0]}   # target +7h45
    s2 = c.products[("20261208T12Z", "krdu", "surface")]
    c.products[("20261208T13Z", "krdu", "surface")] = s2
    d, gaps = wn3seat.runs_data(c, init + timedelta(hours=12))
    by = {r["init_utc"]: r for r in d["rows"]}
    assert gaps == [] and by["2026-12-08T12:00:00Z"]["kind"] == "main" and by["2026-12-08T12:00:00Z"]["late"] is True
    assert by["2026-12-08T13:00:00Z"]["kind"] == "interim" and by["2026-12-08T13:00:00Z"]["seen_utc"] is None
    assert d["member_layer"] is False and "member layer off" in "\n".join(wn3seat.runs_lines(d))
    assert wn3seat.runs_data(wn3cache.Cache(), init)[1] == ["no WN3 cycle stored in the cache"]


def test_cross_is_the_highest_hour_and_says_so(tmp_path, monkeypatch):
    """"""
    cache, _ = _cache(tmp_path, monkeypatch)
    d0, _, _ = wn3seat.point_data(cache, "krdu", "station", 1)
    mids = [r["station_head_temperature_2m_p50"] for r in d0["rows"]]
    thr = sorted(mids)[len(mids) // 2]
    start = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)
    d, gaps, _ = wn3seat.cross_data(cache, "krdu", thr, ["00:00", "02:00", "12:00"], start)
    pts = {p["by_local"]: p for p in d["points"]}
    assert set(pts) == {"00:00", "02:00"} and any("12:00" in g for g in gaps)
    assert 0 < pts["00:00"]["p_max_hour"] <= pts["02:00"]["p_max_hour"] < 1
    assert "not a true first crossing" in d["label"]
    text = "\n".join(wn3seat.cross_lines(d))
    assert "not a true first crossing" in text and "°F" in text and "%" in text
