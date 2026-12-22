"""Level 3.5 fix F3: coverage classes and scope for the KRDU calibration (JC-83)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bb import btcal, events, units

UTC = timezone.utc
START = datetime(2027, 1, 15, 23, tzinfo=UTC)        # 6 pm EST
END = datetime(2027, 1, 16, 11, tzinfo=UTC)          # 6 am EST


def rec(source, hours, step=3):
    init = datetime(2027, 1, 15, 12, tzinfo=UTC)
    ts = [(init + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ") for h in hours]
    return {"source": source, "native_step_h": step, "init_utc": init.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "inst": {"m1": {t: 270.0 for t in ts}}, "period_min_end": {"m1": {}}}


def test_ecmwf_live_steps_cut_to_archive_class():
    live = rec("ecmwf", range(12, 25, 3))                 # 00Z..12Z 3-hourly
    sub = btcal.subsample(live, START, END)
    assert sorted(sub["inst"]["m1"]) == ["2027-01-16T00:00:00Z", "2027-01-16T06:00:00Z"]   # 7 pm, 1 am EST


def test_missing_class_time_refuses():
    assert btcal.subsample(rec("ecmwf", [12, 15]), START, END) is None     # no 1 am value
    assert btcal.subsample(rec("geps", [12, 18]), START, END) is None      # no class for GEPS


def ev(start=START, end=END, f=31.5, lat=35.88, lon=-78.79):
    return events.Event("E1", "temp_min", "<", units.f_to_k(f), start, end, lat, lon, "KRDU")


def test_scope():
    init = START - timedelta(hours=11)
    assert btcal.in_scope(ev(), init) == (True, None)
    assert not btcal.in_scope(ev(f=20.0), init)[0]
    assert not btcal.in_scope(ev(lat=42.36, lon=-71.01), init)[0]
    assert not btcal.in_scope(ev(), START - timedelta(hours=60))[0]
    mar = ev(start=START.replace(month=3), end=END.replace(month=3))
    assert btcal.in_scope(mar, mar.start - timedelta(hours=11))[0]                 # 15 Mar in season
    apr = ev(start=START.replace(month=4), end=END.replace(month=4))
    assert "15 Mar" in btcal.in_scope(apr, apr.start - timedelta(hours=11))[1]


def test_holdout_nights():
    from datetime import date
    assert btcal.in_holdout(date(2025, 12, 20)) and btcal.in_holdout(date(2026, 1, 7))
    assert btcal.in_holdout(date(2026, 3, 1)) and not btcal.in_holdout(date(2026, 1, 8))
    assert not btcal.in_holdout(date(2026, 2, 18))


def test_shifts_shrink_and_fit_prior():
    import numpy as np
    rows = [{"centres": {"noaa": [270.0, 272.0]}, "obs_k": 270.0}] * 30
    assert btcal.shifts(rows)["noaa"] == -0.5          # mean -1.0, n/(n+30) = 0.5
    w = btcal.fit_k2(np.zeros((0, 2)), np.zeros(0))
    assert list(w) == [0.0, 1.0, 0.0]                   # no data: the prior, 'no change'


def test_margin_identical_is_not_above_zero():
    pred = [{"night": f"2025-01-{d:02d}", "winter": 2025, "y": d % 2, "a": 0.3, "k2": 0.3} for d in range(8, 30)]
    m = btcal.margin(pred)
    assert m["gain"] == 0 and not m["above_zero"] and m["week_blocks"] >= 3
