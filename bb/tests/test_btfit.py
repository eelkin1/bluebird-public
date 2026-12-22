"""Level 2.3 segment 7: calibration fit (MAP logistic on soft labels, leave-one-winter-out)."""

import math

import numpy as np
import pytest

from bb import btfit

CFG = {"fit": {"logit_clip": [0.01, 0.99], "prior_sd": {"intercept": 1.5, "slope": 1.0},
               "max_iter": 50, "tol": 1e-9}}


def test_logit_clips_at_the_registered_bounds():
    assert btfit.L(0.0) == pytest.approx(math.log(0.01 / 0.99))
    assert btfit.L(1.0) == pytest.approx(math.log(0.99 / 0.01))
    assert btfit.L(0.5) == 0.0


def test_fit_map_recovers_coefficients_with_weak_priors():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(4000, 2))
    X = np.column_stack([np.ones(len(x)), x])
    true = np.array([-1.0, 1.5, -0.5])
    y = 1 / (1 + np.exp(-(X @ true)))          # soft labels: the probabilities themselves
    beta = btfit.fit_map(X, y, np.array([100.0, 100.0, 100.0]))
    assert beta == pytest.approx(true, abs=1e-6)


def test_prior_shrinks_toward_zero():
    X = np.column_stack([np.ones(6), [-1, -1, -1, 1, 1, 1]])
    y = np.array([0, 0, 0, 1, 1, 1], dtype=float)  # separable: unpenalised slope diverges
    beta = btfit.fit_map(X, y, np.array([1.5, 1.0]))
    assert 0 < beta[1] < 3 and abs(beta[0]) < 1e-9


def test_model_standardises_with_training_moments():
    rng = np.random.default_rng(2)
    X = rng.normal(5.0, 3.0, size=(500, 1))
    y = (X[:, 0] > 5).astype(float)
    m = btfit.Model(CFG).fit(X, y)
    assert m.mu[0] == pytest.approx(X.mean()) and m.sd[0] == pytest.approx(X.std())
    p = m.predict(np.array([[0.0], [10.0]]))
    assert p[0] < 0.1 and p[1] > 0.9
    d = m.as_dict(["core"])
    assert set(d["beta"]) == {"intercept", "core"}


def test_obs_input_only_at_2134():
    assert "obs" not in btfit.inputs("A", "16:22")
    assert btfit.inputs("A", "21:34") == ["core", "qmd", "gefs", "obs"]
    assert btfit.inputs("B", "16:22") == ["core", "qmd", "gefs", "ecmwf"]


def _rows():
    rng = np.random.default_rng(3)
    rows = []
    for w in (2021, 2022, 2023):
        for i in range(30):
            xc = float(rng.normal())
            rows.append({"night": f"{w}-01-{i + 1:02d}", "winter": w, "x_core_s": xc, "x_qmd": float(rng.normal()),
                         "y_s": float(rng.random() < 1 / (1 + math.exp(-2 * xc)))})
    rows[0]["y_s"] = None
    rows[1]["x_qmd"] = None
    return rows


def test_usable_drops_missing_label_or_input():
    use = btfit.usable(_rows(), ["core", "qmd"], "s")
    assert len(use) == 88
    assert btfit.matrix(use, ["core", "qmd"], "s").shape == (88, 2)


def test_lowo_never_trains_on_the_winter_it_predicts(monkeypatch):
    use = btfit.usable(_rows(), ["core"], "s")
    seen = []
    real_fit = btfit.Model.fit

    def spy(self, X, y):
        seen.append(len(X))
        return real_fit(self, X, y)

    monkeypatch.setattr(btfit.Model, "fit", spy)
    p = btfit.lowo(use, ["core"], "s", CFG)
    assert len(p) == len(use)
    sizes = {w: sum(r["winter"] != w for r in use) for w in (2021, 2022, 2023)}
    assert sorted(seen) == sorted(sizes.values())


def test_raw_blend_is_the_product_document_formula():
    r = {"raw_core_s": 0.2, "raw_gefs_s": 0.4, "raw_qmd": 0.5}
    assert btfit.raw_blend(r, "s") == pytest.approx(0.5 * 0.3 + 0.5 * 0.5)
    r["raw_qmd"] = None
    assert btfit.raw_blend(r, "s") is None
