"""Backtest pulls for nights 3-7 ice and snow (fix thread t20261212T124720Z, JC-F1)."""

from datetime import date, datetime, timezone

from bb import kvicesnowbt as bt


def test_weather_codes():
    assert bt.has("-SN BR", bt.SNOW_WX) and bt.has("+PLSN", bt.SNOW_WX) and bt.has("-FZRA", bt.ICE_WX)
    assert not bt.has("BLSN", bt.SNOW_WX) and not bt.has("RA BR", bt.SNOW_WX) and not bt.has("", bt.ICE_WX)


def test_window_is_18_local_to_shift_start():
    a, b = bt.window(date(2025, 1, 21))                     # Tue: S = 01:00 EST
    assert a == datetime(2025, 1, 21, 23, tzinfo=timezone.utc) and b == datetime(2025, 1, 22, 6, tzinfo=timezone.utc)
    a, b = bt.window(date(2025, 1, 24))                     # Fri: S = 02:30
    assert b == datetime(2025, 1, 25, 7, 30, tzinfo=timezone.utc)


def test_issuances_cover_every_night_at_leads_3_to_7():
    iss = bt.issuances("2020-21")
    start, end = bt.winter_dates("2020-21")
    nights = {d.toordinal() + k - 1 for d in iss for k in range(3, 8)}
    assert all(n in nights for n in range(start.toordinal(), end.toordinal() + 1))
    assert iss[1].toordinal() - iss[0].toordinal() == 2


def test_outcomes_from_recorded_text():
    acis = '{"data": [["2025-01-21", "20", "0.20", "2.5"], ["2025-01-22", "15", "0.00", "0.0"]]}'
    asos = "station,valid,wxcodes\nRDU,2025-01-22 01:51,-SN\nRDU,2025-01-22 03:51,-FZRA\nRDU,2025-01-22 12:51,-FZDZ\n"

    def get(u, rng=None):
        return (acis if "rcc-acis" in u else asos).encode()

    old = bt.winter_dates
    bt.winter_dates = lambda w: (date(2025, 1, 21), date(2025, 1, 21))
    try:
        rows = bt.outcome_rows("x", get)
    finally:
        bt.winter_dates = old
    assert rows == [{"night": "2025-01-21", "snow_in_day": 2.5, "snow_in_next": 0.0, "snow_wx": 1, "ice_wx": 1,
                     "obs": 2, "snow_event": 1, "ice_event": 1}]


def test_score_guard_and_storm_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "out_dir", lambda: tmp_path)
    w = "2020-21"
    out = ["night,snow_in_day,snow_in_next,snow_wx,ice_wx,obs,snow_event,ice_event"]
    gefs = ["issued,lead,night,cycle,n,p_snow_2in,p_ice_001in,buckets"]
    for i in range(100):
        n = date(2021, 1, 1).toordinal() + i
        night = date.fromordinal(n).isoformat()
        ev = int(i == 50)
        out.append(f"{night},0,0,0,{ev},10,0,{ev}")
        gefs.append(f"x,3,{night},c,31,0.0,{0.5 if i in (50, 51) else 0.0},84 90")
    (tmp_path / f"outcomes_{w}.csv").write_text("\n".join(out) + "\n")
    (tmp_path / f"gefs_{w}.csv").write_text("\n".join(gefs) + "\n")
    rep = bt.score([w])
    ice = rep["paths"]["ice"]
    assert ice["dry_rows"] == 99 and ice["share_dry_p_ge_high"] == round(1 / 99, 4) and ice["guard_pass"]
    assert ice["event_nights"] == ["2021-02-20"] and ice["p1_mean_gain"] > 0
    assert any(r["night"] == "2021-02-21" and r["p"] == 0.5 for r in ice["storm_replay"])
    assert rep["paths"]["snow"]["guard_pass"] and rep["paths"]["snow"]["event_rows"] == 0
