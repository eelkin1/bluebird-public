"""bb.point: idx field selection on recorded idx files, cycle planning, night hours, rows."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from bb import grib, net, point, units
from bb.point import Run

FIX = Path(__file__).parent / "fixtures" / "point"
UTC = timezone.utc
FULL = ["t2m_k", "td2m_k", "u10_ms", "v10_ms", "gust_ms", "tcdc_pct", "lcdc_pct", "apcp_kgm2",
        "csnow", "cfrzr", "cicep", "crain"]
PLACE = {"lat": 36.0019, "lon": -78.9403, "tz": "America/New_York"}


def idx(name):
    return grib.parse_idx((FIX / name).read_text())


@pytest.mark.parametrize("name", ["hrrr_t12z_f06.idx", "rrfs_t12z_f006.idx", "refs_m001_t12z_f006.idx"])
def test_every_field_found_in_each_source(name):
    ents, missing = point.entries_for(idx(name), 6, FULL)
    assert missing == []
    assert ents["apcp_kgm2"].forecast == "5-6 hour acc fcst"   # the one-hour window, not 0-6
    assert ents["tcdc_pct"].forecast == "6 hour fcst"           # instant, not the 5-6 h average
    assert ents["t2m_k"].level == "2 m above ground"


def test_missing_field_reported():
    _, missing = point.entries_for(idx("hrrr_t12z_f06.idx"), 7, ["t2m_k"])
    assert missing == ["t2m_k"]


def test_urls():
    t = datetime(2026, 11, 29, 12, tzinfo=UTC)
    assert point.url(Run("hrrr", t), 6).endswith("hrrr.20261129/conus/hrrr.t12z.wrfsfcf06.grib2")
    assert point.url(Run("rrfs", t), 6).endswith("rrfs.20261129/12/rrfs.t12z.2dfld.3km.f006.conus.grib2")
    assert point.url(Run("refs", t, 3), 6).endswith(
        "rrfsens.20261129/12/m003/rrfs.t12z.m003.2dfldnomads.3km.f006.conus.grib2")


def test_max_fhour_by_cycle():
    syn, hourly = datetime(2026, 11, 29, 18, tzinfo=UTC), datetime(2026, 11, 29, 19, tzinfo=UTC)
    assert point.max_fhour("hrrr", syn) == 48 and point.max_fhour("hrrr", hourly) == 18
    assert point.max_fhour("refs", syn) == 60 and point.max_fhour("refs", hourly) == -1


def test_plan_runs_lagged_hrrr_skips_runs_that_end_before_the_night():
    now = datetime(2026, 11, 29, 21, 7, tzinfo=UTC)
    end = datetime(2026, 11, 30, 13, tzinfo=UTC)
    runs = point.plan_runs("hrrr", now, 2, end, skip_newest=1, exists=lambda u: True)
    # 20Z (f17) is newest and skipped; 19Z (f18) and 18Z (48 h) follow
    assert [r.init.hour for r in runs] == [19, 18]
    # 20Z's last file not posted yet: 19Z is newest; 13-17Z stop at f18 before 13Z
    runs = point.plan_runs("hrrr", now, 2, end, skip_newest=1, exists=lambda u: "t20z" not in u)
    assert [r.init.hour for r in runs] == [18, 12]


def test_plan_runs_refs_members_and_missing_files():
    now = datetime(2026, 11, 29, 21, 7, tzinfo=UTC)
    end = datetime(2026, 11, 30, 13, tzinfo=UTC)
    runs = point.plan_runs("refs", now, 1, end, exists=lambda u: "t18z" not in u)
    assert {r.init.hour for r in runs} == {12} and [r.member for r in runs] == [1, 2, 3, 4, 5]


def test_window_fhours_evening_night():
    init = datetime(2026, 11, 29, 19, tzinfo=UTC)
    fh = point.window_fhours(init, "America/New_York", 18, 8, init, 18)
    assert fh[0] == 4 and fh[-1] == 18  # 23Z (18:00 EST) to 13Z (08:00 EST)
    assert fh == list(range(4, 19))


def test_window_fhours_mid_night_starts_now_and_short_run_is_empty():
    init = datetime(2026, 11, 30, 3, tzinfo=UTC)
    now = datetime(2026, 11, 30, 5, 30, tzinfo=UTC)
    assert point.window_fhours(init, "America/New_York", 18, 8, now, 18)[0] == 3
    assert point.window_fhours(init, "America/New_York", 18, 8, now, 5) == []


def test_window_fhours_across_the_2027_dst_change():
    init = datetime(2027, 3, 13, 18, tzinfo=UTC)
    fh = point.window_fhours(init, "America/New_York", 18, 8, init, 48)
    zone = ZoneInfo("America/New_York")
    first = (init + timedelta(hours=fh[0])).astimezone(zone)
    last = (init + timedelta(hours=fh[-1])).astimezone(zone)
    assert (first.hour, last.hour) == (18, 8)
    assert len(fh) == 14  # one hour shorter than a normal 15-hour night; no hour invented


def test_to_rows_si_wind_precip_ptype():
    raw = {5: {"valid": "202611300000", "t2m_k": 270.0, "u10_ms": 3.0, "v10_ms": 4.0, "tcdc_pct": 80.0,
               "apcp_kgm2": 1.5, "csnow": 1.0, "crain": 0.0, "cfrzr": 0.0, "cicep": 0.0},
           6: {"valid": "202611300100", "t2m_k": 269.5, "u10_ms": 0.0, "v10_ms": 0.0, "tcdc_pct": 100.0,
               "apcp_kgm2": 0.0, "csnow": 0.0, "crain": 0.0, "cfrzr": 1.0, "cicep": 0.0}}
    rows = point.to_rows(raw)
    assert rows[0]["wind10m_ms"] == 5.0 and rows[0]["cloud_total"] == 0.8
    assert rows[0]["precip_1h_m"] == pytest.approx(0.0015) and rows[0]["ptype"] == ["snow"]
    assert rows[1]["ptype"] == ["freezing rain"] and rows[1]["valid_utc"] == "2026-11-30T01:00:00Z"


class FakeGetter:
    def __init__(self):
        self.text = (FIX / "hrrr_t12z_f06.idx").read_text().replace("6 hour fcst", "{F} hour fcst").replace(
            "5-6 hour acc", "{P}-{F} hour acc")

    def __call__(self, u, rng):
        if u.endswith(".idx"):
            f = int(u.split("wrfsfcf")[1][:2])
            return self.text.replace("{F}", str(f)).replace("{P}", str(f - 1)).encode()
        a, b = rng.split("=")[1].split("-")
        return b"GRIB" + b"\0" * (int(b) - int(a) - 3)


def fake_decode(msg, lat, lon):
    return grib.PointValue(272.0, lat, lon, 1.2, "x", "K", "202611300000")


def test_pull_checks_bytes_before_fetching():
    g = FakeGetter()
    with pytest.raises(point.OverBudget, match="cap"):
        point.pull([(Run("hrrr", datetime(2026, 11, 29, 12, tzinfo=UTC)), [5, 6], FULL)], PLACE,
                   getter=g, max_bytes=1_000_000, decode=fake_decode)


def test_pull_temp_set():
    g = FakeGetter()
    r = point.pull([(Run("hrrr", datetime(2026, 11, 29, 12, tzinfo=UTC)), [5, 6], ["t2m_k", "td2m_k"])], PLACE,
                   getter=g, workers=1, decode=fake_decode)
    s = r["series"]["hrrr 20261129T12Z"]
    assert s["native_step_h"] == 1 and len(s["rows"]) == 2 and r["messages"] == 4
    assert s["rows"][0]["t2m_k"] == 272.0


def test_pull_missing_hour_is_a_gap_not_a_crash():
    """Level 3.4 seg 10b: one run-hour's .idx answering 404 drops that hour and is named."""
    import urllib.error

    g = FakeGetter()

    def getter(u, rng):
        if u.endswith(".idx") and "wrfsfcf06" in u:
            raise urllib.error.HTTPError(u, 404, "Not Found", None, None)
        return g(u, rng)

    r = point.pull([(Run("hrrr", datetime(2026, 11, 29, 12, tzinfo=UTC)), [5, 6], ["t2m_k"])], PLACE,
                   getter=getter, workers=1, decode=fake_decode)
    assert len(r["series"]["hrrr 20261129T12Z"]["rows"]) == 1
    assert r["absent_hours"] == ["hrrr 20261129T12Z f06"]


def test_pull_throttle_still_stops():
    def getter(u, rng):
        raise net.Throttled("x")

    with pytest.raises(net.Throttled):
        point.pull([(Run("hrrr", datetime(2026, 11, 29, 12, tzinfo=UTC)), [5], ["t2m_k"])], PLACE,
                   getter=getter, workers=1, decode=fake_decode)
