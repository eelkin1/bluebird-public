"""bb.history_check: grace windows, shift start, separation, unstated nights, CLI, offline."""

import json
from datetime import date, datetime

import pytest

from bb import climo, config, history_check as hc, units

from .test_obs_cli import FIX


def ev(start, until, related="yes", conf="high", reason="cold"):
    return {"start": datetime.fromisoformat(start), "until": datetime.fromisoformat(until),
            "related": related, "confidence": conf, "reason": reason, "posted": start}


def test_shift_start_is_next_day():
    assert hc.shift_start(date(2026, 1, 23), "02:30") == datetime(2026, 1, 24, 2, 30)
    assert hc.shift_start(date(2026, 1, 25), "01:00") == datetime(2026, 1, 26, 1, 0)


def test_covering_is_start_inclusive_until_exclusive():
    e = [ev("2026-01-25 20:00", "2026-01-26 01:00"), ev("2026-01-25 23:00", "2026-01-26 10:00", "unknown")]
    s = datetime(2026, 1, 26, 1, 0)
    assert hc.covering(e, s) == [e[1]]


def test_events_skip_programmed_and_non_weather(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    p = tmp_path / "ev.csv"
    p.write_text("posted_ET,event_type,grace_start_ET,grace_until_ET,weather_related,confidence,stated_reason\n"
                 "2020-02-21 00:00:00,night_grace,2020-02-21 00:00,2020-02-21 12:00,no,high,P-Checks\n"
                 "2020-01-20 18:00:00,night_grace,2020-01-20 18:00,2020-01-21 10:00,unknown,high,unstated\n"
                 "2020-01-20 19:00:00,event_grace,2020-01-20 19:00,2020-01-20 23:00,no,high,game\n")
    cfg = dict(config.load("climo"))
    cfg["history_checks"] = dict(cfg["history_checks"], events=["ev.csv"])
    evs = hc.load_events(cfg)
    assert len(evs) == 1 and evs[0]["related"] == "unknown"


def test_separation_reports_overlap():
    k = units.f_to_k
    facts = [{"label": 1, "x": k(25)}, {"label": 1, "x": k(34)}, {"label": 0, "x": k(33)},
             {"label": 0, "x": k(45)}, {"label": None, "x": k(10)}]
    s = hc.separation(facts, "x")
    assert s["graced"] == 2 and s["tented"] == 2 and s["overlap"]
    assert s["warmest_graced_k"] == pytest.approx(k(34)) and s["coldest_tented_k"] == pytest.approx(k(33))
    assert s["graced_above_coldest_tented"] == 1 and s["tented_below_warmest_graced"] == 1
    assert hc.separation([{"label": 1, "x": 1.0}], "x") == {"graced": 1, "tented": 0}


def test_cli_parse_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    text = (FIX / "iem" / "cli_krdu_2026_trim.json").read_bytes()
    climo.fetch_cli(2026, getter=lambda u, r: text)
    rows = json.loads(climo.cli_path(2026).read_text())
    assert [r["valid"] for r in rows] == ["2026-01-24", "2026-01-25", "2026-02-15"]   # April dropped
    d = climo.load_cli(2026)
    assert d["2026-01-24"]["snow_trace"] and d["2026-01-24"]["snow_m"] == 0.0
    assert d["2026-01-25"]["snow_m"] == pytest.approx(0.6 * 0.0254)
    assert d["2026-01-25"]["snowdepth_m"] == 0.0 and d["2026-01-25"]["low_k"] == pytest.approx(units.f_to_k(18))
    assert "station=KRDU" in climo.cli_url(2026) and "year=2026" in climo.cli_url(2026)


def test_render_md_lists_sections():
    k = units.f_to_k
    f = {"night": "2026-01-20", "weekday": "Tue", "label": 1, "type": "clear_calm", "krdu_min_to_s_k": k(25),
         "krdu_min_night_k": k(23), "rtma_min_to_s_k": k(23), "reasons": "unstated", "snow_m": 0.0,
         "snowdepth_max_m": 0.0, "ice_codes": ""}
    r = {"nights": 1, "observable": 1, "graced": 1, "tented": 0,
         "separation": {"krdu_min_to_s_k": {"graced": 1, "tented": 0}},
         "separation_without_low_conf": {"krdu_min_to_s_k": {"graced": 1, "tented": 0}},
         "low_confidence_nights": [], "unstated": [f], "snow": [], "ice": [], "facts": [f],
         "reconciliation": {"winters": 31, "all": {"freezing_share": 0.49, "mean_low_k": k(35)},
                            "seasons": {2026: {"nights": 42, "freezing": 25, "mean_low_k": k(32),
                                               "rank_freezing": 11, "rank_mean_low": 10}}}}
    md = hc.render_md(r)
    assert "Graces with no stated reason (1 nights)" in md and "2026-01-20: KRDU low to S 25°F" in md
    assert "rank 11 of 31" in md
