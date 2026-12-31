"""bb.challenge: plain words and structured drops, the recompute (JC-S3-20)."""

import pytest

from bb import challenge as ch


@pytest.mark.parametrize("text,want", [
    ("The European and Canadian snow amounts look inflated; drop the European and Canadian here.", ["ecmwf", "canada"]),
    ("I would leave out the Canadian snow, it runs too warm aloft.", ["canada"]),
    ("I don't trust the Blend here: its water is too low for a clipper.", ["nbm"]),
    ("Ignore GEFS for this one.", ["noaa"]),
    ("Without the European the number falls.", []),
    ("Without the European's help the low stays offshore.", []),
    ("Even without GEFS support, the ECMWF shows a coastal low.", []),
    ("I discount the GEM's warm nose, it's a known bias.", []),
    ("Ignoring WPC's QPF for now, the ensembles favor 2-4 in.", []),
    ("Excluding the 06Z GEFS run, the trend is colder.", []),
    ("Set aside the question of timing; the European is wetter.", []),
    ("Removing the Canadian members' warm outliers, the spread narrows.", []),
    ("The NBM is too low; ignore it.", ["nbm"]),
    ("Of the three, the Canadian is the one to drop.", ["canada"]),
    ("There is no reason to ignore the European.", []),
    ("Don't drop the Canadian.", []),
    ("Heavy snow is unlikely, but I no longer ask to leave out the American members: the radar shows they are plausible.", []),
    ("I withdraw my call to drop the European.", []),
    ("The European no longer fits the radar, so leave out the European.", ["ecmwf"]),
    ("The European is wetter than the American.", []),
    ("Drop the clipper totals by a third.", []),
])
def test_from_text(text, want):
    assert ch.from_text(text) == want


def test_from_memo_structured_and_words():
    memo = {"seat": "local-analyst", "bottom_line": "Leave out the Canadian; its valley totals are inflated.",
            "moves": [{"why": "x"}],
            "seat_extra": {"unexpected": {"drop_sources": [{"source": "ecmwf", "event": "E2", "why": "too wet"}]}}}
    cs = ch.from_memo(memo)
    assert [(c["source"], c["event"], c["said"]) for c in cs] == [("ecmwf", "E2", "structured"), ("canada", None, "words")]
    assert ch.for_event(cs, "E1") == [cs[1]]


def test_without_recomputes_with_the_start_rule():
    votes = {"noaa": 0.6, "ecmwf": 0.95, "canada": 0.9}
    p, why = ch.without(votes, None, ["ecmwf", "canada"])
    assert p == pytest.approx(0.6) and why is None
    p, _ = ch.without(votes, 0.2, ["ecmwf"])                     # half to the Blend still applies
    assert p == pytest.approx(0.5 * 0.75 + 0.5 * 0.2)
    p, _ = ch.without(votes, 0.2, ["nbm"])
    assert p == pytest.approx((0.6 + 0.95 + 0.9) / 3)
    assert ch.without(votes, None, ["noaa", "ecmwf", "canada"])[0] is None


def test_derived_figure():
    cs = [{"seat": "ensemble-analyst", "source": "ecmwf", "event": None, "why": "inflated"},
          {"seat": "local-analyst", "source": "canada", "event": None, "why": "too warm"}]
    d = ch.derived({"noaa": 0.6, "ecmwf": 0.95, "canada": 0.9}, None, cs, "E1")
    assert d["id"] == "without:ecmwf+canada" and d["p"] == pytest.approx(0.6)
    assert d["measures"] == "The models' number without the European ensemble and the Canadian ensemble"
    assert ch.derived({"noaa": 0.6}, None, [], "E1") is None


def test_memo_schema_takes_drop_sources():
    import copy
    import json
    from pathlib import Path

    from bb import memo as bbmemo
    base = json.loads(Path("bb/tests/fixtures/memo/local-analyst-r2.json").read_text())
    assert bbmemo.check(copy.deepcopy(base)) == []
    good = dict(copy.deepcopy(base), drop_sources=[{"source": "ecmwf", "event": "E1", "why": "inflated"}])
    assert bbmemo.check(good) == [] and good["drop_sources"][0]["source"] == "ecmwf"
    bad = dict(copy.deepcopy(base), drop_sources=[{"source": "ukmet"}])
    assert bbmemo.check(bad) != []


def test_annotate_adds_without_beside_p_base(tmp_path):
    import json
    md = tmp_path / "memos" / "r1"
    md.mkdir(parents=True)
    (md / "ensemble-analyst.json").write_text(json.dumps({"seat": "ensemble-analyst",
        "bottom_line": "Drop the European and Canadian: their snow is inflated.", "moves": []}))
    inputs = {"snow": {"E1": {"p": 0.6}}, "snow_families": {"E1": {"ecmwf": {"p": 0.95}, "geps": {"p": 0.9}}},
              "nbm": {}, "wpc": {}}
    asm = {"events": [{"event": "E1", "p_base": 0.82}, {"event": "E2", "p_base": 0.4}]}
    out = ch.annotate(asm, tmp_path, inputs, {"gefs": "noaa", "ecmwf": "ecmwf", "geps": "canada"})
    assert out["events"][0]["without"]["p"] == pytest.approx(0.6)
    assert "without" not in out["events"][1]
    assert ch.direction(0.82, 0.6) == "too high" and ch.direction(0.3, 0.6) == "too low"


def test_skeleton_names_match():
    from bb import skeleton
    assert skeleton.DROP_NAMES == ch.NAMES


def test_words_never_widen_a_drop_the_memo_names_an_event_for():
    """"""
    cs = ch.from_memo({"seat": "ensemble-analyst", "bottom_line": "Leave out the American members for wind.", "moves": [],
                       "drop_sources": [{"source": "noaa", "event": "E2", "why": "gusts too strong"}]})
    assert [(c["source"], c["event"]) for c in cs] == [("noaa", "E2")]
