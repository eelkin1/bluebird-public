"""Level 3.2 segment 2: generic event kinds and member paths at native steps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bb import events, units

UTC = timezone.utc
INIT = datetime(2027, 1, 14, 0, tzinfo=UTC)


def ev(variable="air_temperature", statistic="min", op="<=", value=None, units_="K",
       start="2027-01-15T00:00:00Z", end="2027-01-15T12:00:00Z", place=None, id_="E1"):
    if value is None:
        value = units.f_to_k(32.0)
    return {"id": id_, "variable": variable, "statistic": statistic,
            "threshold": {"op": op, "value": value, "units": units_},
            "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"},
            "place": place or {"kind": "station", "name": "Boston Logan", "station": "KBOS"},
            "verifying_source": "KBOS ASOS", "wording": "test"}


@pytest.mark.parametrize("variable,stat,op,kind", [
    ("air_temperature", "min", "<=", "temp_min"),
    ("air_temperature", "any", "<", "temp_min"),
    ("air_temperature", "max", ">=", "temp_max"),
    ("air_temperature", "any", ">=", "temp_max"),
    ("snow_depth_new", "total", ">=", "snow_total"),
    ("ice_accretion", "total", ">=", "ice_total"),
    ("wind_gust", "max", ">=", "gust_max"),
    ("wind_gust", "any", ">", "gust_max"),
    ("wind_speed", "max", ">=", "wind_max"),
])
def test_classify(variable, stat, op, kind):
    assert events.classify(ev(variable, stat, op)) == kind


@pytest.mark.parametrize("variable,stat,op", [
    ("precip_type", "any", ">="), ("visibility", "min", "<="), ("grace", "any", ">="),
    ("air_temperature", "mean", "<="), ("air_temperature", "min", "=="),
    ("wind_gust", "any", "<="),
])
def test_classify_refuses(variable, stat, op):
    with pytest.raises(events.EventError):
        events.classify(ev(variable, stat, op))


def test_point_from_station_and_latlon():
    assert events.point(ev())[:2] == (42.3606, -71.0097)
    assert events.point(ev(place={"kind": "point", "name": "x", "lat": 35.0, "lon": -79.0}))[:2] == (35.0, -79.0)
    with pytest.raises(events.EventError):
        events.point(ev(place={"kind": "station", "name": "x", "station": "KZZZ"}))
    with pytest.raises(events.EventError):
        events.point(ev(place={"kind": "route", "name": "r", "waypoints": []}))


def path(vals: dict[int, float], periods=(), src="gefs", step=3):
    return events.MemberPath(src, "m1", INIT, step,
                             {INIT + timedelta(hours=h): v for h, v in vals.items()},
                             [events.Period(INIT + timedelta(hours=a), INIT + timedelta(hours=b), v, s)
                              for a, b, v, s in periods])


def test_off_step_value_refused():
    with pytest.raises(events.EventError):
        path({24: 270.0, 25: 269.0})            # 25 h is off a 3 h step
    with pytest.raises(events.EventError):
        path({-3: 270.0})                       # before init
    path({1: 270.0, 2: 270.0}, step=1)          # hourly is fine at a 1 h step


def test_member_value_native_times_only():
    e = events.parse(ev(start="2027-01-15T01:00:00Z", end="2027-01-15T11:00:00Z"))
    # window 25-35 h: native times 27, 30, 33 count; 24 and 36 lie outside
    p = path({24: 260.0, 27: 275.0, 30: 272.0, 33: 274.0, 36: 250.0})
    assert events.member_value(p, e) == 272.0


def test_period_windows_wholly_inside_only():
    e = events.parse(ev())                      # 24-36 h
    p = path({24: 275.0, 27: 274.0, 30: 273.0, 33: 274.0, 36: 275.0},
             periods=[(24, 30, 271.0, "min"),    # inside: counts
                      (18, 24, 260.0, "min"),    # reaches before the window: ignored
                      (30, 36, 280.0, "max")])   # a max field on a min event: ignored
    assert events.member_value(p, e) == 271.0


def test_member_value_none_when_nothing_inside():
    e = events.parse(ev(start="2027-01-15T01:00:00Z", end="2027-01-15T02:00:00Z"))
    assert events.member_value(path({24: 270.0, 27: 270.0}), e) is None


def test_max_event():
    e = events.parse(ev("air_temperature", "max", ">=", value=units.f_to_k(50.0)))
    p = path({24: 280.0, 27: 284.0, 30: 283.0}, periods=[(24, 30, 285.5, "max")])
    assert events.member_value(p, e) == 285.5
    assert e.hit(285.5) is True                 # 285.5 K is about 54 F


def test_threshold_edges():
    e = events.parse(ev(op="<=", value=273.15))
    assert e.hit(273.15) and not e.hit(273.16)
    e2 = events.parse(ev(op="<", value=273.15))
    assert not e2.hit(273.15) and e2.hit(273.14)


def test_member_hits_sources_and_centres():
    e = events.parse(ev())
    paths = [path({27: 272.0}, src="gefs"), path({27: 274.0}, src="ecmwf"),
             path({27: 270.0}, src="geps"), path({3: 1.0}, src="gefs")]
    rows = events.member_hits(paths, e)
    assert [r["centre"] for r in rows] == ["noaa", "ecmwf", "canada", "noaa"]
    assert [r["hit"] for r in rows] == [True, False, True, None]


def test_no_member_votes_for_snow_ice_wind():
    for v, s in (("snow_depth_new", "total"), ("ice_accretion", "total"), ("wind_gust", "max")):
        e = events.parse(ev(v, s, ">=", value=0.1, units_="m"))
        assert events.member_hits([path({27: 1.0})], e) == []


def test_from_ens_record():
    raw = {"source": "gefs", "init_utc": "2027-01-14T00:00:00Z", "native_step_h": 3,
           "inst": {"gep01": {"2027-01-15T03:00:00Z": 272.0, "2027-01-15T06:00:00Z": 271.0}},
           "period_min_end": {"gep01": {"2027-01-15T06:00:00Z": 270.2}}}
    (p,) = events.from_ens(raw)
    assert p.periods[0].start == datetime(2027, 1, 15, 0, tzinfo=UTC)
    assert events.member_value(p, events.parse(ev())) == 270.2


def test_from_ens_geps_without_run_time():
    raw = {"source": "geps", "init_utc": None, "native_step_h": 3,
           "inst": {"01": {"2027-01-15T03:00:00Z": 272.0, "2027-01-15T09:00:00Z": 271.0}}}
    (p,) = events.from_ens(raw)
    assert events.member_value(p, events.parse(ev())) == 271.0
    bad = dict(raw, inst={"01": {"2027-01-15T03:00:00Z": 272.0, "2027-01-15T04:00:00Z": 271.0}})
    with pytest.raises(events.EventError):
        events.from_ens(bad)


def test_window_across_dst_change():
    """"""
    init = datetime(2027, 3, 13, 0, tzinfo=UTC)
    e = events.parse(ev(start="2027-03-14T05:00:00Z", end="2027-03-14T13:00:00Z"))
    p = events.MemberPath("gefs", "m", init, 3, {init + timedelta(hours=h): 270.0 + h / 100
                                                 for h in range(27, 40, 3)})
    assert events.member_value(p, e) == pytest.approx(270.30)
