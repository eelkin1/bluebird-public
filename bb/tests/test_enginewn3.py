"""The silent second version (bb.enginewn3): the engine's own numbers when WeatherNext 3 adds nothing, and how it is lined up, handed back and scored."""
import io
import json
import os
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

pytest.importorskip("sklearn")
from bb import config, towntemp

if not (config.ROOT / "data/town/towns.json.gz").exists() or not hasattr(towntemp, "places"):
    pytest.skip("needs the town files", allow_module_level=True)
os.environ.setdefault("OMP_NUM_THREADS", "1")
from bb import enginerun as E
from bb import enginewn3 as W

Q, V = W.recipe()
FIRST, DAYS, TEACH, SCORE = date(2026, 12, 25).toordinal(), 60, [0, 4, 8, 12, 16, 20, 24, 28], [1, 2, 3, 5, 6]
LAT = np.array([p["lat"] for p in towntemp.places()])
DAY = FIRST + 10                                                     # the lessons are 50 past mornings and 10 live ones


def lessons(kind, seed=0):
    g, wet = np.random.default_rng(seed), kind not in E.TEMPS
    n = DAYS * len(TEACH) * 2
    day = np.repeat(np.arange(DAY - DAYS, DAY), len(TEACH) * 2)
    at = np.tile(np.repeat(np.arange(len(TEACH)), 2), DAYS)
    return {"X": inputs(g, n, wet) | {"lat": LAT[np.array(TEACH)[at]]}, "y": g.gamma(.3, .1, n) if wet else g.normal(60, 9, n), "cap": np.full(n, np.inf), "days": np.tile([1, 2], n // 2), "day": day,
            "place": np.where(day < FIRST, np.array(TEACH)[at], at)}


def inputs(g, n, wet):
    mid = g.normal(60, 9, n)
    X = {c: g.uniform(0, 1, n) for c in ("blend_new", "gefs_wet", "ec_wet", "nws")} | {c: g.gamma(1, .1, n) for c in ("gfs", "blend_water")} if wet else \
        {"blend_07_50": mid, "blend_07_10": mid - 4, "blend_07_90": mid + 4} | {c: mid + g.normal(0, 2, n) for c in ("gefs_50", "ec_50", "nws", "blend_mid_new")}
    return X | {"season_s": g.normal(size=n), "season_c": g.normal(size=n)} | {c: g.uniform(0, 90, n) for c in E.GROUND}


def saved(day, warm=0.):
    """A morning's file: 16 °C (60.8 °F) and a tenth of a degree more a town; a little rain."""
    c, n, out = config.load("wn3history"), 2726, {}
    for d in (1, 2):
        for kind, S in c["hours"].items():
            for s, H in S.items():
                out[f"{kind}_{s}_{d}"] = (np.zeros((len(H), 1)) + 1600 + warm * 100 + {"p10": -200, "p50": 0, "p90": 200}[s] + .1 * np.arange(n)).astype("i2")
        for v in c["rain"]["maps"]:
            out |= {f"{v}_{k}_{d}": np.full(n, .3 if k in ("top", "any") else 2.54, "f4") for k in ("top", "any", "sum_mean", "sum_p90")}
    b = io.BytesIO()
    np.savez(b, **out)
    return {f"{'new/' if day >= FIRST else ''}{date.fromordinal(day):%Y%m%d}{'' if day >= FIRST else 'T1115'}.npz": b.getvalue()}


def scored(kinds=E.KINDS):
    g, n = np.random.default_rng(5), len(SCORE) * 2
    z = {"day": np.array([DAY])}
    for k in kinds:
        X = inputs(g, n, k not in E.TEMPS) | {"lat": LAT[np.repeat(SCORE, 2)]}
        code = np.full(n, .5) if k not in E.TEMPS else np.tile([50., 60, 70], (n, 1))
        code[0] = np.nan                                              # the engine handed this one over
        z |= {f"{k}_X": np.array([X[c] for c in sorted(X)], "f4"), f"{k}_cols": np.array(sorted(X)), f"{k}_ahead": np.tile([1, 2], n // 2), f"{k}_at": np.repeat(np.arange(len(SCORE)), 2), f"{k}_code": code}
    return z


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(W, "KINDS", ("high",))
    seen = []

    def says(Q, V, kind, T, new, day):
        seen.append((T, new))
        return np.tile([51., 61, 71], (len(new["days"]), 1)) if kind in E.TEMPS else np.full(len(new["days"]), .4)
    monkeypatch.setattr(W, "says", says)
    return seen


@pytest.mark.parametrize("kind", ["rain", "high", "low"])
def test_without_weathernext_it_says_exactly_what_the_engine_says(kind):
    T = lessons(kind)
    T["cap"][:] = 999
    new = {"X": {c: v[:30].copy() for c, v in T["X"].items()}, "days": T["days"][:30]}
    v = W.says(Q, V, kind, T, new, DAY)
    assert np.isfinite(v).all()
    np.testing.assert_allclose(v, E.says(Q, kind, T, new, DAY), rtol=1e-9)


def test_weathernext_changes_the_number_and_a_town_gets_its_own_reading(small):
    files = {}
    for d in range(DAY - DAYS, DAY + 1):
        files |= saved(d)
    out, why = W.speak(Q, V, {"high": lessons("high")}, scored(), W.Saved(files), TEACH, SCORE, FIRST)
    T, new = small[0]
    f = lambda town: (np.floor((1600 + .1 * town)) / 100) * 1.8 + 32                       # noqa: E731
    town = np.where(T["day"] < FIRST, T["place"], np.array(TEACH)[np.minimum(T["place"], len(TEACH) - 1)])
    np.testing.assert_allclose(T["X"]["wn_50"], f(town), atol=.02)
    np.testing.assert_allclose(new["X"]["wn_50"], f(np.repeat(SCORE, 2)[1:]), atol=.02)      # the handed row is never asked about
    assert why == {} and np.isnan(out["high"][0]).all() and (out["high"][1:, 1] == 61).all()


def test_a_late_or_odd_weathernext_repeats_the_engine(small):
    files = {}
    for d in range(DAY - DAYS, DAY):
        files |= saved(d)
    out, why = W.speak(Q, V, {"high": lessons("high")}, scored(), W.Saved(files), TEACH, SCORE, FIRST)
    assert "in time" in why["high"] and (out["high"][1:, 1] == 60).all()
    out, why = W.speak(Q, V, {"high": lessons("high")}, scored(), W.Saved(files | saved(DAY, warm=40)), TEACH, SCORE, FIRST)
    assert "look wrong" in why["high"] and (out["high"][1:, 1] == 60).all() and not small


def test_lessons_for_other_towns_are_refused():
    T = lessons("high")
    with pytest.raises(ValueError):
        W.towns_of(T, FIRST, TEACH[::-1], LAT)


def test_the_engines_saved_rows_line_up_and_are_settled_together():
    new = {k: {"X": {"blend_07_50": np.arange(6.), "lat": np.arange(6.)}, "days": np.array([1, 1, 1, 2, 2, 2]), "now": np.zeros(6), "place": np.tile([0, 1, 2], 2)} for k in E.KINDS}
    Z = {k: np.arange(6.) if k not in E.TEMPS else np.arange(18.).reshape(6, 3) for k in E.KINDS}
    s = E.scored(new, Z, 1, 1, date(2026, 12, 26))
    assert s["rain_code"].tolist() == [1, 4] and s["rain_at"].tolist() == [0, 0] and s["rain_ahead"].tolist() == [1, 2] and s["high_X"][0].tolist() == [1, 4]
    r = {f"{k}_ahead": s[f"{k}_ahead"] for k in E.KINDS} | {"rain_said_code": s["rain_code"]}
    assert E.second(r, None) == r
    got = E.second(r, E.pack({"rain_said_wn3": np.array([.2, .3]), "high_said_wn3": np.zeros((1, 3))}))
    assert got["rain_said_wn3"].tolist() == [.2, .3] and "high_said_wn3" not in got          # a file of another length is never guessed at


def test_the_mark():
    def files(n, wn3, skip=()):
        out = {}
        for i in range(n):
            m = {"n": 10, "wn3": wn3, "code": 1., "blend": 1.2, "now": 1.3, "wn3_off": 20, "code_off": 22, "blend_mid_off": 25}
            out[f"taught/{date(2026, 12, 27) + timedelta(days=i):%Y%m%d}.npz.xz"] = E.pack({f"{k}_marks_{d}": np.array(json.dumps(m)) for k in ("rain", "high", "low") for d in (1, 2)})
        return out

    def about(n, late=(), missed=()):
        days = [date(2026, 12, 27) + timedelta(days=i) for i in range(n)]
        return {d: {"made": f"{d}T{'13' if i in late else '11'}:10:00Z", "why": {"high": "WeatherNext 3 wasn't saved in time"} if i in missed else {}} for i, d in enumerate(days)}
    end = date(2027, 1, 12)
    r = W.passmark(files(14, .96), about(14), end)
    assert r["temps"]["passes"] is True and r["rain"]["passes"] is None and r["temps"]["than_code"] == 4.0 and r["temps"]["wn3_f"] == 2.0
    r = W.passmark(files(40, .975), about(40), date(2027, 2, 12))
    assert r["rain"]["passes"] and r["temps"]["passes"] is False and W.passmark(files(39, .975), about(39), date(2027, 2, 11))["rain"]["passes"] is None
    r = W.passmark(files(16, .96), about(16, late=(5,), missed=(0, 7)), date(2027, 1, 14))
    assert r["temps"]["mornings"] == 14 and list(r["left_out"]) == ["2027-01-01"]              # it starts on the first morning that worked; a later miss counts
    assert W.passmark(files(3, .9), {}, end)["temps"] == {"mornings": 0, "passes": None, "due": 0, "silent": []}
    f, a = files(14, .96), about(14)
    del f["taught/20261230.npz.xz"], a[date(2026, 12, 30)]                                       # never made: nothing on either side, and still listed
    f["taught/20270102.npz.xz"] = E.pack({f"{k}_marks_1": np.array(json.dumps({"n": 0, "asked": 9})) for k in ("rain", "high", "low")})
    r = W.passmark(f, a, date(2027, 1, 12))
    assert r["left_out"] == {"2026-12-30": "no second version that morning"} and r["rain"]["silent"] == ["2027-01-02"] and (r["rain"]["mornings"], r["rain"]["due"]) == (12, 14)


def test_the_morning_is_saved_with_a_small_mark_for_the_watcher(monkeypatch):
    B = {}

    class Store:
        def __init__(self, branch="claude/engine"):
            self.f = B.setdefault(branch, {})

        def tip(self, whole=False):
            return "t"

        def names(self, under="", tip=None):
            return [n for n in self.f if n.startswith(under)]

        def read(self, files, tip=None):
            return {n: self.f[n] for n in files}

        def add(self, files, message):
            self.f |= files
    now = datetime(2026, 12, 26, 11, 5, tzinfo=UTC)
    monkeypatch.setattr(W.enginestore, "Store", Store)
    monkeypatch.setattr(W.E, "lessons", lambda: Store("claude/engine-lessons"))
    monkeypatch.setattr(W.E, "learn", lambda files: {})
    monkeypatch.setattr(W, "speak", lambda *a: ({"rain": np.array([.2])}, {}))
    assert W.morning(now).startswith("nothing to do")
    B["claude/engine-lessons"]["scored/20261226.npz.xz"] = E.pack({"day": np.array([1])})
    assert W.morning(now).startswith("saved") and list(B["claude/engine"]) == ["second/20261226-with.json"]
    z = E.unpack(B["claude/engine-lessons"]["second/20261226.npz.xz"])
    assert json.loads(str(z["about"]))["why"] == {} and z["rain_said_wn3"].tolist() == [np.float32(.2)]
    assert W.morning(now).startswith("already saved")
    B["claude/engine"].clear()                                       # its mark didn't go out: a rerun sends it
    assert W.morning(now).startswith("already saved") and list(B["claude/engine"]) == ["second/20261226-with.json"]
