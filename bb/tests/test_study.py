"""study/: the scores, the ranges, the rival's fair play and the reading of answers. Offline, on made-up numbers."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

STUDY = Path(__file__).resolve().parents[2] / "study"
NAMES = ("lib", "places", "figures", "outcomes", "answers", "rival", "grade", "page", "seats", "ask", "memorycheck")


@pytest.fixture(scope="module")
def S():
    """The study's modules, by name, and gone again afterwards: they are a program of their own, not part of bb."""
    before, path = set(sys.modules), list(sys.path)
    sys.path.insert(0, str(STUDY))
    import importlib
    try:
        yield type("Study", (), {n: importlib.import_module(n) for n in NAMES})
    finally:
        sys.path[:] = path
        for n in set(sys.modules) - before:
            if n in NAMES:
                del sys.modules[n]


def test_the_quantile_score_rewards_the_true_points_and_nothing_is_converted(S):
    y = np.random.default_rng(1).normal(60, 5, 4000)
    at = lambda p: np.mean([S.grade.miss("points", p, v) for v in y])  # noqa: E731
    true = [60 - 6.41, 60, 60 + 6.41]
    assert at(true) < min(at([58, 60, 62]), at([45, 60, 75]), at([x + 2 for x in true]))
    assert S.grade.miss("chance", .3, .02, .01) == pytest.approx(.49) and S.grade.miss("chance", .3, .2, .25) == pytest.approx(.09)
    q = {"form": "points", "kind": "high"}
    x = {f"blend_07_{m}": v for m, v in zip((10, 25, 50, 75, 90), (50, 52, 55, 57, 60))}
    assert S.grade.published(x, q)["blend"] == [50, 55, 60]


def test_a_range_widens_when_days_run_together(S):
    rng = np.random.default_rng(2)
    days = np.repeat(np.arange(200), 5)
    alone, spells = rng.normal(0, 1, 200), np.repeat(rng.normal(0, 1, 10), 20)
    width = lambda v: np.subtract(*S.grade.blocks(list(days), np.repeat(v, 5), [1] * 1000)[::-1])  # noqa: E731
    assert width(spells) > 2 * width(alone)
    assert S.grade.blocks([1, 2, 3], [0, 0, 0], [1, 1, 1]) is None


def test_a_verdict_needs_the_whole_range_on_one_side(S):
    v = lambda lo, hi: S.grade.verdict({"range": [lo, hi]})  # noqa: E731
    assert [v(1, 2), v(-.1, 1), v(-1, -.1)] == ["yes", "can't tell", "no, worse"] and S.grade.verdict(None) == "not enough data"


def test_the_rival_never_learns_from_its_test_days_or_reads_a_later_blend(S):
    n = 300
    T = {"day": np.arange(n), "y": np.ones(n), "X": {c: np.ones(n) for c in ("blend_new", "blend_13", "blend_19", "blend_13_50", "nws", "now_t", "recent_miss", "gefs_wet")}}
    for past in (False, True):
        F = list(S.rival.folds(T, list(range(100, 200)), past))
        assert sorted(i for _, te in F for i in te if 100 <= i < 200) == list(range(100, 200))
        for tr, te in F:
            assert np.abs(tr[:, None] - te[None]).min() > S.lib.CFG["rival"]["past_gap_days" if past else "gap_days"] - (not past)
            assert not past or tr.max() < te.min()
    assert S.rival.columns(T, True, True) == ["blend_new", "nws", "now_t", "recent_miss", "gefs_wet"]
    assert S.rival.columns(T, False, False) == ["blend_new", "gefs_wet"]


def test_windows_are_the_blends_own(S):
    d0 = datetime(2026, 7, 1, tzinfo=timezone.utc)
    h = lambda k, d: [round((t - d0).total_seconds() / 3600) for t in S.figures.window(k, d0, d)]  # noqa: E731
    assert h("rain", 1) == [36, 48, 48] and h("high", 0) == [12, 30, 24] and h("low", 1) == [24, 42, 36]


def test_only_reports_that_were_out_are_read(S):
    now = datetime(2026, 7, 1, 10, 15, tzinfo=timezone.utc)
    R = [{"t": now + timedelta(minutes=m), "f": 60.0, "td": 50.0} for m in (-800, -60, -11, -5, 0, 30)]
    assert [r["t"] for r in S.figures.known(R, now)] == [now - timedelta(minutes=60), now - timedelta(minutes=11)]


def test_a_forecaster_changes_only_what_it_makes_a_case_for(S, monkeypatch, tmp_path):
    K = {"questions": [{"id": "K1", "form": "chance"}, {"id": "K2", "form": "points"}], "default": {"K1": .2, "K2": [50, 55, 60]}}
    monkeypatch.setitem(S.answers._KEYS, "p", K)
    monkeypatch.setattr(S.answers, "path", lambda pid, arm: tmp_path / "a.json")

    def said(arm="numbers-opus", **m):
        S.lib.write(tmp_path / "a.json", {"moves": {k: dict(zip(("to", "because", "why"), v)) for k, v in m.items()}, "remembered": False})
        return S.answers.answer("p", arm)
    assert said() == {"K1": .2, "K2": [50, 55, 60]}                                           # changing nothing is an answer
    assert said(K2=([51.4, 56, 61], "setup", "a front")) == {"K1": .2, "K2": [51, 56, 61]}
    assert said(K1=(.5, "setup", "")) == said(K1=(.5, "a hunch", "x")) == said(K1=(.5, "words", "x")) == said()      # no reason, or one its page can't give
    assert said("text-opus", K1=(.5, "words", "x"))["K1"] == .5
    assert [said(K1=(1.2, "setup", "x")), said(K2=([55, 50, 60], "setup", "x")), said(K2=([50, 60], "setup", "x")), said(K9=(.5, "setup", "x"))] == [None] * 4


def test_the_three_rules_for_a_move(S):
    f, c = S.grade.tempered, S.lib.CFG["cap"]
    assert [f("chance", .2, .5, r) for r in ("full", "half", "cap")] == pytest.approx([.5, .35, .2 + c["chance"]])
    assert f("points", [50, 55, 60], [50, 51, 61], "cap") == [50, 55 - c["degrees"], 61] and f("points", [50, 55, 60], [50, 51, 61], "half") == [50, 53, 60.5]


def test_each_kind_of_question_counts_the_same(S):
    """Squared misses and degrees can't be added: halving one kind's miss is half its share of the gain, however big its numbers are."""
    R = [{"day": d, "days": 1, "place": "BOS", "family": f, "miss": {"x": m * (.5 if f == "temps" else 1), "y": m}} for d in range(50) for f, m in (("rain", .1), ("rain", .1), ("temps", 3))]
    assert S.grade.versus(R, "x", "y")["gain"] == pytest.approx(25)
    assert S.grade.versus(R, "x", "y", S.grade.FAM("temps"))["gain"] == pytest.approx(50)


def test_every_forecaster_has_a_page_and_only_the_words_differ(S):
    a, b = S.seats.job("numbers"), S.seats.job("text")
    assert "{" + "WORDS}" not in a + b and "{KINDS}" not in a + b and "words" not in a and '"words"' in b
    assert {x["page"] for x in S.lib.CFG["arms"].values()} == {"numbers", "text"}
    P = S.lib.plan()["pages"]
    assert {n for p in P for n in p["stages"]} == set(S.lib.CFG["stages"]) and not [p for p in P if p["id"].startswith("20260514")]
    seen = {m["stamp"]: m["kind"] for m in S.lib.plan()["mornings"]}
    assert all((seen[p["stamp"]] == "practice") == (p["stages"] == [0]) for p in P)


def test_new_numbers_are_read_only_when_their_group_was_kept(S):
    X = {"X": dict.fromkeys(("blend_new", "aifs", "aifs_cloud", "tr_gfs1", "w_now_east", "t_change"))}
    assert S.rival.columns(X, True, True) == ["blend_new", "t_change"]
    assert S.rival.columns(X, True, True, ("aifs", "tr_")) == ["blend_new", "aifs", "aifs_cloud", "tr_gfs1", "t_change"]
    assert S.rival.columns(X, True, False, ("w_",)) == ["blend_new"]


def test_a_wind_is_two_numbers_and_a_sky_is_its_cloudiest_layer(S):
    assert S.figures.side(350, 10)[0] == pytest.approx(-S.figures.side(10, 10)[0]) and S.figures.side(None, 5) == (None, None)
    assert [S.outcomes.sky(m) for m in ("KBOS 18008KT 10SM FEW020 BKN150 01/M06 RMK OVC", "KBOS CLR 01/M06", "KBOS 01/M06")] == [.75, 0, None]


def test_pure_guesses_do_not_look_like_memory(S):
    """Taking the normal from both sides linked two sets of guesses; taking a line on it out of both does not."""
    r, old, new = np.random.default_rng(2), [], []
    for _ in range(200):
        normal = r.normal(70, 15, 200)
        real, said = normal * .9 + r.normal(5, 7, 200), r.uniform(40, 95, 200)
        old.append(np.corrcoef(said - normal, real - normal)[0, 1])
        new.append(np.corrcoef(S.memorycheck.rest(said, normal), S.memorycheck.rest(real, normal))[0, 1])
    assert np.mean(old) > .1 and abs(np.mean(new)) < .02


def test_hard_questions_are_marked_by_the_evidence_alone(S, monkeypatch):
    """The marks come from the sources' own numbers: the fifth where they stand furthest apart, whatever happened."""
    P = [{"id": f"2026060{k}A", "stamp": f"2026060{k}T1015"} for k in range(1, 6)]
    monkeypatch.setattr(S.answers, "key", lambda pid: {"questions": [{"id": "K1", "place": "BOS", "kind": "rain", "days": 1, "form": "chance", "line": .01}]})
    monkeypatch.setattr(S.grade, "happened", lambda *a: pytest.fail("an outcome was read"))
    table = {("rain", p["stamp"], "BOS", 1): {"blend_new": .3 if i == 3 else .1, "gefs_wet": .1 * i, "ec_wet": .1} for i, p in enumerate(P)}
    K = S.grade.hard(table, P)
    assert [p for p, v in K.items() if v["hard"]] == ["20260605A"] and [p for p, v in K.items() if v["unsure"]] == ["20260604A"]


def test_every_airports_point_forecast_loses_the_same_heading(S):
    def part(zone, name):
        return f"662\nFOUS54 KXYZ 180707\nPoint Forecast Matrices\n207 AM CDT Mon May 18 2026\n{zone}\n{name}\n32.91N  97.03W Elev. 562 ft\n207 AM CDT Mon May 18 2026\nDate   Mon 05/18/26\nTemp   71 72\nRH     50 51\n"
    a, b = S.page.point_table(part("AAZ118-182100-", "First Field")), S.page.point_table(part("BBZ001-182100-", "Second Field-Some Town"))
    assert a == b and "Temp   71 72" in a and "RH" not in a and "Elev" not in a
    assert S.page.point_table(None) == "not available"
