""""""

from datetime import datetime
from pathlib import Path

from bb import config

ROOT = Path(__file__).resolve().parents[2]
EXCERPT = (ROOT / "data/kville/policy/2026-27-policy-excerpt.md").read_text()


def test_threshold_from_policy_wording():
    k = config.load("kville")
    assert "at or below 32°F" in EXCERPT and k["threshold"]["wording"].startswith("at or below 32")
    assert k["threshold"]["w32"] == 0.9  # addendum 3.2 rule for "at or below 32"


def test_triggers_match_policy_text():
    t = config.load("kville")["triggers"]
    assert t["snow_accumulated_in_gt"] == 2 and "Greater than 2” of accumulated snow" in EXCERPT
    assert t["sustained_wind_mph_gt"] == 35 and "higher than 35 mph" in EXCERPT
    assert t["lightning_radius_mi"] == 6 and "six-mile radius" in EXCERPT


def test_periods_contiguous_and_dated():
    p = config.load("kville")["periods"]
    order = ["black", "blue", "white"]
    for a, b in zip(order, order[1:]):
        assert p[a]["end"] == p[b]["start"]
    start = datetime.fromisoformat(p["black"]["start"])
    end = datetime.fromisoformat(p["white"]["end"])
    assert start.strftime("%a %d %b %H:%M") == "Sun 10 Jan 16:00"
    assert end.strftime("%a %d %b %H:%M") == "Sun 07 Feb 10:00"
    assert (end.date() - start.date()).days == 28  # 28 nights, as the addendum says


def test_night_hours_equal_shift_start():
    k = config.load("kville")
    assert k["night_hours"]["sun_thu"]["start"] == k["grace"]["shift_start"]["sun_thu"] == "01:00"
    assert k["night_hours"]["fri_sat"]["start"] == k["grace"]["shift_start"]["fri_sat"] == "02:30"


def test_p_checks_candidates_are_fri_sat():
    c = config.load("kville")["p_checks"]["candidate_nights"]
    assert [datetime.fromisoformat(d).strftime("%a") for d in c] == ["Fri", "Sat"]
