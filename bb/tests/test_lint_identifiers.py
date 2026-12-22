"""bb lint identifier allowances (level 3.4 segment 14, JC-76)."""

import pytest

from bb import lint


@pytest.mark.parametrize("text", [
    "Run 2026-12-08T00Z shows clouds.", "Runs d20261207T184242Z and 20261207T12Z.",
    "Case rdu-freeze-20261207-2 is open.", "HTTP 503 from ECMWF; HTTP Error 404 too.",
    "The 9 m sensor reads warmer than the 2 m sensor; the 10 m wind drops.",
    "The 12Z and 18 UTC runs agree; obs at 06:00Z.", "Through Tue 8 and Wed 9.",
    "Nights 8-9 Dec look dry.", "Output 52108b12c2fc is saved.", "The p10 and p90 members.",
    "bb point gave exit code 2 and a 429.", "Member ev12 and slot f084.",
    "Several HRRR 19Z hours were not posted.", "KRDU 5-minute reports at 9 pm.",
    "No 3-hour trends yet.", "That is within the 15-point tolerance.",
    "The 15-point disagreement test cannot be run.", "Native 3-hourly steps.",
    "The table runs to 12-08 13Z, not 12-09 00Z.", "NWS AFD 12-07.", "KRDU 5-minute readings.",
])
def test_identifiers_are_not_typed_numbers(text):
    """"""
    assert lint.bare_digits(text) == []


@pytest.mark.parametrize("text", ["Low near 27 degrees.", "Odds 35% tonight.", "6 inches of snow.",
                                  "The drop was 7 degrees overnight.", "HTTP 50 percent",
                                  "Below 34F tonight.", "In 48 hours.", "A 15 point gap.",
                                  "Wind 5 kt.", "Lows in the 30s.", "Warmer by several degrees.",
                                  "Several hours late.", "A 30-hour lead.", "Three inches.",
                                  "The gap is over 15 points.",
                                  "A 1/0/0 split.", "Shares are 0 or 1.", "No cycle in the last 30 h."])
def test_data_numbers_still_fail(text):
    assert lint.bare_digits(text) != []


def test_brief_names_the_baseline_path():
    """Level 3.4 seg 15: seats searched for the baseline in round one (eval run 2)."""
    from bb import brief
    q = {"case": "c1", "events": [], "seat_questions": {"ensemble-analyst": "How sure?"}}
    text = brief.render(q, "ensemble-analyst", "t20261207T000000Z")
    assert "cases/c1/runs/t20261207T000000Z/baseline.json" in text
    assert "baseline_inputs.json" in text
