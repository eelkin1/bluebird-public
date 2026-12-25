"""bb.towntemp: the town temperature test (level D2). Offline; made-up fields."""
import numpy as np
import pytest

from bb import baseline
from bb import towntemp as tt


def test_only_morning_readings_count():
    assert tt.reading(["23", 7]) == 23.0
    assert tt.reading(["-4", 9]) == -4.0
    for v in (["23", 17], ["M", 7], ["23A", 7], ["23", 24]):
        assert tt.reading(v) is None


def test_the_chance_from_percentiles_is_the_live_one():
    rng = np.random.default_rng(1)
    q = np.sort(rng.normal(280, 4, (40, 7)), axis=1).round(2)
    q[3, 2] = q[3, 1]                    # tied percentiles
    q[4] = q[4, 0]                       # all the same
    x = np.linspace(268, 292, 25)[None].repeat(40, 0)
    got = tt.blend_cdf(q, x)
    for r in range(40):
        d = {str(p): float(v) for p, v in zip(tt.PCTS, q[r])}
        for c in range(25):
            want = baseline.cdf_from_percentiles(d, float(x[r, c]))
            assert got[r, c] == pytest.approx(float(x[r, c] >= q[r, 0]) if want is None else want, abs=2e-4)


def test_a_day_is_built_from_whole_windows_only():
    keys, vals = [], []
    ends = sorted({f for k in tt.LEADS for f in range(24 * (k - 1) + 18, 24 * k + 19, 6)})
    for m in range(2):
        for f in ends:
            for kind in tt.KINDS:
                keys.append((m, kind, f - 6, f))
                vals.append(np.array([f, f], "f4") + m)
    west = np.array([False, True])
    out = tt.members(vals, keys, 2, west)
    assert out[0, 0, 0].tolist() == [36, 36]            # the high: 12Z to 12Z for both
    assert out[0, 1, 0].tolist() == [18, 18]            # the low: its first window ends at 18 h
    assert out[1, 0, 1].tolist() == [61, 61]
    i = keys.index((0, "max", 30, 36))
    out = tt.members(vals[:i] + vals[i + 1:], keys[:i] + keys[i + 1:], 2, west)
    assert np.isnan(out[0, 0, 0]).all() and not np.isnan(out[0, 0, 1]).any()    # a hole drops that member, not the day


def test_score_matches_the_closed_form_and_the_fit_finds_the_truth():
    rng = np.random.default_rng(2)
    n = 20000
    t = {"mbar": rng.normal(280, 8, n), "msd": np.full(n, 2.0), "nsd": np.full(n, 1.5), "rng": rng.normal(10, 4, n), "lead": rng.choice(tt.LEADS, n),
         "doy": rng.integers(1, 366, n), "dz_m": rng.normal(0, 200, n), "dz_b": rng.normal(0, 40, n), "valley": np.maximum(rng.normal(20, 60, n), 0)}
    t["n50"] = t["mbar"] + rng.normal(0, 1, n)
    truth = 0.4 * (t["mbar"] - tt.MID) + 0.6 * (t["n50"] - tt.MID) + tt.MID + 4 * t["dz_m"] / 1000 - 1.5 * t["valley"] / 100
    y = truth + rng.normal(0, 2, n)
    X, S, names = tt.design(t, "min")
    par = tt.fit(X, S, y - tt.MID)
    got = dict(zip(names, par))
    assert got["members"] == pytest.approx(0.4, abs=0.05) and got["blend"] == pytest.approx(0.6, abs=0.05)
    assert got["above_members"] == pytest.approx(4, abs=0.3) and got["valley"] == pytest.approx(-1.5, abs=0.1)
    mu, sig = tt.curve(par, X, S)
    assert np.median(sig) == pytest.approx(2, abs=0.1)
    F = tt.phi((y[:, None] + tt.GRID - mu[:, None]) / sig[:, None])
    assert tt.crps(F).mean() == pytest.approx(tt.crps_normal(par, X, S, y - tt.MID)[0], abs=0.01)
    f, g = tt.crps_normal(par * 0.9, X, S, y - tt.MID)
    for i in range(len(par)):
        d = np.zeros(len(par))
        d[i] = 1e-5
        assert (tt.crps_normal(par * 0.9 + d, X, S, y - tt.MID)[0] - f) / 1e-5 == pytest.approx(g[i], abs=1e-3)


def test_the_interval_redraws_whole_runs():
    run = np.repeat(np.arange(10), 100)
    a, b = np.zeros(1000), np.repeat(np.arange(10) % 2, 100).astype(float)
    mean, lo, hi = tt.gap(a, b, run)
    assert mean == 0.5 and lo < 0.35 and hi > 0.65      # ten runs, not a thousand rows


def test_the_reset_slope_and_a_fit_through_a_capped_thermometer():
    """Lows read as the lower of the night and the 7 am reset: the fit finds the night's own curve, and a plain fit is fooled cold."""
    rng = np.random.default_rng(5)
    n = 40000
    t = {"mbar": 275 + 8 * rng.normal(size=n), "msd": rng.uniform(1, 3, n), "nsd": rng.uniform(1, 3, n), "rng": rng.uniform(4, 20, n), "lead": np.full(n, 1.0),
         "doy": rng.integers(1, 365, n).astype(float), "dz_m": np.zeros(n), "dz_b": np.zeros(n), "valley": np.zeros(n)}
    t["n50"] = t["mbar"]
    night = t["mbar"] + 1.0 + 1.5 * rng.normal(size=n)
    reset = t["mbar"] + 3 + 5 * rng.normal(size=n)
    read = np.minimum(night, reset)
    X, S, _ = tt.design(t, "min")
    p = np.zeros(X.shape[1] + S.shape[1])
    p[4] = p[5] = 0.5
    f, g = tt.crps_reset(p, X, S, read - tt.MID, reset - tt.MID)
    e = np.zeros(len(p))
    for i in (0, 4, X.shape[1], X.shape[1] + 1):
        e[:] = 0
        e[i] = 1e-5
        d = (tt.crps_reset(p + e, X, S, read - tt.MID, reset - tt.MID)[0] - tt.crps_reset(p - e, X, S, read - tt.MID, reset - tt.MID)[0]) / 2e-5
        assert d == pytest.approx(g[i], abs=1e-4)
    good = tt.curve(tt.fit(X, S, read - tt.MID, reset=reset - tt.MID), X, S)
    plain = tt.curve(tt.fit(X, S, read - tt.MID), X, S)
    assert np.mean(good[0] - t["mbar"]) == pytest.approx(1.0, abs=0.1) and good[1].mean() == pytest.approx(1.5, abs=0.1)
    assert np.mean(plain[0] - t["mbar"]) < 0.3


def test_the_night_leaves_the_last_morning_out():
    keys = [(0, "min", a, a + 6) for a in range(12, 43, 6)]
    keys = [k for k in keys]
    vals = [np.array([v, v], "f4") for v in (250, 280, 275, 270, 260, 290)]
    old, tt_leads = tt.LEADS, (1,)
    try:
        tt.LEADS = tt_leads
        out = tt.night_members(vals, keys, 1, np.array([False, True]))
    finally:
        tt.LEADS = old
    assert out[0, 0].tolist() == [270, 260]            # 12-18Z (250) is the last morning; the West runs to 18Z
