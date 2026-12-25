"""The Weather Service forecasters' own highs and lows, read from their matrices and graded over the hours they forecast for."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import humanrecord as H

TEXT = (Path(__file__).parent / "fixtures" / "pfm" / "box_20240710.txt").read_text()
D, BOS = date(2024, 7, 10), "Boston-Suffolk MA"


def _utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_a_matrix_gives_each_day_its_high_and_low():
    got = H.highs_lows(H.block(TEXT, BOS))
    assert got["2024-07-11"] == {"temp_min": 75.0, "temp_max": 86.0} and got["2024-07-10"] == {"temp_max": 91.0}
    assert got["2024-07-13"] == {"temp_min": 73.0, "temp_max": 86.0}            # the six-hourly part, days 4 to 7
    assert H.block(TEXT, "Nowhere") is None


def test_only_what_was_out_by_then_counts():
    assert H.newest(TEXT, D, BOS, _utc(2024, 7, 10, 19))["issued_utc"] == "2024-07-10T17:05Z"
    assert H.newest(TEXT, D, BOS, _utc(2024, 7, 10, 17))["issued_utc"] == "2024-07-10T14:05Z"
    assert H.newest(TEXT, D, BOS, _utc(2024, 7, 10, 8)) is None


def test_six_hourly_extremes_count_when_they_lie_inside_the_window():
    assert H.six("KBOS 111154Z 30SM RMK AO2 10261 20217 T02560217") == {"max6": 26.1 * 1.8 + 32, "min6": 21.7 * 1.8 + 32}
    assert H.six("KBOS 111154Z RMK 11011") == {"max6": -1.1 * 1.8 + 32, "min6": None} and H.six("") == {"max6": None, "min6": None}
    a = _utc(2024, 7, 11, 12)
    rows = [{"t": a + timedelta(hours=i, minutes=-6), "f": 70.0, "max6": None, "min6": None} for i in range(-6, 14)]
    rows[12]["max6"] = 81.0           # 11:54 to 17:54
    rows[6]["max6"] = 95.0            # the six hours before the window
    assert H.extremes(rows, a, a + timedelta(hours=12), "temp_max", 0.8) == 81.0
    assert H.extremes(rows[:9], a, a + timedelta(hours=12), "temp_max", 0.8) is None, "too few reports"


def test_each_forecast_has_its_own_hours():
    w = H.windows(date(2024, 1, 10))
    assert w["nws"]["temp_max"] == (_utc(2024, 1, 10, 12), _utc(2024, 1, 11, 0)) and w["nbm"]["temp_max"][1] == _utc(2024, 1, 11, 6)


def test_the_archive_reads_back_in_kelvin():
    recs, own = H.load()
    assert set(own) == {"KBOS", "KRDU"} and len(recs) > 450
    (st, day), r = next(iter(recs.items()))
    lead = next(iter(r["by"]["main"]["days"]))
    k = H.said(recs, st, day, lead, "temp_max")
    assert k is None or 230 < k < 330
    assert H.said(recs, st, "1999-01-01", lead, "temp_max") is None
