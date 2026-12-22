"""The saved official forecast read back (bb.officialread) and the daily scoreboard (bb.dayscore); step 4 P1."""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from bb import config, dayscore as ds, officiallog, officialread as rd

FX = Path(__file__).parent / "fixtures" / "officiallog"
ET = ZoneInfo("America/New_York")
UTC = timezone.utc


def f(x):
    return (x - 32) * 5 / 9 + 273.15


@pytest.fixture
def nbp():
    return {"source": "nbm_text", "product": "nbp", "text": officiallog.blocks((FX / "nbptx_sample.txt").read_text())["KBOS"]}


# ----- reading the Blend -----
def test_blend_highs_belong_to_the_day_and_lows_to_the_morning(nbp):
    days = rd.blend_days(nbp)
    assert days["low"]["2026-12-20"][50] == pytest.approx(f(28), abs=1e-4)      # the 12Z column
    assert days["high"]["2026-12-20"][50] == pytest.approx(f(38), abs=1e-4)     # the 00Z column after it
    assert days["high"]["2026-12-20"][10] == pytest.approx(f(37), abs=1e-4)


def test_blend_units_are_knots_hundredths_and_tenths(nbp):
    assert rd.si("G24", 10) == pytest.approx(5.144, abs=1e-3)
    assert rd.si("Q24", 25) == pytest.approx(0.00635)
    assert rd.si("S24", 18) == pytest.approx(0.04572)
    assert rd.blend_days(nbp)["gust"]["2026-12-20"][10] == pytest.approx(15 * 0.514444, abs=1e-3)


def test_a_missing_percentile_drops_the_day(nbp):
    text = nbp["text"].replace(" TXNP5  28|", " TXNP5 999|")
    assert text != nbp["text"]
    assert "2026-12-20" not in rd.blend_days({**nbp, "text": text})["low"]


# ----- reading the Weather Service -----
def test_totals_are_never_split():
    rows = [["2026-12-20T12:00:00Z", 6.0, 0.001], ["2026-12-20T18:00:00Z", 18.0, 0.002]]
    a, b = rd.day_window("2026-12-20")
    assert rd.total(rows, a, b) == pytest.approx(0.003)
    assert rd.total(rows, a, b - timedelta(hours=6)) is None      # the second interval crosses the edge
    assert rd.total(rows[:1], a, b) is None                       # part of the day has no forecast


def test_a_low_cut_short_by_the_log_still_belongs_to_that_morning():
    line = {"series": {"min_temperature_k": [["2026-12-22T03:00:00Z", 11.0, 273.7], ["2026-12-23T00:00:00Z", 14.0, 274.2]],
                       "max_temperature_k": [["2026-12-22T12:00:00Z", 13.0, 279.2]]}}
    got = rd.nws_extremes(line, ET)
    assert got["low"] == {"2026-12-22": 273.7, "2026-12-23": 274.2} and got["high"] == {"2026-12-22": 279.2}


# ----- what happened -----
def hours(d0, temps, rain=None):
    """Hourly routine reports at :54 from d0; `temps` a function of the time, `rain` {time: m}."""
    out = []
    for k in range(72):
        t = d0 + timedelta(hours=k, minutes=54)
        out.append({"t": t, "temp_k": temps(t), "precip_m": (rain or {}).get(t, 0.0)})
    return out


def test_truth_keeps_both_clocks():
    """A cold front after 8 pm makes the calendar day's low, not the morning's."""
    d0 = datetime(2026, 1, 10, 0, tzinfo=UTC)
    rows = hours(d0, lambda t: 270.0 if t >= datetime(2026, 1, 12, 2, tzinfo=UTC) else 280.0)
    row = ds.truth_row({"id": "kbos"}, date(2026, 1, 11), rows, {"2026-01-11": {"high": 280.5, "low": 269.5}}, {})
    assert row["low_k"] == 280.0 and row["low_cal_k"] == 269.5
    assert row["high_k"] == 280.5          # both clocks agree on the high, so the official figure stands for it


def test_a_silent_airport_gives_no_extreme():
    d0 = datetime(2026, 1, 10, 0, tzinfo=UTC)
    rows = [r for r in hours(d0, lambda t: 280.0) if t_hour(r) % 2]
    assert ds.truth_row({"id": "kbos"}, date(2026, 1, 11), rows, {}, {})["high_k"] is None


def t_hour(r):
    return r["t"].hour


def test_snow_from_7_to_7_needs_wet_hours_on_one_side():
    d, d0 = date(2026, 1, 11), datetime(2026, 1, 11, 0, tzinfo=UTC)
    snow = {d: 0.05, d + timedelta(days=1): 0.0}
    after = hours(d0, lambda t: 270.0, {datetime(2026, 1, 11, 15, 54, tzinfo=UTC): 0.001})
    before = hours(d0, lambda t: 270.0, {datetime(2026, 1, 11, 8, 54, tzinfo=UTC): 0.001})
    both = hours(d0, lambda t: 270.0, {datetime(2026, 1, 11, h, 54, tzinfo=UTC): 0.001 for h in (8, 15)})
    assert [ds.snow_7to7(d, r, snow) for r in (after, before, both)] == [0.05, 0.0, None]
    assert ds.snow_7to7(d, after, {d: 0.05}) is None      # tomorrow's record isn't in yet


# ----- the market -----
def m(kind, lo, hi, p):
    return {"strike_type": kind, "floor_f": lo, "cap_f": hi, "yes_bid": p - 0.01, "yes_ask": p + 0.01, "last": None}


def test_the_market_s_middle_temperature():
    ms = [m("less", None, 39, 0.1), m("between", 39, 40, 0.2), m("between", 41, 42, 0.4), m("greater", 42, None, 0.3)]
    assert ds.market_median(ms) == pytest.approx(f(41.5), abs=1e-3)
    assert ds.market_median(ms[:2] + ms[3:]) is None                          # a bucket is missing
    assert ds.market_median([m("less", None, 39, 0.7), m("greater", 38, None, 0.3)]) is None    # the middle is open-ended


# ----- the whole way through -----
@pytest.fixture
def desk(tmp_path, monkeypatch, nbp):
    (tmp_path / "config").symlink_to(config.ROOT / "config")
    place = {"id": "kbos", "code": "kbos", "name": "Boston Logan (KBOS)", "lat": 42.36, "lon": -71.01}
    head = {"kind": "daily", "run": "w1", "recorded_utc": "2026-12-19T14:30:00Z", "place": place}
    grid = {"max_temperature_k": [["2026-12-20T12:00:00Z", 13.0, f(40)]], "min_temperature_k": [["2026-12-20T00:00:00Z", 14.0, f(30)]],
            "precip_m": [["2026-12-20T12:00:00Z", 24.0, 0.002]], "snowfall_m": []}
    p = tmp_path / "ledger/officials/daily/2026/12/19/w1.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(json.dumps(head | x) for x in (
        {"source": "nws_grid", "series": grid}, nbp, {"source": "nbm_text", "product": "nbs", "error": "gone"})))
    model = tmp_path / "watch/models/ecmwf/20261219.jsonl"
    model.parent.mkdir(parents=True)
    day = {"date": "2026-12-20", "partial": False, "high_k": {"p10": f(33), "p50": f(35), "p90": f(36)}, "low_k": {}, "precip_m_p50": 0.0}
    model.write_text("\n".join(json.dumps({"run_utc": r, "pulled_utc": u, "places": [{"id": "kbos", "days": [d]}]}) for r, u, d in (
        ("2026-12-19T00:00:00Z", "2026-12-19T08:30:00Z", day),
        ("2026-12-19T06:00:00Z", "2026-12-19T15:30:00Z", {**day, "high_k": {"p50": f(38)}}))))
    t = tmp_path / "ledger/daytruth/2026/12/w2.jsonl"
    t.parent.mkdir(parents=True)
    t.write_text(json.dumps({"place": "kbos", "date": "2026-12-20", "high_k": f(38), "high_cal_k": f(38), "low_k": f(29),
                             "low_cal_k": f(25), "rain_m": 0.0, "rain_cal_m": 0.0, "snow_m": 0.0, "snow_cal_m": 0.0}))
    return tmp_path


def test_scoreboard_end_to_end(desk):
    rows = {(r["who"], r["var"]): r for r in ds.scored(desk)}
    assert rows["nws", "high"]["error"] == pytest.approx(2 * 5 / 9, abs=1e-3) and rows["nws", "high"]["lead"] == 1
    assert rows["blend", "high"]["error"] == pytest.approx(0, abs=1e-3) and rows["blend", "high"]["inside"]
    assert rows["ecmwf", "high"]["value"] == pytest.approx(f(35), abs=1e-3)      # the run held that morning, not the later one
    assert not rows["ecmwf", "high"]["inside"]
    s = ds.summary(list(rows.values()))["leads"]["1"]
    assert s["high"]["blend"]["beside_nws"]["closer"] == 1 and s["high"]["blend"]["beside_nws"]["margin_k"] is None
    assert s["rain"]["nws"] == {"n": 1, "hit": 0, "false_alarm": 1, "miss": 0, "both_dry": 0}


def test_what_bluebird_showed_that_morning_is_scored(desk):
    from datetime import datetime, timezone
    from bb import ledger
    line = lambda made, v: {"kind": "prediction", "issuer": "wn3_shown", "event": "wn3:kbos:2026-12-20:high", "made_utc": made, "status": "ok",
                            "quantiles": {"50": f(v), "90": f(v + 3)}, "frame": {"type": "screen_day", "place": "kbos", "group": "high", "date": "2026-12-20"}}
    for run, made, v in (("m20261218T121200Z", "2026-12-18T12:12:00Z", 30), ("m20261219T121200Z", "2026-12-19T12:12:00Z", 37), ("m20261219T201200Z", "2026-12-19T20:12:00Z", 38)):
        ledger.append([line(made, v)], run, datetime(2026, 12, 19, tzinfo=timezone.utc), root=desk / "ledger")
    got = [r for r in ds.scored(desk) if r["who"] == "shown"]
    assert [(r["var"], r["lead"], round(r["error"] * 1.8, 2)) for r in got] == [("high", 1, -1.0)]      # against the calendar day's 38


def test_an_evening_log_is_no_forecast_of_that_day_s_high(desk):
    p = desk / "ledger/officials/daily/2026/12/19/w1.jsonl"
    d = json.loads(p.read_text().splitlines()[0])
    d["series"]["max_temperature_k"] = [["2026-12-19T12:00:00Z", 13.0, f(41)], ["2026-12-20T12:00:00Z", 13.0, f(40)]]
    leads = lambda: {r["lead"] for r in ds.forecasts(desk) if r["who"] == "nws" and r["var"] == "high"}
    p.write_text(json.dumps(d))
    assert leads() == {0, 1}
    p.write_text(json.dumps(d | {"recorded_utc": "2026-12-19T23:27:00Z"}))
    assert leads() == {1}


def test_due_days_are_over_and_unwritten(desk):
    now = datetime(2026, 12, 22, 14, tzinfo=UTC)
    assert ds.due(desk, now)["kbos"][1] == [date(2026, 12, 19), date(2026, 12, 21)]
    assert ds.due(desk, datetime(2026, 12, 19, 15, tzinfo=UTC)) == {}


def test_margin_needs_whole_weeks():
    d0 = date(2026, 12, 7)
    rows = [((d0 + timedelta(days=k)).isoformat(), -0.5) for k in range(21)]
    assert ds.margin(rows) is None
    assert ds.margin(rows + [("2026-12-28", -0.5)]) == [-0.5, -0.5]
