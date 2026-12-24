"""V7 the maps drawn for each way: water is read as what fell in six hours, whichever way the file counts it."""

from datetime import datetime, timezone

import numpy as np
import pytest

from bb import stormfields as F, stormtrack

T0 = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def test_span_reads_hours_and_days():
    assert F.span("114-120 hour acc fcst") == 6 and F.span("0-120 hour acc fcst") == 120 and F.span("0-5 day acc fcst") == 120


def _fake(monkeypatch, fam, water):
    """Fields of one value each: `water(step)` -> (hours counted, amount)."""
    def jobs(f_, member, init, f, c, get):
        return [("p", 0, "u", ("p", f)), ("r", water(f)[0], "u", ("r", f)), ("t", 0, "u", ("t", f))]
    val = {"p": lambda f: 99000.0, "r": lambda f: water(f)[1], "t": lambda f: 271.0 if f < 120 else 280.0}
    monkeypatch.setattr(F, "jobs", jobs)
    monkeypatch.setattr(F.grib, "fetch_one", lambda j, get: j[1])
    lats, lons = np.arange(66, 19.9, -0.5), np.arange(-112, -41.9, 0.5)
    monkeypatch.setattr(F.stormtrack, "decode", lambda msg, area, stride: (lats, lons, np.full((len(lats), len(lons)), val[msg[0]](msg[1]))))
    return F.one(fam, "x", T0, [114, 120, 126], F.Flat(40.0, -83.0, 9, 3600), (66, 20, -112, -42), stormtrack.cfg(), None)


def test_canadian_and_american_water_is_already_six_hours(monkeypatch):
    q = _fake(monkeypatch, "geps", lambda f: (6, float(f)))
    assert [round(float(x[4, 4])) for x in q["r"]] == [114, 120, 126]


def test_european_water_counts_from_the_start_in_metres(monkeypatch):
    q = _fake(monkeypatch, "ecmwf", lambda f: (f, f * 0.001))
    assert [round(float(x[4, 4]), 3) for x in q["r"]] == [6.0, 6.0, 6.0]


def test_an_unexpected_water_count_is_refused(monkeypatch):
    with pytest.raises(ValueError, match="3 h of water"):
        _fake(monkeypatch, "gefs", lambda f: (3, 1.0))


def test_cold_air_makes_it_snow(monkeypatch):
    q = _fake(monkeypatch, "geps", lambda f: (6, 1.0))
    assert [round(float(x[4, 4]), 2) for x in q["s"]] == [1.0, 0.0, 0.0]


def test_the_flat_map_is_north_up():
    f = F.Flat(40.0, -83.0, 9, 3600)
    lats, lons = np.arange(66, 19.9, -0.5), np.arange(-112, -41.9, 0.5)
    g = f(lats, lons, np.repeat(lats[:, None], len(lons), 1))
    assert g[0, 4] > g[8, 4] and g[4, 4] == pytest.approx(40.0, abs=0.01)
