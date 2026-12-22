"""Level 4.2: the app offset fit (prereg ops/prereg/4.2-offset.md) recovers known offsets from made-up data."""

import math
from datetime import date, timedelta

import numpy as np

from bb import offsetfit as of

F = of.F


def synth(mu_f, n_nights, tau_f=0.8, sigma_f=0.5, gamma_f=0.0, seed=0, start=date(2026, 12, 20)):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n_nights):
        u = rng.normal(0, tau_f)
        for h in (-0.5, 1.5):                       # 21:30 and 23:30
            g = mu_f + gamma_f * h + u + rng.normal(0, sigma_f)
            rows.append({"night": (start + timedelta(days=i)).isoformat(), "gap_k": g * F, "h": h})
    return rows


def test_recovers_a_known_offset():
    p = of.fit(synth(1.5, 10, seed=1), n_grid=40)
    assert p["n_nights"] == 10 and p["n_readings"] == 20
    assert abs(p["mu_k"] / F - 1.5) < 2.5 * p["mu_sd_k"] / F
    assert p["mu_sd_k"] / F < 0.6 and 0.2 < p["tau_k"] / F < 1.6


def test_ninety_percent_interval_covers_the_truth_about_nine_times_in_ten():
    hits = 0
    for seed in range(20):
        p = of.fit(synth(1.0, 8, seed=100 + seed), n_grid=30)
        lo, hi = p["mu_90_k"]
        hits += lo <= 1.0 * F <= hi
    assert 15 <= hits <= 20


def test_with_little_data_the_prior_holds_and_the_card_stays_provisional():
    p = of.fit(synth(3.0, 1, seed=3), n_grid=30)
    assert p["mu_sd_k"] / F > 0.5 and abs(p["mu_k"] / F) < 3.0          # shrunk toward 0
    sw = of.switch(p)
    assert sw["switch"] is False and sw["mean_k"] == 0.0 and math.isclose(sw["sd_k"], 2.0 * F) and sw["provisional"]


def test_switch_rule_needs_seven_nights():
    six, seven = of.fit(synth(1.0, 6, seed=4), n_grid=30), of.fit(synth(1.0, 7, seed=4), n_grid=30)
    assert of.switch(six)["switch"] is False
    s7 = of.switch(seven)
    assert s7["switch"] and s7["mean_k"] == seven["mu_k"]
    assert math.isclose(s7["sd_k"], math.hypot(seven["mu_sd_k"], seven["tau_k"]))


def test_trend_with_hour_is_found():
    p = of.fit(synth(0.0, 12, gamma_f=-0.8, tau_f=0.3, sigma_f=0.3, seed=5), n_grid=40)
    assert p["gamma_k_per_h"] < 0 and abs(p["gamma_k_per_h"] / F + 0.8) < 3 * p["gamma_sd_k_per_h"] / F


def test_interval_excluding_zero_is_flagged_for_owner():
    p = of.fit(synth(2.5, 10, tau_f=0.4, sigma_f=0.4, seed=6), n_grid=40)
    assert of.switch(p)["mu_interval_excludes_zero"]


def rec(tap, night, utc, tag="prompted", loc="27708", inwin=True, app_f=40):
    return {"tap_id": tap, "night": night, "read_utc": utc, "tag": tag, "location": loc, "in_window": inwin,
            "temp_k": (app_f - 32) / 1.8 + 273.15}


def test_selection_follows_the_prereg():
    krdu = (38 - 32) / 1.8 + 273.15
    recs = [rec("a", "2026-12-21", "2026-12-22T02:30:00Z"),                       # 21:30 ET, counts
            rec("b", "2026-12-21", "2026-12-22T05:30:00Z", tag="spontaneous"),    # sensitivity only
            rec("c", "2026-12-21", "2026-12-22T02:35:00Z", loc="kville_gps"),     # other location
            rec("d", "2026-12-21", "2026-12-22T01:00:00Z", inwin=False),          # out of window
            rec("e", "2026-12-19", "2026-12-20T02:30:00Z"),
            rec("f", "2026-12-21", "2026-12-22T04:30:00Z"),                       # no KRDU gap
            rec("g", "2026-12-22", "2026-12-23T05:30:00Z")]                       # 00:30 ET -> hour 24.5
    ctx = {t: {"context": {"krdu_k": krdu}} for t in "abcdeg"}
    prim = of.gaps(recs, ctx)
    assert [r["tap_id"] for r in prim] == ["a", "g"]
    assert math.isclose(prim[0]["gap_k"], 2 * F, abs_tol=1e-9) and math.isclose(prim[1]["h"], 2.5)
    assert [r["tap_id"] for r in of.gaps(recs, ctx, include_spontaneous=True)] == ["a", "b", "g"]


def test_report_with_no_readings_keeps_zero_offset():
    rep = of.report([], {})
    assert rep["primary"]["n_readings"] == 0 and rep["switch"]["switch"] is False and rep["switch"]["provisional"]
    assert of.to_f(of.F) == 1.0
