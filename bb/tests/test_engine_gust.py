"""The wind test's own arithmetic (ops/prereg/engine-gust.md): reading the Blend between its numbers, learning only from the past, counting misses."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "data/gust"))
import gust_score as G


def rows(n=4, mid=12.0):
    q = np.broadcast_to(mid + (np.array(G.QS) - 50) * .08, (n, 19)).astype("f4")
    return {"y": np.full(n, 30.0), "q": q, "p17": np.full(n, .02), "p21": np.full(n, .004), "p24": np.full(n, .0), "gefs": np.full((n, 31), 20.0), "ec": np.full((n, 25), 5.0)}


def test_the_blend_is_read_at_its_own_numbers():
    T = rows()
    for q in (25, 50, 75):
        kt = float(T["q"][0, G.QS.index(q)]) / G.KT + .5
        assert abs(G.blend_at(T, kt)[0] - (1 - q / 100)) < 1e-6
    a = [G.blend_at(T, k)[0] for k in range(15, 60)]
    assert all(x >= y for x, y in zip(a, a[1:])) and a[-1] < .01
    assert abs(G.blend_at(T, 35)[0] - .02) < .003                     # its published chance of more than 34 knots


def test_todays_rule_is_half_the_blend_and_half_the_ensembles():
    T = rows()
    assert np.allclose(G.now_at(T, 30), (G.blend_at(T, 30) + .5) / 2)
    T["gefs"][:] = T["ec"][:] = np.nan
    assert np.allclose(G.now_at(T, 30), G.blend_at(T, 30))


def test_it_learns_only_from_mornings_whose_last_day_is_over():
    day = np.repeat(np.arange(1000, 1100, 2), 3)
    T = {"day": day, "lead": np.tile(G.LEADS, 50)}
    seen = 0
    for tr, te in G.folds(T, 1050):
        assert (T["day"] + T["lead"])[tr].max() < T["day"][te].min()
        seen += len(te)
    assert seen == (day >= 1050).sum()


def test_a_perfect_forecast_gains_everything_and_the_same_one_nothing(monkeypatch):
    monkeypatch.setattr(G, "place", lambda: {i: {"lat": 40 + 3 * i, "lon": -80.0} for i in range(3)})
    n = 180
    T = {"day": np.repeat(G.TEST + np.arange(20) * 2, 9), "lead": np.tile(np.repeat(G.LEADS, 3), 20), "place": np.tile(np.arange(3), 60), "y": np.random.default_rng(1).integers(20, 50, n).astype(float)}
    lines = (26, 35)
    P = {"right": {k: (T["y"] >= k).astype(float) for k in lines}, "half": {k: np.full(n, .5) for k in lines}}
    M = G.Miss(T, P, lines)
    assert M.gain("right", "half", draws=50)["gain"] == 100 and M.gain("half", "half", draws=50)["range"] == [0, 0]
