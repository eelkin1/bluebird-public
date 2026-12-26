"""data/town/engine_wn3.py against the code it stands beside: the same numbers when no new source is added, and the new columns as the rules fix them."""
import os
import sys

import numpy as np
import pytest

pytest.importorskip("sklearn")
pytest.importorskip("scipy")
from bb import config, towntemp

if not (config.ROOT / "data/town/towns.json.gz").exists() or not hasattr(towntemp, "places"):
    pytest.skip("needs the town files", allow_module_level=True)
os.environ.setdefault("OMP_NUM_THREADS", "1")
sys.path.insert(0, str(config.ROOT / "data/town"))
import engine_score as Q
import engine_wn3 as V

N = 2400


def table(kind):
    g = np.random.default_rng(1)
    wet = kind == "rain"
    names = ("blend_new", "gefs_wet", "ec_wet", "gefs_tenth", "nws") if wet else ("gefs_10", "gefs_50", "gefs_90", "ec_50", "nws", "blend_07_10", "blend_07_90", "aifs")
    mid = g.normal(60, 10, N)
    X = {c: g.uniform(0, 1, N) if wet else mid + g.normal(0, 3, N) for c in names}
    X |= {c: g.gamma(1, .1, N) for c in ("gfs", "gefs_mean", "aifs")} if wet else {"blend_07_50": mid}
    X |= {"season_s": g.normal(size=N), "season_c": g.normal(size=N), "z": g.uniform(0, 900, N), "dz_m": g.normal(0, 50, N), "dz_b": g.normal(0, 50, N), "valley": g.uniform(0, 200, N)}
    if not wet:
        X["blend_07_10"], X["blend_07_90"] = mid - 4, mid + 4
    y = (g.uniform(0, 1, N) < X["blend_new"]) * .1 if wet else mid + g.normal(0, 3, N)
    return {"X": X, "y": y, "days": np.repeat([1, 2], N // 2), "place": np.full(N, "any"), "line": .01 if wet else None}


def test_without_a_new_source_the_methods_are_the_originals(monkeypatch):
    R, tr, te = Q.R, np.arange(0, N, 2), np.arange(1, N, 2)
    for kind in ("rain", "high"):
        T = table(kind)
        C = list(T["X"])
        monkeypatch.setattr(R, "airports", lambda t: Q.with_ground(t, None))
        old = (Q.rain_line(T, C, tr, te) + R.rain_trees(T, C, tr, te)) / 2 if kind == "rain" else np.sort((R.temp_line(T, C, tr, te) + R.temp_trees(T, C, tr, te)) / 2, 1)
        np.testing.assert_allclose(V.says(T, C, tr, te, kind == "rain"), old, rtol=1e-10)
    T = table("rain")                                                            # and at an airport, where no ground is read
    C = [c for c in T["X"] if c not in Q.GROUND]
    np.testing.assert_allclose(V.rain_line(T, C, tr, te), R.rain_line(T, C, tr, te), rtol=1e-10)


def test_a_source_that_knows_the_answer_is_used():
    tr, te = np.arange(0, N, 2), np.arange(1, N, 2)
    T = table("high")
    T["X"] |= {"wn_50": T["y"] + .1, "wn_10": T["y"] - 1, "wn_90": T["y"] + 1}
    assert np.abs(V.temp_line(T, list(T["X"]), tr, te)[:, 1] - T["y"][te]).mean() < .3
    T = table("rain")
    T["X"] |= {c: (T["y"] > .01) * .9 for c in V.WN3[True]}
    assert ((V.rain_line(T, list(T["X"]), tr, te) > .5) == (T["y"][te] > .01)).mean() > .99


def test_the_columns_are_read_as_the_rules_fix_them():
    H = config.load("wn3history")["hours"]["high"]["p50"]
    p50 = np.array([[10.], [20.], [25.], [24.], [21.]]) * 100
    assert H == [15, 18, 20, 22, 24]
    z = {"high_p50_2": p50, "high_p10_2": np.array([[22.], [22.]]) * 100, "high_p90_2": np.array([[29.], [27.]]) * 100}
    x = V.wn3_of(z, False, "high", 2)
    np.testing.assert_allclose([x["wn_10"][0], x["wn_50"][0], x["wn_90"][0]], [(25 - 2.5) * 1.8 + 32, 77., (25 + 3.5) * 1.8 + 32])


def test_alone_it_learns_one_shift_and_one_width():
    T, tr, te = table("high"), np.arange(0, N, 2), np.arange(1, N, 2)
    T["X"] |= {"wn_50": T["y"] - 5, "wn_10": T["y"] - 7, "wn_90": T["y"] - 3}
    np.testing.assert_allclose(V.light(T, "high", tr, te), T["y"][te][:, None] + np.zeros((1, 3)), atol=1e-6)


def test_the_code_reads_every_new_column():
    """study/rival.columns drops names by their first letters: `w_50` was taken for wind and never reached the highs and lows."""
    for kind, wet in (("high", False), ("low", False), ("rain", True), ("heavy", True)):
        new = [*V.WN3[wet], *V.AENS[wet]]
        assert set(new) <= set(V.columns({"X": dict.fromkeys(["gfs", *new])}, kind, True))
