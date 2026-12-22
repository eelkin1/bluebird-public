"""Level 2.3 segment 8: scoring (bar, bootstrap, CORP, offset spread, moved qmd line)."""

import numpy as np
import pytest

from bb import btnbm, btscore


def test_bss_interval_is_reproducible_and_brackets_the_estimate():
    rng = np.random.default_rng(0)
    y = (rng.random(120) < 0.3).astype(float)
    p = np.clip(0.3 + 0.5 * (y - 0.3) + rng.normal(0, 0.1, 120), 0.01, 0.99)
    c = np.full(120, 0.3)
    blocks = [(i // 42, (i % 42) // 7) for i in range(120)]
    a = btscore.bss_interval(p, y, c, blocks, 500, 23)
    assert a == btscore.bss_interval(p, y, c, blocks, 500, 23)
    assert a[1] < a[0] < a[2]


def test_pav_is_monotone_and_corp_adds_up():
    rng = np.random.default_rng(1)
    p = rng.random(200)
    y = (rng.random(200) < p).astype(float)
    r = btscore.pav(p, y)
    assert np.all(np.diff(r[np.argsort(p)]) >= -1e-12)
    d = btscore.corp(p, y)
    assert btscore.brier(p, y) == pytest.approx(d["mcb"] - d["dsc"] + d["unc"], abs=2e-5)


def test_calibration_slope_near_one_for_calibrated_forecasts():
    rng = np.random.default_rng(2)
    p = rng.uniform(0.02, 0.98, 20000)
    y = (rng.random(20000) < p).astype(float)
    assert btscore.calibration_slope(p, y) == pytest.approx(1.0, abs=0.05)


def test_gauss_hermite_nodes_match_the_offset_moments():
    nodes = btscore.gh_nodes(1.11, 5)
    w = np.array([x[1] for x in nodes]); d = np.array([x[0] for x in nodes])
    assert w.sum() == pytest.approx(1.0)
    assert (w * d).sum() == pytest.approx(0.0, abs=1e-12)
    assert (w * d ** 2).sum() == pytest.approx(1.11 ** 2)


def test_climatology_leaves_out_the_scored_winter():
    hist = [{"winter": 2021, "week": 0, "01:00": 270.0}, {"winter": 2022, "week": 0, "01:00": 280.0},
            {"winter": 2023, "week": 1, "01:00": 270.0}]
    lines = {"h32": 273.4, "h31": 272.9}
    assert btscore.clim_ref(hist, 2021, 0, "01:00", lines, 0.9) == 0.0
    assert btscore.clim_ref(hist, 2022, 0, "01:00", lines, 0.9) == 1.0


def test_track_record_lines():
    t = btscore.track_record([0.7, 0.65, 0.2, 0.1, 0.5], [1, 0, 0, 1, 1])
    assert t == {"hi": {"said": 2, "froze": 1.0}, "lo": {"said": 2, "froze": 1.0}}


def test_track_record_quotes_the_live_model_when_scored():
    from bb import kvtext
    track = {"hi": {"said": 10, "froze": 9.0}, "lo": {"said": 20, "froze": 1.0}}
    rp = {"replay": {"16:22": {"track": {"hi": {"said": 3, "froze": 3}, "lo": {"said": 4, "froze": 0}}}}}
    old = {"shipped": {"16:22|s": {"bss": 0.5, "bss_lo": 0.4, "bss_hi": 0.6}},
           "cells": {"16:22|s": {"track": {"hi": {"said": 1, "froze": 1.0}, "lo": {"said": 1, "froze": 0.0}}}}}
    a = kvtext.track_record(old, rp)
    b = kvtext.track_record(old | {"shipped_live": {"bss": 0.74, "bss_lo": 0.66, "bss_hi": 0.8, "track": track}}, rp)
    assert "0.50" in a["lines"][3] and "1 of 1" in a["lines"][0]
    assert "0.74" in b["lines"][3] and "9 of 10" in b["lines"][0]


def test_passes_needs_both_calibration_and_interval():
    s = {"cal_large": 0.05, "bss_lo": 0.01, "bss": 0.2}
    assert btscore.passes(s)["bar"]
    assert not btscore.passes(s | {"bss_lo": -0.01})["bar"]
    assert not btscore.passes(s | {"cal_large": -0.13})["bar"]


QMD = {"tmin_prob_lt273": 40.0, "tmin_p5": 268.0, "tmin_p10": 269.0, "tmin_p25": 271.0, "tmin_p50": 273.5,
       "tmin_p75": 275.0, "tmin_p90": 277.0, "tmin_p95": 278.0}


def test_moved_qmd_line_keeps_the_stored_value_at_zero_and_is_monotone():
    assert btnbm.qmd_prob_moved(QMD, 0.0) == pytest.approx(0.40)
    vals = [btnbm.qmd_prob_moved(QMD, s) for s in (-3, -1.5, 0, 1.5, 3)]
    assert all(b > a for a, b in zip(vals, vals[1:]))
    assert 0 <= vals[0] and vals[-1] <= 1
    crossed = btnbm.qmd_prob_moved(QMD | {"tmin_p90": 278.0, "tmin_p95": 277.9}, 1.0)  # rounding cross
    assert crossed is not None and 0.4 < crossed <= 1


def test_ecmwf_rule_needs_brier_tib_and_four_winters(monkeypatch):
    by, a, b = {}, {}, {}
    for w in range(2021, 2027):
        for i in range(10):
            n = f"{w}-01-{i + 10}"
            y = float(i % 2)
            by[(n, "16:22")] = {"winter": w, "y_s": y}
            a[n] = 0.4 if y else 0.3
            b[n] = (0.45 if y else 0.25) if w < 2025 else (0.35 if y else 0.35)   # B better in 4 winters
    preds = {("16:22", "s", "A"): a, ("16:22", "s", "B"): b}
    tib = {"A": 0.06, "B": 0.05}
    monkeypatch.setattr(btscore, "threshold_brier", lambda raw, v, cfg, nights=None: {"tib": tib[v], "nights": 60})
    cfg = {"score": {"ecmwf_min_winters": 4}}
    r = btscore.ecmwf_rule(preds, by, None, cfg)
    assert r["b_wins"] == 4 and r["b_ships"] is (r["brier_b"] < r["brier_a"])
    tib["B"] = 0.07
    assert not btscore.ecmwf_rule(preds, by, None, cfg)["b_ships"]
