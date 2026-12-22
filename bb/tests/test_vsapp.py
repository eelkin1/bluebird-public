"""bb.vsapp: the app baselines and scores (prereg 2.4 amendment 2)."""

import pytest

from bb import vsapp


def test_app_rules():
    assert vsapp.app1(32.0) == 0.95 and vsapp.app1(32.1) == 0.05
    assert vsapp.app2(32.0) == 0.95 and vsapp.app2(34.9) == 0.5 and vsapp.app2(35.1) == 0.05
    assert vsapp.k_to_f(273.15) == pytest.approx(32.0)


def test_scores():
    s = vsapp.scores([0.9, 0.1], [1, 0])
    assert s["brier"] == pytest.approx(0.01) and s["accuracy"] == 1.0


def test_ranking_top_two_gain():
    cfg = {"ecall": {"week_first_mmdd": "01-08"}}
    items = [{"night": f"2025-01-{d:02d}", "y": y, "k": k} for d, y, k in
             ((8, 1, 0.9), (9, 1, 0.8), (10, 0, 0.1), (11, 0, 0.2))]
    out = vsapp.ranking(items, "k", cfg)
    assert out == {"weeks": 1, "mean_gain": 0.5}
