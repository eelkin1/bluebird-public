"""The town test's own rules: who stands in, who teaches, and what each rival may read (ops/prereg/engine-gust-towns.md)."""
import math
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("sklearn")
pytest.importorskip("scipy")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "data/gust"))
import town_score as W


def km(a, b):
    return 111.2 * math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0])))


def test_no_town_is_read_from_its_own_airport():
    for k, near in zip(W.IDS, W.around(), strict=True):
        assert W.AIDS.index(k) not in near
        d = [km(W.TOWNS[k]["town"], W.AIR[W.AIDS[i]]) for i in near]
        assert all(9.9 <= x <= 151 for x in d)


def test_a_square_is_never_taught_by_its_own_colour():
    T = {"place": np.arange(len(W.IDS))}
    s = W.side(T)
    q = W.S.squares(T)
    assert set(np.unique(s)) == {0, 1}
    for sq in np.unique(q, axis=0):
        assert len(np.unique(s[(q == sq).all(1)])) == 1
    for c in (0, 1):
        assert W.TEACHER[s == c].sum() > 100 and (~W.TEACHER)[s == c].sum() > 200


def test_the_weather_services_words_become_a_chance_from_the_past_only():
    rng = np.random.default_rng(1)
    n = 4000
    ws = rng.uniform(5, 25, n)
    T = {"lead": np.where(np.arange(n) % 3 == 0, 4, 1 + np.arange(n) % 2), "ws": ws, "y": ws * 1.94 + rng.normal(0, 5, n)}
    tr, te = np.arange(3000), np.arange(3000, n)
    a = W.words(T, tr, te)[39]
    T["y"][te] = 0                                       # what happened later must not matter
    b = W.words(T, tr, te)[39]
    np.testing.assert_array_equal(a, b)
    assert np.isnan(a[T["lead"][te] == 4]).all()
    ok = np.isfinite(a)
    assert np.corrcoef(a[ok], ws[te][ok])[0, 1] > .8
