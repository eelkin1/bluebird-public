"""bb.snowfreeze and bb.snowchance: the frozen morning and Bluebird's starting chance. Offline."""
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from bb import snowchance, snowfreeze

DAY = date(2027, 1, 12)
N = len(snowfreeze.codes())


def test_the_cut_off_is_820_in_new_york_before_and_after_the_clocks_change():
    assert snowfreeze.cutoff(date(2027, 3, 13)) == datetime(2027, 3, 13, 13, 20, tzinfo=UTC)
    assert snowfreeze.cutoff(date(2027, 3, 14)) == datetime(2027, 3, 14, 12, 20, tzinfo=UTC)


def test_a_day_is_midnight_to_midnight_standard_time_all_year():
    for d in (date(2027, 1, 13), date(2027, 3, 20)):
        assert snowfreeze.window(d, "America/New_York")[0] == datetime(d.year, d.month, d.day, 5, tzinfo=UTC)
        assert snowfreeze.window(d, "America/Phoenix")[0].hour == 7 and snowfreeze.window(d, "America/Los_Angeles")[0].hour == 8


def test_the_days_blocks_are_whole_native_steps():
    run = datetime(2027, 1, 12, tzinfo=UTC)
    assert snowfreeze.blocks("gefs", run, date(2027, 1, 13), "America/New_York") == [36, 42, 48, 54]
    assert snowfreeze.blocks("ecmwf", run, date(2027, 1, 13), "America/New_York") == list(range(33, 55, 3))
    assert snowfreeze.blocks("ecmwf", run, date(2027, 1, 13), "America/Los_Angeles") == list(range(36, 58, 3))
    ends, steps = snowfreeze.hours("ecmwf", run, DAY)
    assert (ends[0], ends[-1], steps[0]) == (33, 81, 30)


def test_a_run_posted_after_the_cut_off_is_passed_over():
    cut = snowfreeze.cutoff(DAY)
    times = {6: cut + timedelta(seconds=1), 0: cut, -6: cut - timedelta(hours=6)}
    look = lambda run: times[int((run - datetime(2027, 1, 12, tzinfo=UTC)).total_seconds() // 3600)]  # noqa: E731
    assert snowfreeze.newest(DAY, [6, 0, -6], look) == (datetime(2027, 1, 12, tzinfo=UTC), cut)

    def gone(run):
        raise OSError("404")
    with pytest.raises(snowfreeze.Late):
        snowfreeze.newest(DAY, [6, 0], gone)


def test_a_source_that_says_it_was_posted_late_is_refused(monkeypatch):
    late = {"run": datetime(2027, 1, 12, tzinfo=UTC), "posted": snowfreeze.cutoff(DAY) + timedelta(minutes=1)}
    monkeypatch.setitem(snowfreeze.SOURCES, "gefs", lambda day, srv: late)
    with pytest.raises(snowfreeze.Late):
        snowfreeze.source("gefs", DAY)


def test_a_saved_source_comes_back_the_same(tmp_path):
    d = {"run": "2027-01-12T00Z", "fields": {"snow": [[[1.5] + [None] * (N - 1)]]}}
    snowfreeze.keep(tmp_path / "a" / "x.json.xz", d)
    a = snowfreeze.array(snowfreeze.load(tmp_path / "a" / "x.json.xz"), "snow")
    assert a[0, 0, 0] == 1.5 and np.isnan(a[0, 0, 1:]).all()


# ----- the starting chance ----------------------------------------------------------------------------------------------------
def raw(fam, snowy, temp_c=-5.0, mm=3.0, ice=0, members=None):
    """A family whose first `snowy` members have `mm` of water as snow in every step; all at `temp_c`."""
    run = datetime(2027, 1, 12, tzinfo=UTC)
    n = members or {"gefs": 31, "ecmwf": 50, "geps": 21}[fam]
    steps = snowfreeze.hours(fam, run, DAY)[1]
    s = np.zeros((n, len(steps), N))
    s[:snowy] = 1.0
    z = np.zeros((n, len(steps), N))
    z[:ice] = 1.0
    t = np.full((n, len(steps), N), temp_c + 273.15)
    if fam == "ecmwf":
        up = np.arange(len(steps))[None, :, None] * mm / 2000.0        # half as much each 3 hours, added up from the start
        f = {"snow": s * up, "water": np.ones_like(s) * up, "t2": t, "type": z * 3}
    else:
        f = {"water": np.full_like(s, mm), "snow": s, "zr": z, "sleet": z * 0, "rain": 1 - s, "t2": t}
    return {"run": f"{run:%Y-%m-%dT%HZ}", "steps": steps, "members": list(range(n)), "fields": {k: v.tolist() for k, v in f.items()}}


def blend(p):
    row = [float(p)] * N
    return {"fields": {"p_snow": [[0.0] * N, row, [0.0] * N, [0.0] * N, None, None, None, None], "p_ice": [[0.0] * N] * 4 + [None] * 4}}


def row(rows, code, ahead):
    return next(r for r in rows if (r["place"], r["ahead"]) == (code, ahead))


def test_each_ensemble_has_one_vote_and_the_blend_half_the_say_tomorrow_only():
    rows = snowchance.chances(DAY, {"gefs": raw("gefs", 31), "ecmwf": raw("ecmwf", 25), "geps": raw("geps", 0), "blend": blend(20)})
    assert len(rows) == 2 * N
    a, b = row(rows, "BOS", 1), row(rows, "BOS", 2)
    assert a["votes"] == {"noaa": 1.0, "ecmwf": 0.5, "canada": 0.0} and a["blend"] == 0.2
    assert a["start"] == pytest.approx(0.35) and b["start"] == pytest.approx(0.5) and b["blend"] is None
    assert a["doubt"] and a["date"] == "2027-01-13"


def test_an_inch_is_a_tenth_of_an_inch_of_water():
    for mm, want in ((0.64, 1.0), (0.63, 0.0)):       # four 6-hour steps: 2.56 and 2.52 mm of water
        assert row(snowchance.chances(DAY, {"gefs": raw("gefs", 31, mm=mm), "geps": raw("geps", 21, mm=mm)}), "BOS", 1)["start"] == want


def test_snow_in_warm_air_is_not_counted_as_live_counts_it():
    w = snowfreeze.cfg()["warm"]
    d = date(2027, 1, 13)
    assert snowchance.members("gefs", raw("gefs", 31, temp_c=w["gefs_c"] + 0.1), d, "BOS")["snow"].max() == 0
    assert snowchance.members("gefs", raw("gefs", 31, temp_c=w["gefs_c"] - 0.1), d, "BOS")["snow"].min() > 0
    # the European and Canadian lines hold only where the airport's height is far off the model's ground
    assert snowchance.members("ecmwf", raw("ecmwf", 50, temp_c=5), d, "BOS")["snow"].min() > 0
    assert snowchance.members("ecmwf", raw("ecmwf", 50, temp_c=5), d, "GJT")["snow"].max() == 0
    # Burlington stands 145 m below the European ground, so its air is warmer than the model's
    gap = snowchance.heights(snowfreeze.cfg()["heights"])["BTV"]["ecmwf_gap_m"]
    edge = w["ecmwf_c"] - gap * w["lapse_c_m"]
    assert snowchance.members("ecmwf", raw("ecmwf", 50, temp_c=edge + 0.1), d, "BTV")["snow"].max() == 0
    assert snowchance.members("ecmwf", raw("ecmwf", 50, temp_c=edge - 0.1), d, "BTV")["snow"].min() > 0


def test_one_ensemble_alone_gives_no_chance_and_a_half_read_one_no_vote():
    r = row(snowchance.chances(DAY, {"gefs": raw("gefs", 10), "blend": blend(50)}), "BOS", 1)
    assert r["start"] is None and not r["doubt"]
    few = raw("geps", 5, members=10)
    assert list(row(snowchance.chances(DAY, {"gefs": raw("gefs", 10), "geps": few}), "BOS", 1)["votes"]) == ["noaa"]
    hole = raw("gefs", 31)
    hole["fields"]["snow"][0][3] = [None] * N              # a member missing a step has no say that day
    assert len(snowchance.members("gefs", hole, date(2027, 1, 13), "BOS")["snow"]) == 30


def test_in_doubt_is_ten_to_ninety_per_cent():
    assert [snowchance.in_doubt(p) for p in (0.0999, 0.10, 0.9, 0.9001, None)] == [False, True, True, False, False]


def test_ice_is_asked_only_where_the_record_has_it():
    rows = snowchance.chances(DAY, {f: raw(f, 0, ice=8) for f in ("gefs", "ecmwf", "geps")})
    want = np.mean([8 / 31, 8 / 50, 8 / 21])
    assert row(rows, "BOS", 1)["ice_start"] == pytest.approx(want, abs=1e-3)
    assert row(rows, "BOS", 1)["ice_doubt"] and not row(rows, "BTV", 1)["ice_doubt"]


def test_ice_named_on_a_dry_day_is_not_ice():
    """"""
    dry = raw("ecmwf", 0, ice=15, mm=0.0)
    assert snowchance.members("ecmwf", dry, date(2027, 1, 13), "BOS")["ice"].sum() == 0
    assert snowchance.members("ecmwf", raw("ecmwf", 0, ice=15), date(2027, 1, 13), "BOS")["ice"].sum() == 15


def test_a_file_in_a_new_unit_is_refused():
    from pathlib import Path
    msg = (Path(__file__).parent / "fixtures" / "snow" / "cmc_gep01_f024.grib2").read_bytes()
    assert len(snowfreeze.near(msg)) == N
    with pytest.raises(ValueError, match="now in"):
        snowfreeze.near(msg, "furlongs")


def test_europe_is_read_over_land_beside_a_lake_as_live_reads_it():
    near, land = snowfreeze.points(), snowfreeze.land_points()
    assert {k for k in near if near[k] != land[k]} == {"BTV", "CLE"} and list(near) == list(land)
