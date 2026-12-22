"""bb.callmodel: the call-model estimator, Firth variant and the Delta rule (synthetic data)."""

import numpy as np
import pytest

from bb import callmodel


def synth(n=400, a=-0.5, b=1.3, kfrac=0.0, seed=1):
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 2, n)
    k = np.where(rng.random(n) < kfrac, 0.6, 0.0)
    p = k + (1 - k) / (1 + np.exp(-(a + b * x)))
    y = (rng.random(n) < p).astype(float)
    return x, y, k


def test_fit_recovers_parameters_with_weak_prior():
    x, y, k = synth(n=4000)
    wide = {"mean": np.array([0.0, 1.0]), "sd": np.array([100.0, 100.0])}
    th = callmodel.fit(x, y, k, wide)
    assert th["a"] == pytest.approx(-0.5, abs=0.15) and th["b"] == pytest.approx(1.3, abs=0.15)
    assert th["b_90"][0] < th["b"] < th["b_90"][1]


def test_fit_accounts_for_the_fixed_paths():
    x, y, k = synth(n=4000, kfrac=0.3, seed=2)
    wide = {"mean": np.array([0.0, 1.0]), "sd": np.array([100.0, 100.0])}
    with_k = callmodel.fit(x, y, k, wide)
    without = callmodel.fit(x, y, np.zeros_like(k), wide)
    assert with_k["a"] == pytest.approx(-0.5, abs=0.2)
    assert without["a"] > with_k["a"] + 0.2       # ignoring K pushes the intercept up


def test_prior_holds_under_perfect_separation():
    x = np.array([-3, -2, -1, 1, 2, 3], float)
    y = np.array([0, 0, 0, 1, 1, 1], float)
    th = callmodel.fit(x, y, np.zeros(6))
    assert np.isfinite(th["b"]) and 0.5 < th["b"] < 3.0
    fi = callmodel.firth(x, y)
    assert np.isfinite(fi["b"]) and fi["b"] > 0


def test_cv_and_delta_rule():
    rng = np.random.default_rng(3)
    rows = []
    for i in range(60):
        xs = rng.normal(0, 2)
        y = int(rng.random() < 1 / (1 + np.exp(-1.5 * xs)))
        rows.append({"night": f"n{i}", "spell": f"s{i // 3}", "season": "a" if i < 30 else "b", "y": y, "k": 0.0,
                     "x0": xs, "x2": xs + rng.normal(0, 3), "x4": rng.normal(0, 2)})
    out = callmodel.choose_delta(rows)
    assert out["best"] == 0 and out["chosen"] == 0
    p = callmodel.cv(rows, 0, "season")
    assert set(p) == {r["night"] for r in rows}


def test_one_se_rule_prefers_smaller_delta_when_close():
    rows = []
    rng = np.random.default_rng(4)
    for i in range(80):
        xs = rng.normal(0, 2)
        y = int(rng.random() < 1 / (1 + np.exp(-1.0 * xs)))
        rows.append({"night": f"n{i}", "spell": f"s{i}", "season": "a", "y": y, "k": 0.0,
                     "x0": xs + rng.normal(0, 0.05), "x2": xs, "x4": xs + rng.normal(0, 0.05)})
    out = callmodel.choose_delta(rows)
    assert out["chosen"] <= out["best"]
