"""bb.snowlive: the town snow formula on an Open-Meteo pull. Offline; a made-up fit."""
from datetime import datetime, timedelta, timezone

import pytest

from bb import snowlive, snowfamilies, townsnow, valleysnow

UTC = timezone.utc
T0 = datetime(2030, 1, 24, tzinfo=UTC)
PAR, SHOW = [1.0, 0.5, 2.3, -0.05, 0.0, 0.2, 0.4, 0.0, 0.0, 1.0], 0.5


@pytest.fixture(autouse=True)
def made_up(monkeypatch):
    monkeypatch.setattr(snowlive, "_fit", lambda: {"par": PAR, "show": SHOW})
    monkeypatch.setattr(valleysnow, "ground", lambda f, a, b: 500.0)


def body(t=-4.0, hours=49):
    n = hours
    return {"latitude": 40.0, "longitude": -83.0, "hourly": {"time": [f"{T0 + timedelta(hours=h - 24):%Y-%m-%dT%H:%M}" for h in range(n + 24)],
            **{f"{v}{m}": [x] * (n + 24) for m in ("", "_member01") for v, x in (("precipitation", 0.5), ("temperature_2m", t), ("dew_point_2m", t))}}}


@pytest.mark.parametrize("fam", ["ecmwf", "gefs"])
def test_the_readers_of_the_columns_get_the_formulas_depth(fam):
    cols = snowlive.columns(fam, body(), 500.0, T0)
    native = snowfamilies.QUICK_FAMILIES[fam]["native"]
    ends = snowfamilies.window_ends(T0, T0 + timedelta(hours=12), T0 + timedelta(hours=36), native)
    got = snowfamilies.member_totals({"time": body()["hourly"]["time"]} | cols, ends, "snowfall")
    want = float(townsnow.step_snow(PAR, 12.0, -4.0, 0.0)) * SHOW          # 24 h of 0.5 mm
    assert {k: v * 10 * 10 / 7 for k, v in got.items()} == pytest.approx({"_control": want, "_member01": want})


def test_a_hill_keeps_snow_that_the_valley_loses():
    warm = body(t=2.0)
    town, hill = (sum(x or 0 for x in snowlive.columns("ecmwf", warm, z, T0)["snowfall"]) for z in (300.0, 1000.0))
    assert hill > 5 * town


def test_a_missing_hour_leaves_its_step_out():
    b = body()
    b["hourly"]["precipitation"][30] = None
    col = snowlive.columns("ecmwf", b, 500.0, T0)["snowfall"]
    assert col[28:31] == [None] * 3 and None not in col[1:28] and None not in col[31:]


def test_the_steps_change_where_the_models_do():
    t = [T0 + timedelta(hours=h) for h in range(-6, 160)]
    e = snowlive.block_ends("ecmwf", T0, t)
    assert e[0] == (T0 - timedelta(hours=3), 3) and (T0 + timedelta(hours=144), 3) in e and (T0 + timedelta(hours=150), 6) in e


def test_the_spread_softens_a_yes_or_no():
    assert 0.5 < snowlive.chance([0.015] * 20, 0.0254) < 0.8               # shown at half: the curve allows for members that run high
    assert snowlive.chance([0.0] * 20, 0.0254) < 1e-6 and snowlive.amount([0.0] * 20, 0.9) == 0


def test_the_amounts_agree_with_the_chances():
    tot = [0.0] * 5 + [0.03, 0.05, 0.08] * 5
    for q in (0.4, 0.5, 0.9):
        assert snowlive.chance(tot, snowlive.amount(tot, q)) == pytest.approx(1 - q, abs=0.01)
    assert snowlive.amount(tot, 0.1) == 0                                  # a fifth of the members have none


def test_off_changes_nothing_and_on_reaches_the_event(monkeypatch):
    import json
    from types import SimpleNamespace
    b = body() | {"elevation": 500.0}
    b["hourly"] |= {f"snowfall{m}": [0.35] * 73 for m in ("", "_member01")}       # ten to one
    meta = json.dumps({"last_run_initialisation_time": int(T0.timestamp())}).encode()
    get = lambda u: meta if u.endswith("meta.json") else json.dumps(b).encode()
    ev = SimpleNamespace(kind="snow_total", op=">=", threshold=0.13, lat=40.0, lon=-83.0, start=T0 + timedelta(hours=12), end=T0 + timedelta(hours=36), hit=lambda v: v >= 0.13)
    off, _ = snowfamilies.one("geps", ev, T0 + timedelta(hours=6), get)
    assert off["p"] == 0 and off["total_p50_m"] == pytest.approx(0.12) and "10:1" in off["product"]
    assert snowfamilies.begun_gefs_entry(ev, T0 + timedelta(hours=6), get) is None
    monkeypatch.setattr(snowlive, "cfg", lambda: {"enabled": True, "families": ["geps", "gefs"]})
    on, _ = snowfamilies.one("geps", ev, T0 + timedelta(hours=6), get)
    assert on["total_p50_m"] == pytest.approx(float(townsnow.step_snow(PAR, 12.0, -4.0, 0.0)) / 1000, rel=0.02)
    assert 0.3 < on["p"] < 0.95 and "town formula" in on["product"]
    assert snowfamilies.begun_gefs_entry(ev, T0 + timedelta(hours=6), get)[0]["family"] == "gefs"


def test_valley_town_and_hills_from_the_same_members(monkeypatch):
    import json
    from types import SimpleNamespace
    b = body(t=1.5)
    get = lambda u: json.dumps({"last_run_initialisation_time": int(T0.timestamp())} if u.endswith("meta.json") else b).encode()
    ev = SimpleNamespace(kind="snow_total", op=">=", threshold=0.0254, lat=40.0, lon=-83.0, start=T0 + timedelta(hours=12), end=T0 + timedelta(hours=36))
    monkeypatch.setattr(snowlive, "cfg", lambda: {"enabled": True, "families": ["ecmwf", "gefs", "geps"]})
    monkeypatch.setattr(snowlive, "three_heights", lambda a, b: {"valley": 250, "town": 400, "hills": 800})
    h = snowlive.by_height(ev, T0 + timedelta(hours=6), get)
    assert h["valley"]["p50_m"] < h["town"]["p50_m"] < h["hills"]["p50_m"] and h["valley"]["p"] < h["hills"]["p"]
    monkeypatch.setattr(snowlive, "three_heights", lambda a, b: None)
    assert snowlive.by_height(ev, T0 + timedelta(hours=6), get) is None


def test_the_trip_days_count_the_formula_too(monkeypatch):
    import json
    b = body() | {"elevation": 500.0}
    b["hourly"] |= {f"snowfall{m}": [0.35] * 73 for m in ("", "_member01")}
    get = lambda u: json.dumps({"last_run_initialisation_time": int(T0.timestamp())} if u.endswith("meta.json") else b).encode()
    wins = [("2030-01-24", T0 + timedelta(hours=6), T0 + timedelta(hours=30))]
    monkeypatch.setattr(snowlive, "cfg", lambda: {"enabled": True, "families": ["ecmwf"]})
    got, _ = snowfamilies.windows(40.0, -83.0, wins, {"snow_lo": 0.13}, T0, get, fams={"ecmwf": snowfamilies.FAMILIES["ecmwf"]})
    e = got["2030-01-24"]["ecmwf"]
    assert e["town"] and 0.3 < e["snow_lo"] < 0.95
