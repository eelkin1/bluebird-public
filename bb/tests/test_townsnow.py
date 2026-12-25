"""bb.townsnow: the town snow test (level D2). Offline; made-up fields."""
import numpy as np
import pytest

from bb import townsnow as ts


def test_readings():
    assert ts.amount(["T", 7]) == 0.0 and ts.amount(["3.5", 7]) == 3.5
    for v in (["3.5A", 7], ["M", 7], ["S", 7], ["1.0", 17]):
        assert ts.amount(v) is None


def test_two_towns_a_square_lowest_and_highest():
    rows = {k: {"lat": 40.1 + i / 100, "lon": -83.1, "el": e} for i, (k, e) in enumerate({"a": 100, "b": 300, "c": 200}.items())}
    assert sorted(ts.pick(rows)) == ["a", "b"]


def test_colder_air_and_higher_towns_get_more_snow_from_the_same_water():
    par = [1.0, 0.5, 2.3, -0.06, 0.0, 0.3, 0.4, 0.0, 0.0, 1.0]
    one = lambda wet, gap: float(ts.step_snow(par, np.array([10.0]), np.array([wet]), np.array([gap]))[0])
    assert one(-8, 0) > one(-1, 0) > one(1, 0) > one(4, 0)
    assert one(-1, 0.3) > one(-1, 0)
    assert one(4, 0) < 1
    assert ts.step_snow([1, 0.5, 9, 0, 0, 0, 0.4], np.array([1.0]), np.array([-5.0]), np.array([0.0]))[0] == pytest.approx(40, rel=0.01)    # held


def _fake(n=3000, m=10, seed=4):
    rng = np.random.default_rng(seed)
    par = [0.8, 0.6, 2.35, -0.07, 0.0, 0.4, 0.4, 0.0, 0.0, 1.0]
    storm, tw, gap = rng.gamma(1.2, 6, n), rng.normal(-1, 4, n), rng.normal(0, 0.2, n)
    slot = np.arange(n * m)
    w = np.repeat(storm, m) * np.exp(rng.normal(0, 0.3, n * m))
    act = np.stack([w, np.repeat(tw, m) + rng.normal(0, 0.7, n * m), np.repeat(gap, m)])
    true = ts.step_snow(par, storm * np.exp(rng.normal(0, 0.3, n)), tw + rng.normal(0, 0.7, n), gap) / 25.4 * np.exp(rng.normal(0, 0.4, n))
    return par, {"act": act, "slot": slot, "obs": true, "members": m, "lat": rng.uniform(35, 47, n), "run": rng.integers(0, 40, n), "lead": np.ones(n, int)}


def test_the_fit_finds_the_formula_behind_made_up_storms():
    par, r = _fake()
    got = ts.fit(r)
    assert ts.miss(got, r) <= ts.miss(par, r) + 1e-5
    for wet in (-8.0, -3.0, 0.0):
        a, b = (ts.step_snow(p, np.array([10.0]), np.array([wet]), np.array([0.0]))[0] for p in (got, par))
        assert a * np.exp(got[8]) == pytest.approx(b, rel=0.4)            # the level trades a little with the ratio
    assert got[5] == pytest.approx(0.4, abs=0.2)


def test_the_curve_and_the_amount_go_together():
    tot = np.array([[0.0] * 10, [2.0] * 10, [6.0] * 10])
    p = ts.chances(tot, [0, 1, 2, 0, 0, 0, 0.3, 0.0, 0.0, 1.0])
    assert p[0].max() < 1e-6 and p[1, 3] == pytest.approx(0.5, abs=0.01) and (np.diff(p, axis=1) <= 0).all()
    assert ts.expected(p)[1:] == pytest.approx([2.1, 6.2], rel=0.08)
    low = ts.chances(tot, [0, 1, 2, 0, 0, 0, 0.3, 0.0, -1.0, 1.0])
    assert low[1, 3] == pytest.approx(0.27, abs=0.01) and ts.expected(low)[1] < ts.expected(p)[1]


def test_a_subset_keeps_each_rows_members():
    _, r = _fake(50, 4)
    keep = np.arange(50) % 3 == 0
    par = ts.START
    np.testing.assert_allclose(ts.totals(par, ts.subset(r, keep)), ts.totals(par, r)[keep])


def test_packing_takes_ecmwf_water_from_the_days_first_hour():
    a = np.array([[[0.010]], [[0.012]], [[np.nan]]], "f4")          # metres since the run began
    assert ts.pack(a, "tp", "ec").ravel().tolist() == [0, 200, 65535]
    assert ts.pack(np.array([[[1.5]]], "f4"), "tp", "us").ravel().tolist() == [150]
