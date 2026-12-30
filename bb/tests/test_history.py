"""bb/history.py: the history-based starting number (JC-86), offline."""
import json
from datetime import date, datetime, timezone

import pytest

from bb import events, history

UTC = timezone.utc


def T(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def ev(kind="snow_total", op=">=", thr=0.0254, s="2026-12-16T05:00", e="2027-01-01T05:00"):
    return events.Event("E2", kind, op, thr, T(s), T(e), 35.8776, -78.7875, "KRDU")


def test_local_days_end_at_midnight_belongs_to_day_before():
    assert history.local_days(T("2026-12-16T05:00"), T("2027-01-01T05:00"), "America/New_York") == \
        (date(2026, 12, 16), date(2026, 12, 31))
    assert history.local_days(T("2026-12-09T12:00"), T("2026-12-16T05:00"), "America/New_York") == \
        (date(2026, 12, 9), date(2026, 12, 15))


def test_shifted_handles_leap_day_and_year_end():
    assert history.shifted(date(2028, 2, 29), date(2028, 3, 1), 1) == (date(2027, 2, 28), date(2027, 3, 1))
    assert history.shifted(date(2026, 12, 30), date(2027, 1, 2), 2) == (date(2024, 12, 30), date(2025, 1, 2))


def test_parse_trace_missing_and_units():
    text = json.dumps({"data": [["2025-12-25", "T"], ["2025-12-26", "2.0"], ["2025-12-27", "M"], ["2025-12-28", "1.5A"]]})
    d = history.parse(text, "snow")
    assert d["2025-12-25"] == 0.0 and d["2025-12-26"] == pytest.approx(0.0508) and d["2025-12-27"] is None
    assert d["2025-12-28"] == pytest.approx(0.0381)
    t = history.parse(json.dumps({"data": [["2025-12-25", "32"]]}), "mint")
    assert t["2025-12-25"] == pytest.approx(273.15)


def daily_snow(hit_years, years=range(1990, 2026)):
    out = {}
    for y in years:
        for day in range(16, 32):
            out[f"{y}-12-{day:02d}"] = 0.0
        if y in hit_years:
            out[f"{y}-12-25"] = 0.03
    return out


def test_score_counts_recent_years_and_skips_gaps():
    daily = daily_snow({2010, 2017})
    daily["2024-12-20"] = None
    daily["2024-12-21"] = None                       # 2 missing days: 2024 skipped
    r = history.score(daily, ev(), date(2026, 12, 16), date(2026, 12, 31), 30, 1)
    assert r["years"] == 30 and r["hits"] == 2 and r["p"] == pytest.approx(2 / 30)
    assert r["last_window"] == "2025-12-31" and all(x["start"] != "2024-12-16" for x in r["rows"])


def test_event_entry_with_fake_acis():
    d = daily_snow({2010})
    text = json.dumps({"data": [[k, "M" if v is None else f"{v / 0.0254:.1f}"] for k, v in sorted(d.items())]})
    ej = {"id": "E2", "place": {"station": "KRDU"}, "window": {"tz": "America/New_York"}}
    entry, gaps = history.event_entry(ej, ev(), getter=lambda u: text.encode())
    assert gaps == [] and entry["station"] == "RDU" and entry["hits"] == 1 and entry["years"] == 30


def test_temp_min_and_unsupported_kind():
    daily = {f"{y}-01-10": 270.0 if y % 2 else 276.0 for y in range(1990, 2026)}
    e = ev("temp_min", "<=", 273.15, "2027-01-10T05:00", "2027-01-11T05:00")
    r = history.score(daily, e, date(2027, 1, 10), date(2027, 1, 10), 30, 0)
    assert r["years"] == 30 and r["p"] == pytest.approx(0.5)
    assert history.event_entry({}, ev("gust_max", ">=", 20.0))[0] is None


def test_acis_id_by_station_or_nearest():
    assert history.acis_id({"place": {"station": "KRDU"}}, 0, 0) == "RDU"
    assert history.acis_id({"place": {}}, 35.88, -78.79) == "RDU"
    assert history.acis_id({"place": {}}, 10.0, 10.0) is None


def test_precipitation_is_inches_summed_not_a_temperature():
    """JC-93: pcpn is inches of water summed over the window (a first cut read it as °F)."""
    import json as _j
    from datetime import date
    from bb import events as _ev
    text = _j.dumps({"data": [["2025-12-09", "0.30"], ["2025-12-10", "T"], ["2025-12-11", "0.25"],
                              ["2024-12-09", "0.10"], ["2024-12-10", "0.00"], ["2024-12-11", "M"]]})
    daily = history.parse(text, "pcpn")
    assert daily["2025-12-09"] == pytest.approx(0.30 * 0.0254) and daily["2025-12-10"] == 0.0
    ev = _ev.Event("E2", "precip_total", ">=", 0.0127, None, None, 35.9, -78.8, "krdu")
    r = history.score(daily, ev, date(2026, 12, 9), date(2026, 12, 11), years=2, max_missing=1)
    assert [x["hit"] for x in r["rows"]] == [True, False] and r["p"] == 0.5


def test_past_years_say_how_many_nights_and_how_cold():
    """"""
    e = ev("temp_min", "<=", 273.15, "2027-01-01T05:00", "2027-02-01T05:00")
    # year y (1996 to 2025) freezes on its first y - 1995 nights, at -5 C; the others stay at +5 C
    daily = {f"{y}-01-{d:02d}": 268.15 if d <= y - 1995 else 278.15 for y in range(1996, 2027) for d in range(1, 32)}
    r = history.score(daily, e, date(2027, 1, 1), date(2027, 1, 31), 30, 1)
    got = history.days(r["rows"], 31)
    assert (got["typical"], got["fewest"], got["most"], got["years"]) == (16, 2, 31, 30) and got["typical_k"] == pytest.approx(268.15)
    assert got["at_least"] == [{"days": 10, "years": 22}, {"days": 15, "years": 17}, {"days": 20, "years": 12}]
    assert history.days(r["rows"], 3) is None                 # a weekend isn't a count of nights
