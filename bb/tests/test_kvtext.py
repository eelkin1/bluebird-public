"""bb.kvtext: K-ville card words (section 7 phrases, trust ramp, track record)."""

import pytest

from bb import kvtext


@pytest.mark.parametrize("pct,w", [(1, "almost no chance"), (4, "almost no chance"), (5, "very unlikely"),
                                   (19, "very unlikely"), (20, "unlikely"), (44, "unlikely"), (45, "coin flip"),
                                   (55, "coin flip"), (56, "likely"), (80, "likely"), (81, "very likely"),
                                   (95, "very likely"), (96, "almost certain"), (99, "almost certain")])
def test_words_half_open(pct, w):
    assert kvtext.word(pct) == w


@pytest.mark.parametrize("pct,w", [(3, "unlikely"), (10, "unlikely"), (50, "coin flip"), (90, "likely"), (99, "likely")])
def test_learning_cap(pct, w):
    assert kvtext.word(pct, learning=True) == w


@pytest.mark.parametrize("pct,f", [(3, "less than 1 in 20"), (7, "about 1 in 14"), (40, "about 4 in 10"),
                                   (97, "more than 19 in 20")])
def test_frequency(pct, f):
    assert kvtext.frequency(pct) == f


def test_decorate_learning_and_after():
    p = {"number_a_pct": 90, "dominant": "cold"}
    d = kvtext.decorate(p, 2)
    assert d["word"] == "likely" and d["learning"].startswith("Learning the arbiter (2 of 7")
    assert d["why"] == "Mostly the app reading dropping to 32 or lower."
    d = kvtext.decorate(p, 7)
    assert d["word"] == "very likely" and d["learning"] is None


def test_learning_nights_counts_window_nights():
    rs = [{"night": "2026-12-20", "in_window": True}, {"night": "2026-12-20", "in_window": True},
          {"night": "2026-12-21", "in_window": False}, {"night": "2026-12-22", "in_window": True}]
    assert kvtext.learning_nights(rs) == 2


def test_track_record_from_backtest_files():
    t = kvtext.load_track()
    assert t["source"] == "backtest" and len(t["lines"]) == 4
    assert t["standing"] == "Bluebird is not a safety system."


def test_display_clamped_ledger_number_kept():
    d = kvtext.decorate({"number_a_pct": 100, "dominant": "snow"}, 7)
    assert d["display_pct"] == 100 and d["number_a_pct"] == 100   # no 99% ceiling (JC-F9)
    assert kvtext.decorate({"number_a_pct": 0, "dominant": "cold"}, 7)["display_pct"] == 0   # no 1% floor (JC-F8)


def test_event_line_names_the_shift_start():
    """Step 2 L1 0.4: the percent's event and window, by the night's weekday (config night_hours)."""
    assert kvtext.event_line("2027-01-11") == "Chance grace is in effect at your shift start, 1 am"     # Mon
    assert kvtext.event_line("2027-01-15") == "Chance grace is in effect at your shift start, 2:30 am"  # Fri
    assert kvtext.event_line(None) == "Chance grace is in effect at your shift start"


def test_decorate_has_no_one_in_x_and_says_the_offset_is_unmeasured():
    out = kvtext.decorate({"number_a_pct": 43, "dominant": "cold", "night_date": "2027-01-12"}, 0)
    assert "frequency" not in out and out["event_line"].endswith("1 am")
    assert "isn't measured yet" in out["offset_note"]
