""""""

import pytest

from bb import lint, memo


def _memo(text):
    return {"schema": "memo.v1", "seat": "local-analyst", "case": "c", "round": 1, "issued_utc": "2026-12-11T20:00Z",
            "bottom_line": text, "events": [{"id": "E1", "basis_refs": [], "no_basis": True}], "moves": [],
            "evidence": [], "ratings": [], "what_would_change": [], "lessons": [], "gaps": []}


def test_numbers_refused_only_when_asked():
    m = _memo("Lows in the 20s with wind 10 kt; calm by 7 to 10 pm.")
    assert memo.typed_numbers(m) == ["20", "10"]
    assert not any("typed numbers" in e for e in memo.check(_memo("Lows in the 20s."), numbers=False))
    errs = memo.check(_memo("Lows in the 20s."), numbers=True)
    assert any("typed numbers in prose: '20'" in e for e in errs)


def test_refs_judgment_and_clock_times_pass():
    m = _memo("Low {{ref:abc123def456.x|degF}} by 01Z. Odds near 30% (judgment). Calm from 7 to 10 pm.")
    assert memo.typed_numbers(m) == []


def test_clock_ranges_and_z_hours_are_times():
    assert lint.bare_digits("by about 7 to 10 pm EST") == []
    assert lint.bare_digits("at 23Z") == []
    assert lint.bare_digits("10 to 12 inches")   # amounts still caught


def test_hook_side_check_needs_no_packages():
    """The memo hook runs under bare python3 (no yaml, no pint)."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    code = ("import sys; sys.path.insert(0, '.'); from bb import memo; "
            "m = {'bottom_line': 'Wind near 10 kt by 7 to 10 pm.'}; print(memo.typed_numbers(m))")
    out = subprocess.run([sys.executable, "-S", "-c", code], cwd=root, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "['10']"


def test_number_patterns_json_matches_lint_yaml():
    import json
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    y = yaml.safe_load((root / "config" / "lint.yaml").read_text())
    j = json.loads((root / "config" / "lint_numbers.json").read_text())
    assert j["allow"] == y["allow"] and j["number_words"] == y["number_words"], \
        "regenerate config/lint_numbers.json from config/lint.yaml"



@pytest.mark.parametrize("text", ["a one-in-ten chance of a freeze", "about one chance in five",
                                  "three-to-one odds against", "three to one against", "even odds",
                                  "it is a coin flip", "a coin toss", "one in a hundred",
                                  "two chances in three"])
def test_odds_in_words_are_numbers(text):
    assert lint.bare_digits(text), text
    assert memo.typed_numbers({"bottom_line": text}), text


@pytest.mark.parametrize("text", ["no one model wins", "the second half of the night",
                                  "from one model to the next"])
def test_ordinary_words_still_pass(text):
    assert lint.bare_digits(text) == [], text


def test_vague_quantities_checked_in_briefings_not_memos():
    for text in ["a few hours later", "half the members", "a couple of degrees"]:
        assert lint.bare_digits(text), text
        assert memo.typed_numbers({"bottom_line": text}) == [], text
    assert memo.typed_numbers({"bottom_line": "two of the members"})   # spelled-out numbers still caught
