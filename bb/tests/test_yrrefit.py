"""Level 5.3 segment 6: highs refit (bb.yrrefit) and the per-centre high bias live (bb.yrlive.high_shift)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bb import events, yrlive, yrrefit

KBOS = (42.3606, -71.0097)
KRDU = (35.8776, -78.7875)


def _ev(ll, day, kind="temp_max"):
    s = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + yrlive.LST
    return events.Event("E1", kind, ">", 290.0, s, s + timedelta(days=1), ll[0], ll[1], "x")


def test_centre_bias_is_shrunk_by_n_over_n_plus_20():
    train = [{"season": "JJA", "truth": 300.0, "members_x": {"ecmwf": {"a": 298.0, "b": 298.0}, "gefs": {"a": 301.0}}}] * 20
    b = yrrefit.centre_bias(train)
    assert b[("ecmwf", "JJA")]["raw_k"] == -2.0 and b[("ecmwf", "JJA")]["shrunk_k"] == -1.0
    assert b[("gefs", "JJA")]["shrunk_k"] == 0.5
    sh = yrrefit.shifted({"ecmwf": {"a": 298.0}, "geps": {"a": 297.0}}, "JJA", b)
    assert sh == {"ecmwf": {"a": 299.0}, "geps": {"a": 297.0}}        # unknown centre: untouched


def test_high_shift_where_r2_passed_only():
    now = datetime(2027, 7, 14, 18, tzinfo=timezone.utc)
    by, note = yrlive.high_shift(_ev(KRDU, datetime(2027, 7, 15)), now=now)
    assert set(by) == {"ecmwf", "gefs"} and by["ecmwf"] < 0 and "JJA" in note
    assert yrlive.high_shift(_ev(KRDU, datetime(2027, 7, 15), kind="temp_min"), now=now) == (None, None)
    assert yrlive.high_shift(_ev(KRDU, datetime(2027, 7, 18)), now=now)[0] is None          # day 4
    w = datetime(2027, 1, 14, 18, tzinfo=timezone.utc)
    assert yrlive.high_shift(_ev(KRDU, datetime(2027, 1, 15)), now=w)[0] is None            # KRDU winter: not independent
    assert yrlive.high_shift(_ev(KBOS, datetime(2027, 1, 15)), now=w)[0]["ecmwf"] < 0       # KBOS winter passed
    assert yrlive.high_shift(_ev((40.0, -100.0), datetime(2027, 7, 15)), now=now) == (None, None)


def test_event_baseline_warms_cold_centres(monkeypatch):
    from bb import baseline
    now = datetime(2027, 7, 14, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(yrlive, "f_entry", lambda *a, **k: (None, None))
    init = datetime(2027, 7, 14, 12, tzinfo=timezone.utc)
    paths = [events.MemberPath("ecmwf", f"e{k}", init, 3, {init + timedelta(hours=h): 303.0 for h in range(0, 60, 3)})
             for k in range(5)]
    ev = _ev(KRDU, datetime(2027, 7, 15))
    ej = {"id": "E1", "variable": "air_temperature", "statistic": "max",
          "threshold": {"op": ">", "value": 303.5}, "place": {"kind": "point", "lat": KRDU[0], "lon": KRDU[1], "name": "Durham"},
          "window": {"start_utc": ev.start.isoformat().replace("+00:00", "Z"), "end_utc": ev.end.isoformat().replace("+00:00", "Z")}}
    tok = yrlive.ASKED.set(now)
    try:
        r = baseline.event_baseline(ej, paths, None)
    finally:
        yrlive.ASKED.reset(tok)
    assert r["high_bias_k"]["ecmwf"] < -1.0 and r["p_raw"] == 1.0     # 303.0 K + 1.75 K > 303.5 K
