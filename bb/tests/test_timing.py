"""Holds the reviewer's cases: on 3-hourly members, clouds arriving later make a cold night more
likely, earlier less likely, and a 1-hour move is not lost to the 3-hour step."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from bb import config, events, timing, units

UTC = timezone.utc
INIT = datetime(2027, 1, 14, 0, tzinfo=UTC)
H = 3600.0
THR = config.load("mechanisms")["rules"]["timing_min_slope_change_k_per_s"]
T315 = units.f_to_k(31.5)


def ev_json(start="2027-01-14T23:00:00Z", end="2027-01-15T07:00:00Z"):  # 6 pm to 2 am EST
    return {"id": "E1", "variable": "air_temperature", "statistic": "min",
            "threshold": {"op": "<=", "value": T315, "units": "K"},
            "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"},
            "place": {"kind": "station", "name": "Durham", "station": "KRDU"},
            "verifying_source": "KRDU ASOS", "wording": "t"}


EV = events.parse(ev_json())


def mp(vals: dict[int, float], mem="m0", step=3, periods=()):
    return events.MemberPath("gefs", mem, INIT, step,
                             {INIT + timedelta(hours=h): v for h, v in vals.items()}, list(periods))


# Cooling 0.5 K/h until the clouds arrive at 03Z (hour 27), then flat.
CLOUDS_IN = {21: 273.5, 24: 272.0, 27: 270.5, 30: 270.5, 33: 270.5, 36: 270.5}
# Steady cooling all night: the models bring no clouds near the window.
NO_CLOUDS = {h: 275.0 - 0.5 * (h - 15) for h in (15, 18, 21, 24, 27, 30, 33, 36, 39, 42)}


def ten(base, offsets=None):
    offsets = offsets or [1.6 + 0.2 * i for i in range(10)]
    return [mp({h: v + o for h, v in base.items()}, f"m{i}") for i, o in enumerate(offsets)]


def p_cold(paths, h_s):
    hits = 0
    for p in paths:
        moved, _ = timing.moved_path(p, EV, "fall_ends", h_s, THR)
        hits += EV.hit(events.member_value(moved, EV))
    return hits / len(paths)


def test_reviewer_table_later_clouds_colder_earlier_warmer():
    paths = ten(CLOUDS_IN)
    assert p_cold(paths, 0) == pytest.approx(0.4)
    p1, p2, p3 = (p_cold(paths, k * H) for k in (1, 2, 3))
    assert 0.4 < p1 <= p2 <= p3                     # later: odds up, 1 hour counts
    for k in (1, 2, 3):
        assert p_cold(paths, -k * H) < 0.4          # earlier: odds down


def test_one_hour_later_moves_a_three_hourly_member():
    d = timing.member_change(mp(CLOUDS_IN), EV, "fall_ends", 1 * H, THR)
    assert d == pytest.approx(-0.5)                 # one more hour at 0.5 K/h
    d = timing.member_change(mp(CLOUDS_IN), EV, "fall_ends", -1 * H, THR)
    assert d == pytest.approx(+0.5)


def test_no_feature_near_window_no_change():
    for h in (-3, -1, 1, 3):
        assert timing.member_change(mp(NO_CLOUDS), EV, "fall_ends", h * H, THR) == pytest.approx(0)


def test_stop_at_window_edge_reads_native_times_only():
    stop_09z = {h: (275.0 - 0.5 * (h - 15)) if h <= 33 else 266.0 for h in range(15, 43, 3)}
    to_5am = events.parse(ev_json(end="2027-01-15T10:00:00Z"))
    # clouds 3 h earlier (06Z): the 09Z value keeps the 06Z temperature, 1.5 K warmer
    d = timing.member_change(mp(stop_09z), to_5am, "fall_ends", -3 * H, THR)
    assert d == pytest.approx(1.5)
    # 2 h later (11Z): the extra cooling falls after the last native time in the window
    assert timing.member_change(mp(stop_09z), to_5am, "fall_ends", 2 * H, THR) == pytest.approx(0)
    # window to 2 am: no native time between 06Z and 07Z, so nothing to change
    assert timing.member_change(mp(stop_09z), EV, "fall_ends", -3 * H, THR) == pytest.approx(0)


def test_erosion_later_is_colder_onset_later_is_warmer():
    erode = {21: 271.0, 24: 271.0, 27: 271.0, 30: 272.5, 33: 274.0}   # warming starts at 03Z
    p = mp(erode)
    moved, f = timing.moved_path(p, EV, "rise_starts", 2 * H, THR)
    t30 = INIT + timedelta(hours=30)
    assert f["t"] == INIT + timedelta(hours=27) and moved.values[t30] == pytest.approx(271.5)
    onset = {21: 276.0, 24: 276.0, 27: 274.5, 30: 273.0, 33: 273.0}   # fall starts at 00Z
    moved, f = timing.moved_path(mp(onset), EV, "fall_starts", 2 * H, THR)
    assert f["t"] == INIT + timedelta(hours=24) and moved.values[t30] == pytest.approx(274.0)


def test_native_times_only_and_period_moved_at_its_end():
    per = events.Period(INIT + timedelta(hours=24), INIT + timedelta(hours=30), 270.2, "min")
    p = mp(CLOUDS_IN, periods=[per])
    moved, _ = timing.moved_path(p, EV, "fall_ends", 2 * H, THR)
    assert set(moved.values) == set(p.values)       # no new valid times
    assert moved.periods[0].value == pytest.approx(270.2 - 1.0)
    assert p.values == mp(CLOUDS_IN).values         # the original is untouched


def test_gap_in_series_is_not_a_feature():
    gappy = {h: v for h, v in CLOUDS_IN.items() if h != 30}
    assert timing.find_feature(mp(gappy), "fall_ends", EV.start, EV.end, THR) is None


def test_small_wiggle_is_not_a_feature():
    calm = {21: 272.0, 24: 271.9, 27: 271.85, 30: 271.85, 33: 271.85}
    assert timing.find_feature(mp(calm), "fall_ends", EV.start, EV.end, THR) is None


def test_hourly_member_same_answer():
    hourly = {h: 273.5 - 0.5 * (h - 21) if h <= 27 else 270.5 for h in range(21, 37)}
    d = timing.member_change(mp(hourly, step=1), EV, "fall_ends", 2 * H, THR)
    assert d == pytest.approx(-1.0)


def test_config_signs_match_the_physics():
    mcfg = config.load("mechanisms")
    timing.check_config(mcfg)
    assert mcfg["mechanisms"]["CLOUD_ARRIVAL_TIMING"]["timing"]["later"] == "colder"
    bad = copy.deepcopy(mcfg)
    bad["mechanisms"]["EVAP_COOLING_ONSET"]["timing"]["later"] = "colder"
    with pytest.raises(timing.TimingError):
        timing.check_config(bad)
    bad = copy.deepcopy(mcfg)
    bad["mechanisms"]["CLOUD_ARRIVAL_TIMING"]["timing"]["feature"] = "whenever"
    with pytest.raises(timing.TimingError):
        timing.check_config(bad)
