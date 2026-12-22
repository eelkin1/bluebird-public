"""bb.baserate: crossings, checkpoints, weeks, intervals and tables, on built nights."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from bb import baserate, climo, config, units

from .test_climo import sandbox  # noqa: F401  (offline, tmp ROOT)

TEMPS = [40, 38, 36, 35, 34, 33, 32.9, 32, 31, 30, 29, 28, 30]   # °F, hourly from 18:51


def built_night(night: date, temps=TEMPS, minute=51, whole_c_at=None):
    a, b = climo.night_bounds(night)
    rows = []
    for i, f in enumerate(temps):
        t = a + timedelta(hours=i, minutes=minute)
        rows.append({"valid_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "t2m_k": units.f_to_k(f),
                     "td2m_k": units.f_to_k(20), "wind_ms": 1.0, "wind_dir_deg": 200.0,
                     "sky_cover": 0.0, "sky_base_m": None, "wxcodes": "", "altimeter_pa": 102000.0,
                     "t_whole_c": i == whole_c_at})
    return {"start_utc": a, "end_utc": b, "rows": rows, "coverage": {"ok": True}}


def test_wilson():
    lo, hi = baserate.wilson(30, 100)
    assert lo < 0.3 < hi and lo == pytest.approx(0.2307, abs=1e-3) and hi == pytest.approx(0.3798, abs=1e-3)
    assert baserate.wilson(0, 0) is None and baserate.wilson(0, 10)[0] == 0.0


def test_weeks():
    assert baserate.week_of(date(2027, 1, 8)) == 0 and baserate.week_of(date(2001, 1, 14)) == 0
    assert baserate.week_of(date(2001, 1, 15)) == 1 and baserate.week_of(date(2001, 2, 18)) == 5
    assert baserate.week_of(date(2001, 2, 19)) is None and baserate.week_of(date(2000, 12, 20)) is None
    assert baserate.week_label(0) == "08 Jan-14 Jan"


def test_crossing_uses_reports_only_and_both_hypotheses():
    d = date(2025, 1, 20)                                  # Monday night
    r = baserate.night_record(d, built_night(d))
    # 32.9 °F at 00:51 is not below 32.5; 32 °F at 01:51 is (H32); 31 °F at 02:51 is the first below 31.5 (H31).
    assert r["cross_h32_min"] == 7 * 60 + 51 and r["cross_h31_min"] == 8 * 60 + 51
    assert r["tmin_k"] == pytest.approx(units.f_to_k(28))
    assert r["t0200_k"] == pytest.approx(units.f_to_k(32))   # the 01:51 report
    assert r["week"] == 1 and r["weekday"] == "Mon" and r["winter"] == 2025 and r["usable"]


def test_checkpoints_and_dst_night():
    cfg = config.load("climo")
    d = date(2025, 1, 20)
    r = baserate.night_record(d, built_night(d))
    assert not baserate.crossed_by(r, "h32", "01:00", cfg)
    assert baserate.crossed_by(r, "h32", "02:00", cfg) and baserate.crossed_by(r, "h32", "02:30", cfg)
    assert baserate.checkpoint_minutes(date(2025, 3, 8), "02:00", cfg) == 8 * 60   # 02:00 EST
    # Spring forward: 01:00 EST -> 03:00 EDT; 07:00 local is only 12 h after 18:00.
    assert baserate.checkpoint_minutes(date(2025, 3, 8), "07:00", cfg) == 12 * 60


def test_whole_c_flag_follows_first_crossing():
    d = date(2025, 1, 20)
    r = baserate.night_record(d, built_night(d, whole_c_at=7))
    assert r["cross_h32_whole_c"] and not r["cross_h31_whole_c"]


def test_tables_and_weighting():
    d1, d2 = date(2025, 1, 20), date(2025, 1, 21)
    warm = [50] * 13
    recs = [baserate.night_record(d1, built_night(d1)), baserate.night_record(d2, built_night(d2, warm))]
    t = baserate.tables(recs, w32=0.9)
    wk = t["weeks"][1]
    assert wk["nights"] == 2
    assert wk["rates"]["h32.by_2am.all"]["p"] == 0.5 and wk["rates"]["h31.by_2am.all"]["p"] == 0.0
    assert wk["rates"]["weighted.by_2am.all"]["p"] == pytest.approx(0.45)
    assert wk["rates"]["h32.dawn.all"]["k"] == 1
    assert t["weeks"][0]["nights"] == 0 and t["weeks"][0]["rates"]["h32.dawn.all"]["p"] is None
    tw = t["two_am_minus_min"]["clear_calm"]
    assert tw["nights"] == 2 and tw["mean_k"] == pytest.approx((units.f_to_k(32) - units.f_to_k(28)) / 2)
    md = baserate.render_md(t)
    assert "| 15 Jan-21 Jan | 2 | " in md and "50%" in md


def test_write_all_offline(sandbox, monkeypatch):  # noqa: F811
    d = date(2025, 1, 20)
    monkeypatch.setattr(baserate, "all_nights", lambda cfg=None: [baserate.night_record(d, built_night(d))])
    t = baserate.write_all()
    out = sandbox / "data/climo/base_rates"
    assert json.loads((out / "tables.json").read_text())["nights_used"] == 1
    assert (out / "krdu_nights.csv").read_text().startswith("night,winter,weekday")
    assert (out / "tables.md").exists() and t["nights_used"] == 1
