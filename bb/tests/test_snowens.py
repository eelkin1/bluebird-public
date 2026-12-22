"""bb/snowens.py: GEFS member snow odds for a snow-total event (JC-85), offline."""
from datetime import datetime, timezone

import pytest

from bb import events, snowens

UTC = timezone.utc


def T(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def test_buckets_fit_window_with_slack():
    init = T("2026-12-09T06:00")
    h = snowens.buckets(init, T("2026-12-09T12:00"), T("2026-12-16T05:00"))
    assert h[0] == 12 and h[-1] == 168
    assert all(f % 6 == 0 for f in h) and h == list(range(h[0], h[-1] + 1, 6))
    assert snowens.buckets(init, T("2026-12-20T00:00"), T("2026-12-31T00:00")) is None   # past 240 h


def test_buckets_respect_native_step_no_partial():
    init = T("2026-12-09T00:00")
    # 02Z-04Z sits inside one bucket with 3 h slack: (0,6] fits (starts 2 h early, ends 2 h late)
    assert snowens.buckets(init, T("2026-12-09T02:00"), T("2026-12-09T04:00")) == [6]
    # 01Z-02Z: bucket (0,6] ends 4 h late -> no whole bucket
    assert snowens.buckets(init, T("2026-12-09T01:00"), T("2026-12-09T02:00"), slack_h=3) == []


def test_totals_and_share():
    fields = {}
    for m, ap, cs in (("gec00", 20.0, 1.0), ("gep01", 20.0, 0.5), ("gep02", 0.5, 1.0)):
        for f in (6, 12):
            fields[(m, f, "APCP")] = ap
            fields[(m, f, "CSNOW")] = cs
    tot = snowens.totals(fields, ["gec00", "gep01", "gep02", "gep03"], [6, 12])
    assert set(tot) == {"gec00", "gep01", "gep02"}          # gep03 had no fields: left out
    assert tot["gec00"] == pytest.approx(0.4) and tot["gep01"] == pytest.approx(0.2)
    ev = events.Event("E1", "snow_total", ">=", 0.0254, T("2026-12-09T00:00"), T("2026-12-10T00:00"),
                      35.88, -78.79, "KRDU")
    assert snowens.share(tot, ev) == pytest.approx(2 / 3)
    assert snowens.share({}, ev) is None


def test_event_entry_out_of_range_is_a_gap(monkeypatch):
    monkeypatch.setattr(snowens.ens, "plan_cycle", lambda *a, **k: None)
    ev = events.Event("E2", "snow_total", ">=", 0.0254, T("2026-12-16T05:00"), T("2027-01-01T05:00"),
                      35.88, -78.79, "KRDU")
    entry, gaps = snowens.event_entry(ev, T("2026-12-09T12:00"))
    assert entry is None and "no available cycle reaches" in gaps[0]


def test_split_end_is_the_last_local_midnight_inside_the_reach(monkeypatch):
    """JC-89"""
    monkeypatch.setattr(snowens.ens, "plan_cycle", lambda src, now, end, exists=None: T("2026-12-09T06:00"))
    cut = snowens.split_end(T("2026-12-09T13:00"), T("2026-12-09T13:00"), "America/New_York")
    assert cut == T("2026-12-19T05:00")
    assert snowens.split_end(T("2026-12-09T13:00"), T("2026-12-18T12:00"), "America/New_York") is None


def test_event_entry_splits_a_window_past_the_reach(monkeypatch):
    calls = []

    def fake_pull(lat, lon, start, end, now, **kw):
        calls.append(end)
        if end > T("2026-12-20T00:00"):
            return None, ["gefs snow: no available cycle reaches 2027-01-01T05Z (the members run 240 h ahead)"]
        return {"init_utc": "2026-12-09T06:00:00Z", "hours": [6], "totals_m": {"a": 0.03, "b": 0.0},
                "used_start_utc": "x", "used_end_utc": "y"}, []
    monkeypatch.setattr(snowens, "pull", fake_pull)
    monkeypatch.setattr(snowens, "split_end", lambda now, start, tz, exists=None: T("2026-12-19T05:00"))
    ev = events.Event("E1", "snow_total", ">=", 0.0254, T("2026-12-09T13:00"), T("2027-01-01T05:00"),
                      35.88, -78.79, "krdu")
    e, gaps = snowens.event_entry(ev, T("2026-12-09T13:00"))
    assert e["p"] == 0.5 and e["split_end_utc"] == "2026-12-19T05:00:00Z"
    assert calls == [T("2027-01-01T05:00"), T("2026-12-19T05:00")] and "past years cover the rest" in gaps[0]


def test_liquid_totals_are_water_not_snow():
    """JC-93: a precip_total event sums APCP (mm -> m) whatever falls as snow."""
    fields = {("gec00", 6, "APCP"): 5.0, ("gec00", 6, "CSNOW"): 1.0,
              ("gec00", 12, "APCP"): 2.0, ("gec00", 12, "CSNOW"): 0.0}
    assert snowens.totals(fields, ["gec00"], [6, 12], liquid=True)["gec00"] == pytest.approx(0.007)
