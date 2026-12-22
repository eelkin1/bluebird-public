"""Safety wording tests (Implementation Plan 2.4 done-when; Product Document §19)."""

import pytest

from bb import safety

BANNED = ["Grace is called tonight", "grace was called at 11", "Grace has been called!",
          "grace's called", "You can go home now", "head  home after 2", "you can leave",
          "Leave the tent at 1", "GRACE IS NOW CALLED", "grace’s called"]
FINE = ["FORECAST: Tonight: 62% chance of grace by the shift start.",
        "Odds of a call before the shift starts: 25%", "the home game is at 7",
        "they may call grace later", "homework"]


@pytest.mark.parametrize("text", BANNED)
def test_banned_phrases_blocked(text):
    with pytest.raises(safety.Unsafe):
        safety.check_text(text)


@pytest.mark.parametrize("text", FINE)
def test_fine_phrases_pass(text):
    safety.check_text(text)


def test_every_push_starts_forecast():
    with pytest.raises(safety.Unsafe):
        safety.check_push("Tonight: 62% chance of grace.", 62)
    assert safety.check_push("FORECAST: Tonight: 62% chance of grace.", 62).startswith("FORECAST:")


def test_push_number_must_equal_card():
    with pytest.raises(safety.Unsafe):
        safety.check_push("FORECAST: Tonight: 70% chance of grace.", 62)
    with pytest.raises(safety.Unsafe):
        safety.check_push("FORECAST: Tonight: likely grace.", 62)


def test_template_is_checked():
    t = safety.push_text("Tonight", 62, "Cold path: the app is forecast to reach 32 by 1 am.")
    assert t.startswith("FORECAST: Tonight: 62%")
    with pytest.raises(safety.Unsafe):
        safety.push_text("Tonight", 90, "You can go home.")
