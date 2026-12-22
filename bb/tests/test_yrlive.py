"""Level 4.4a segment 10: the fitted blend F live (bb.yrlive, bb.baseline). Synthetic inputs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bb import baseline, events, yrlive

FIT = {"KBOS temp_max": {"seasons": ["DJF", "MAM", "JJA", "SON"], "a_season": {"DJF": -0.5, "MAM": 0, "JJA": 0, "SON": 0},
                         "b": {"members": 0.1, "nbm": 0.2, "wn3": 0.7}, "c": 0.1, "d": 1.0, "e": 0.0,
                         "valid_season": "any", "show_outside_valid": False},
       "KRDU temp_max": {"seasons": ["MAM", "JJA", "SON"], "a_season": {"DJF": 0, "MAM": 0, "JJA": 0, "SON": 0},
                         "b": {"members": 0.1, "nbm": 0.2, "wn3": 0.7}, "c": 0.1, "d": 1.0, "e": 0.0,
                         "valid_season": [[3, 16], [11, 30]], "show_outside_valid": True}}
NOW = datetime(2027, 1, 14, 20, tzinfo=timezone.utc)          # 3 pm EST on the 14th: the 15th is day 1
KBOS = (42.3606, -71.0097)
KRDU = (35.8776, -78.7875)
INIT = datetime(2027, 1, 14, 12, tzinfo=timezone.utc)


def _ev(ll, start, end, kind="temp_max", op=">", thr=275.0):
    return events.Event("E1", kind, op, thr, start, end, ll[0], ll[1], "x")


def _paths():
    out = []
    for src, n, step in (("gefs", 5, 3), ("ecmwf", 5, 3)):
        for k in range(n):
            vals = {INIT + timedelta(hours=h): 272.0 + k * 0.5 for h in range(0, 170, step)}
            out.append(events.MemberPath(src, f"{src}{k}", INIT, step, vals))
    return out


NBM_DAY = {"product": "NBM qmd", "pcts": {"10": 271.0, "50": 273.0, "90": 275.0}}
WN3 = {"grid_hourly": [[272.0, 274.0, 276.0]] * 24, "grid_init_utc": "2027-01-14T12:00:00Z"}
DAY = datetime(2027, 1, 15, 5, tzinfo=timezone.utc)


def test_calendar_day_in_lst_or_edt():
    assert yrlive.lst_day(_ev(KBOS, DAY, DAY + timedelta(days=1))).isoformat() == "2027-01-15"
    edt = datetime(2027, 7, 15, 4, tzinfo=timezone.utc)
    assert yrlive.lst_day(_ev(KBOS, edt, edt + timedelta(days=1))).isoformat() == "2027-07-15"
    assert yrlive.lst_day(_ev(KBOS, DAY, DAY + timedelta(hours=12))) is None


def test_f_entry_at_kbos():
    fb, why = yrlive.f_entry(_ev(KBOS, DAY, DAY + timedelta(days=1)), _paths(), NBM_DAY, WN3, FIT, NOW)
    assert why is None and fb["station"] == "KBOS" and fb["season"] == "DJF" and fb["lead_day"] == 1
    assert fb["label"] == "calibrated"
    # mu = -0.5 + 0.1 * mbar(273) + 0.2 * 273 + 0.7 * max p50 (274)
    assert abs(fb["mu_k"] - (-0.5 + 0.1 * 273.0 + 0.2 * 273.0 + 0.7 * 274.0)) < 0.02
    assert 0 < fb["p"] < 1


def test_f_entry_refuses_outside_what_shipped():
    low = _ev(KBOS, DAY, DAY + timedelta(days=1), kind="temp_min", op="<")
    assert "not shipped" in yrlive.f_entry(low, _paths(), NBM_DAY, WN3, FIT, NOW)[1]
    night = _ev(KBOS, DAY, DAY + timedelta(hours=12))
    assert "calendar day" in yrlive.f_entry(night, _paths(), NBM_DAY, WN3, FIT, NOW)[1]
    assert "grid hours" in yrlive.f_entry(_ev(KBOS, DAY, DAY + timedelta(days=1)), _paths(), NBM_DAY, {}, FIT, NOW)[1]


def test_krdu_winter_highs_show_f_labelled_uncalibrated():
    fb, why = yrlive.f_entry(_ev(KRDU, DAY, DAY + timedelta(days=1)), _paths(), NBM_DAY, WN3, FIT, NOW)
    assert why is None and fb["label"] == "uncalibrated"


def _paths_at(init):
    return [events.MemberPath("gefs", f"g{k}", init, 3, {init + timedelta(hours=h): 272.0 + k for h in range(0, 170, 3)})
            for k in range(5)]


def test_krdu_march_15_vs_16():
    for day, label in ((15, "uncalibrated"), (16, "calibrated")):
        s = datetime(2027, 3, day, 5, tzinfo=timezone.utc)
        init, now = s - timedelta(hours=17), s - timedelta(hours=9)
        fb, why = yrlive.f_entry(_ev(KRDU, s, s + timedelta(days=1)), _paths_at(init), NBM_DAY, WN3, FIT, now)
        assert why is None and fb["label"] == label, (day, why)


def test_lead_is_by_the_calendar_day_asked():
    """Review B1: days 0 and 3 never get F; days 1 and 2 do, at any of four member run times in the band."""
    asked = datetime(2027, 1, 14, 20, tzinfo=timezone.utc)                 # 3 pm EST on the 14th
    for lead_day in (0, 1, 2, 3):
        s = DAY + timedelta(days=lead_day - 1)
        for run in (0, 6, 12, 18):
            init = datetime(2027, 1, 14, run, tzinfo=timezone.utc)
            fb, why = yrlive.f_entry(_ev(KBOS, s, s + timedelta(days=1)), _paths_at(init), NBM_DAY, WN3, FIT, asked)
            lead_h = (s - init).total_seconds() / 3600
            if lead_day in (1, 2) and 11 <= lead_h <= 54:
                assert why is None and fb["lead_day"] == lead_day, (lead_day, run, why)
            else:
                assert fb is None, (lead_day, run)


def test_nbm_day_entry_picks_the_fitted_window():
    rows = [{"kind": "temp_max", "start_utc": "2027-01-15T12:00:00Z", "end_utc": "2027-01-16T06:00:00Z",
             "product": "p", "cycle_utc": "c", "pcts": {"50": 1}},
            {"kind": "temp_max", "start_utc": "2027-01-16T12:00:00Z", "end_utc": "2027-01-17T06:00:00Z",
             "product": "p", "cycle_utc": "c", "pcts": {"50": 2}}]
    assert yrlive.nbm_day_entry(_ev(KBOS, DAY, DAY + timedelta(days=1)), rows)["pcts"] == {"50": 1}


def test_event_baseline_uses_f_and_keeps_g_as_reference(monkeypatch):
    monkeypatch.setattr(yrlive, "fits", lambda: FIT)
    yrlive.ASKED.set(NOW)
    ej = {"id": "E1", "variable": "air_temperature", "statistic": "max",
          "threshold": {"op": ">", "value": 275.0}, "place": {"kind": "point", "lat": KBOS[0], "lon": KBOS[1], "name": "Boston"},
          "window": {"start_utc": "2027-01-15T05:00:00Z", "end_utc": "2027-01-16T05:00:00Z"}}
    nbm = {"product": "NBM", "start_utc": "2027-01-15T05:00:00Z", "end_utc": "2027-01-16T05:00:00Z",
           "pcts": {"10": 271.0, "50": 273.0, "90": 275.0}, "day": NBM_DAY}
    out = baseline.event_baseline(ej, _paths(), nbm, wn3_entry=WN3)
    assert out["label"] == "calibrated" and out["basis"] == "fitted_blend"
    assert out["p_uncalibrated"] is not None and out["p_base"] == out["fitted_blend"]["p"]


def test_a_direct_move_shifts_f(monkeypatch):
    from bb import assemble
    monkeypatch.setattr(yrlive, "fits", lambda: FIT)
    yrlive.ASKED.set(NOW)
    ej = {"id": "E1", "variable": "air_temperature", "statistic": "max",
          "threshold": {"op": ">", "value": 275.0}, "place": {"kind": "point", "lat": KBOS[0], "lon": KBOS[1], "name": "B"},
          "window": {"start_utc": "2027-01-15T05:00:00Z", "end_utc": "2027-01-16T05:00:00Z"}}
    nbm = {"product": "NBM", "start_utc": "2027-01-15T05:00:00Z", "end_utc": "2027-01-16T05:00:00Z",
           "pcts": {"10": 271.0, "50": 273.0, "90": 275.0}, "day": NBM_DAY}
    p0 = assemble.event_probability(ej, _paths(), nbm, [], wn3_entry=WN3)
    up = assemble.event_probability(ej, _paths(), nbm, [{"event": "E1", "status": "applied", "delta_k": 1.0}], wn3_entry=WN3)
    assert abs(p0["p"] - p0["p_base"]) < 1e-3 and up["p"] > p0["p"]
