"""The same-day test's own arithmetic (ops/prereg/engine-sameday.md): reading the bulletins' columns, never going below what was reached, learning only from the past, counting misses."""
import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[2] / "data" / "sameday"


def module(name):
    spec = importlib.util.spec_from_file_location(f"sameday_{name}", HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


pull, score = module("pull"), module("score")


def test_hourly_bulletin_columns():
    b = " KALB   NBM V5.0 NBH GUIDANCE    8/05/2026  1500 UTC\n UTC  16 17 18\n TMP  79 80100\n P01   1    11\n CIG -88-88250\n"
    v = pull.hourly("K" + b[2:])
    assert v["TMP"][:3].tolist() == [79, 80, 100] and np.isnan(v["TMP"][3])
    assert v["P01"][0] == 1 and np.isnan(v["P01"][1]) and v["P01"][2] == 11
    assert "CIG" not in v


def test_todays_high_is_read_only_while_the_bulletin_gives_one():
    run = datetime(2026, 5, 20, 12, tzinfo=UTC)
    b = "KBOS    NBM V5.0 NBS GUIDANCE    5/20/2026  1200 UTC\n UTC  18 21 00 03 06 09 12\n FHR  06 09 12 15 18 21 24\n TXN        89          56\n XND         4           2\n"
    assert pull.today(b, run) == [89.0, 4.0]
    assert pull.today(b.replace("        89 ", "           "), run) is None


def test_no_high_below_what_was_reached():
    X = {"sofar": np.array([70., np.nan])}
    p = score.floor(np.array([[60., 68., 75.], [60., 68., 75.]]), X)
    assert p.tolist() == [[70, 70, 75], [60, 68, 75]]


def test_the_rivals_see_no_airport_reports():
    names = ["n", "sofar", "b_left", "b_off", "h_left", "h_off", "h_off_near", "o_t", "r_here", "m_high_blend_07_50", "m_high_now_t", "m_high_ec_50", "y_high"]
    X = {k: np.zeros(2) for k in names}
    assert score.columns(X, "high", "blend") == ["b_left", "m_high_blend_07_50", "n", "sofar"]
    assert score.columns(X, "high", "hrrr") == ["h_left", "n", "sofar"]
    assert "y_high" not in score.columns(X, "high", "code")


def test_it_learns_from_the_past_only(monkeypatch):
    day = np.repeat(np.arange(100, 160.), 2)
    X = {"day": day, "n": np.zeros(120), "y_rest": np.tile([0., 1.], 60), "b_rest_max": np.full(120, .5), "b_rest_any": np.full(120, .5), "h_rest_in": np.zeros(120)}
    seen = {}
    monkeypatch.setattr(score, "load", lambda: X)
    monkeypatch.setattr(score, "line_rain", lambda X, F, y, tr, te: seen.update(tr=tr, te=te) or np.zeros(len(te)))
    monkeypatch.setattr(score, "trees", lambda q, F, y, tr, te: np.zeros(len(te)))
    score.job(("rest", "code", 140, 159, ()))
    assert day[seen["tr"]].max() == 134 and sorted(set(day[seen["te"]])) == list(range(140, 147))


def test_miss_and_gain():
    assert np.allclose(score.miss(np.array([[8., 10., 12.]]), np.array([10.])), 2 * (.2 + 0 + .2) / 3)
    a, b = np.full(100, 2.), np.full(100, 1.)
    assert score.better(np.arange(100.), a, b) == [50, 50, 50]
