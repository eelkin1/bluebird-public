"""bb.beside: the upgraded code beside Bluebird's own numbers. Offline, on made-up numbers."""
import sys
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from bb import beside, besidescore


@pytest.fixture()
def S():
    before, path = set(sys.modules), list(sys.path)
    try:
        yield beside.study()
    finally:
        sys.path[:] = path
        for n in ("figures", "grade", "lib", "outcomes", "places", "pull", "rival"):
            if n not in before:
                sys.modules.pop(n, None)


def test_the_cut_off_is_a_quarter_past_six_in_new_york_in_winter_and_summer():
    assert beside.stamp(date(2026, 12, 25)) == "20261225T1115"
    assert beside.stamp(date(2027, 3, 14)) == "20270314T1015"


def base(kind="rain"):
    """Two past mornings at two airports."""
    n = 4
    return {f"{kind}_X": np.array([[.1, .2, .3, .4], [1, 1, 1, 1]], np.float32), f"{kind}_cols": np.array(["blend_new", "days"]), f"{kind}_y": np.array([0, .01, .3, np.nan]),
            f"{kind}_stamp": np.array(["20261201T1115"] * 2 + ["20261202T1115"] * 2), f"{kind}_place": np.array(["BOS", "RDU"] * 2), f"{kind}_days": np.ones(n, int)}


def test_new_mornings_join_the_old_ones_and_a_hundredth_counts_as_rain():
    D = [{"stamp": "20261225T1115", "rows": [{"place": "BOS", "kind": "rain", "days": 1, "x": {"blend_new": .5}}, {"place": "BOS", "kind": "high", "days": 1, "x": {}}]}]
    T = beside.table(base(), D, {"20261225T1115": {"BOS rain 1": .01}}, "rain")
    assert T["X"]["blend_new"].tolist()[-1] == .5 and len(T["y"]) == 5
    assert np.isnan(T["X"]["days"][-1])                    # a number a morning lacks stays unknown
    assert (T["y"][[1, 4]] >= T["line"]).all()              # kept at full precision: as a short number 0.01 falls below the line
    assert beside.table(base(), D, {}, "rain")["y"][-1] != 0  # not settled yet is not "dry"


def test_the_later_blend_and_the_dropped_groups_never_reach_the_code():
    assert not any(beside.used(c) for c in ("blend_13", "blend_19_50", "d_range", "tr_hrrr1"))
    assert all(beside.used(c) for c in ("blend_07_50", "aifs", "w_now_east", "days"))


def test_bluebirds_rain_rule_is_half_the_blend_and_half_the_ensembles(S):
    x = {"kind": "rain", "days": 1, "gefs_wet": .2, "ec_wet": .4, "blend_new": .5}
    assert beside.today({}, S, "BOS", x, {}, {}, None) == pytest.approx(.4)
    assert beside.today({}, S, "BOS", x | {"ec_wet": None}, {}, {}, None) is None


def test_bluebirds_high_comes_from_the_town_curve(S):
    now, n = datetime(2026, 12, 25, 11, 15, tzinfo=UTC), len(S.places.PLACES)
    k = lambda f: (f - 32) / 1.8 + 273.15
    raw = {s: {("high", m, h): np.full(n, k(40 + m % 5)) for m in range(25) for h in range(39, 58, 3)} for s in ("gefs", "ec", "gefs_prev")}
    x = {"kind": "high", "days": 1, "blend_07_10": 38, "blend_07_50": 42, "blend_07_90": 46}
    g = {"z": 6.0, "around": 6.0, "ecmwf": 6, "gefs": 6, "blend": 6.0}
    lo, mid, hi = beside.today(raw, S, "BOS", x, {}, g, now)
    assert lo < mid < hi and 39 < mid < 45
    assert beside.today({s: {} for s in raw if s != "_t"}, S, "BOS", x, {}, g, now) is None


def test_the_recent_miss_reads_only_windows_that_had_closed():
    B = {f"high_{k}": v for k, v in {"X": np.full((1, 7), 40.0), "cols": np.array(["blend_07_50"]), "y": np.full(7, 42.0), "stamp": np.array([f"202612{d}T1115" for d in range(18, 25)]), "place": np.array(["BOS"] * 7), "days": np.ones(7, int)}.items()}
    B |= {k.replace("high", "low"): v for k, v in B.items()}
    def window(kind, d0, d):
        e = d0.replace(hour=0)
        from datetime import timedelta
        return e, e + timedelta(hours=24 * d + 30), None
    E = beside.misses(B, [], {}, datetime(2026, 12, 25, 11, 15, tzinfo=UTC), window)
    assert E == {("BOS", "high"): 2.0, ("BOS", "low"): 2.0}            # six closed; the 24th's high isn't in yet
    assert beside.misses(B, [], {}, datetime(2026, 12, 21, 11, 15, tzinfo=UTC), window) == {}


def row(stamp, kind, days, y, code, today):
    return {"stamp": stamp, "place": "BOS", "kind": kind, "days": days, "y": y, "P": {"code": code, "today": today, "blend": today, "later": None}, "nws": None}


def test_the_bar_needs_five_percent_overall_and_a_lead_at_every_distance():
    good = [row(f"202612{s}T1115", "rain", d, 1.0, .8, .7) for s in range(25, 31) for d in (1, 2, 4)]
    assert besidescore.passes(good)
    assert not besidescore.passes([r | {"P": r["P"] | {"code": .6}} if r["days"] == 4 else r for r in good])
    assert not besidescore.passes([r | {"P": r["P"] | {"code": .702}} for r in good])
    t = besidescore.text(good)
    assert "| yes |" in t and "6 mornings so far" in t
    assert "Nothing has settled yet" in besidescore.text([])


def saved(d, hour=6, counts=True, waiting=0):
    at = datetime(2026, 12, 25, hour, 23, tzinfo=besidescore.NY) + timedelta(days=d)
    return {"stamp": f"{at:%Y%m%d}T1115", "counts": counts, "saved": at, "waiting": waiting}


def test_the_verdict_checks_every_condition_in_the_rules():
    end, good = datetime(2027, 1, 12, 9, tzinfo=besidescore.NY), [row(f"202612{s}T1115", "rain", d, 1.0, .8, .7) for s in range(25, 31) for d in (1, 2, 4)]
    said = lambda rows, M, now=end: next(x for x in reversed(besidescore.text(rows, M, now).splitlines()) if x.startswith("| Rain, 0.01")).split("|")[4].strip()
    M = [saved(d) for d in range(14)]
    assert said(good, M) == "yes"
    assert said(good, M[:13] + [saved(13, 7)]) == "yes"                                   # one late morning is allowed
    assert said(good, M[:12] + [saved(12, 7), saved(13, 7)]) == "no"
    assert said(good, M[:12]) == "no"                                                    # two lost mornings weren't on time either
    assert said(good, M[:11]) == said(good, [saved(0, waiting=1), *M[1:]]) == "too early"   # too few, or not all settled
    assert said(good, M[:6], datetime(2026, 12, 30, 9, tzinfo=besidescore.NY)) == "too early"
    assert said([r | {"P": r["P"] | {"blend": .9}} for r in good], M) == "no"            # better than the rules, behind the plain Blend
    c = besidescore.checks([saved(-1, counts=False), *M[:3]], datetime(2026, 12, 27, 9, tzinfo=besidescore.NY))
    assert (c["counted"], c["due"], c["late"]) == (3, 3, [])                              # mornings filled in before the start are no part of it


def test_the_miss_is_the_studys(S):
    assert besidescore.miss("rain", .3, .01) == pytest.approx(.49) and besidescore.miss("heavy", .3, .2) == pytest.approx(.09)
    assert besidescore.miss("high", [38, 42, 46], 44) == pytest.approx(S.grade.miss("points", [38, 42, 46], 44))


def test_a_saved_morning_is_never_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(beside, "HOME", tmp_path)
    monkeypatch.setattr(beside, "WORK", tmp_path / "out")
    beside.pack(tmp_path / "days" / "20261224T1115.json.xz", {"stamp": "20261224T1115", "rows": [], "scored": True})
    assert "already saved" in beside.run(date(2026, 12, 24)) and "hasn't come" in beside.run(date(2099, 1, 1))


def test_the_town_version_never_learns_from_the_place_or_its_thermometer(S, monkeypatch):
    groups = beside.hidden(S)
    assert sorted(len(g) for g in groups) == [12] * 5 and len(set().union(*groups)) == 60
    P, days = [p[0] for p in S.places.PLACES], [f"202611{d:02d}T1115" for d in range(1, 29)] + ["20261225T1115"]
    n = len(P) * len(days)
    B = {}
    for kind in beside.KINDS:
        cols = ["blend_new", "blend_07_10", "blend_07_50", "blend_07_90", "now_t", "recent_miss"]
        B |= {f"{kind}_X": np.array([[.4] * n, [30] * n, [40] * n, [50] * n, [1] * n, [1] * n], float), f"{kind}_cols": np.array(cols), f"{kind}_y": np.full(n, 1.0),
              f"{kind}_stamp": np.repeat(days, len(P)), f"{kind}_place": np.array(P * len(days)), f"{kind}_days": np.ones(n, int)}
    seen = []

    def fake(T, C, tr, te):
        seen.append((set(C), {B["rain_place"][i] for i in tr}, {B["rain_place"][i] for i in te}, set(T["place"])))
        return np.full(len(te), .8)
    monkeypatch.setattr(beside, "KINDS", ("rain",))
    monkeypatch.setattr(S.rival, "rain_line", fake)
    monkeypatch.setattr(S.rival, "rain_trees", fake)
    out = beside.town(S, B, [], {}, "20261225T1115")
    assert len(out) == 60 and set(out.values()) == {.7}            # three parts of .8 to one of .4
    assert seen and all(not a & b and len(a) == 48 and not c & {"now_t", "recent_miss"} and place == {"any"} for c, a, b, place in seen)
