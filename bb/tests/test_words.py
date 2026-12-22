"""The briefings' own sentences, found and checked (bb.words; step 4 P1)."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bb import words as w

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
MADE = datetime(2030, 1, 17, 6, 15, tzinfo=ET)       # a Thursday


def at(day, hour):
    return datetime(2030, 1, day, tzinfo=ET) + timedelta(hours=hour)


def found(text, kind=None):
    return [c for c in w.find(text, MADE) if kind in (None, c["kind"])]


def hours(text, kind):
    return [(c["from"], c["to"]) for c in found(text, kind)]


# ----- finding them -----
@pytest.mark.parametrize("text, want", [
    ("Saturday evening and Sunday should be dry.", [(19, 17, 24), (20, 0, 24)]),
    ("High pressure keeps Monday and Tuesday dry and slowly milder.", [(21, 0, 24), (22, 0, 24)]),
    ("Monday afternoon through Tuesday: dry.", [(21, 12, 48)]),
    ("Sunday dry (0%), Monday 75% for an inch, Tuesday dry (0%).", [(20, 0, 24), (22, 0, 24)]),
    ("Sunday: dry by day.", [(20, 7, 19)]),
    ("Tonight should be dry.", [(17, 19, 31)]),
    ("Showers Thursday evening, then a dry, cold Friday night.", [(18, 19, 31)]),
    ("The one cold night, Friday, is dry.", [(18, 19, 31)]),
])
def test_dry_days(text, want):
    assert hours(text, "dry") == [(at(d, a), at(d, b)) for d, a, b in want]


@pytest.mark.parametrize("text", [
    "Dry air moves in on Tuesday.", "A dry west wind sets in on Tuesday.", "If the models are right, Sunday is dry.",
    "Roads should be treated and dry by late morning.", "A brief dry, cold shot follows Friday night.",
    "Saturday brings snow and later turns dry.", "Saturday could be dry."])
def test_not_a_dry_claim(text):
    assert hours(text, "dry") == []


def test_start_and_stop_take_the_day_named_before_them():
    text = "Snow is coming Monday morning. It should start around 5 am to 7 am, fall hardest until about 9 am and stop by about noon."
    assert hours(text, "start") == [(at(21, 5), at(21, 7))]
    assert hours(text, "stop") == [(None, at(21, 12))]


def test_the_day_after_the_hours_wins_and_am_is_shared():
    text = "It is quiet on Saturday. It should start after 7 pm Sunday, but mostly between 1 and 7 am Monday and end by mid-morning."
    assert hours(text, "start") == []
    assert hours(text, "mostly") == [(at(21, 1), at(21, 7))]
    assert hours(text, "stop") == [(None, at(21, 10))]


def test_details_and_the_what_would_change_list_are_left_out():
    text = ("Sunday should be dry.\n\n**What would change it:**\n- By Monday, snow may start around 5 am to 7 am.\n\n"
            "**What to do:** Tuesday should be dry.\n\n## Details\nMonday should be dry.")
    assert [c["from"] for c in found(text)] == [at(20, 0), at(22, 0)]


@pytest.mark.parametrize("text", [
    "The total is not likely to land near an inch.", "The total isn't expected to land near an inch.", "A total near an inch is unlikely.",
    "Monday's snow could end by noon.", "Snow may start around 5 am to 7 am Monday.", "Monday's rain might stop by 9 am."])
def test_a_maybe_or_a_no_is_not_a_promise(text):
    assert found(text) == []


def test_amounts_and_moves():
    assert [(c["low_in"], c["high_in"]) for c in found("The total probably lands near an inch or a little more.")] == [(0.5, 1.5)]
    assert [(c["low_in"], c["high_in"]) for c in found("We expect 2 to 4 inches in town.")] == [(2.0, 5.0)]
    assert found("An inch or more is likely (75%).") == []
    assert [c["points"] for c in found("The inch number often moves about 15 points either way.")] == [15]
    assert found("Move it to 6 am.") == [] and found("Snow moves in by 6 pm Sunday.", "move") == []


# ----- checking them -----
def csv(rows):
    return "station,valid,wxcodes,p01i\n" + "\n".join(f"X,{t:%Y-%m-%d %H:%M},{c},{p}" for t, c, p in rows)


def station(wet, codes=True, hours=48, start=datetime(2030, 1, 21, 0, 54, tzinfo=UTC)):
    """Hourly reports; `wet`: the hours (from the start) with precipitation."""
    return w.wx_reports(csv([(start + timedelta(hours=k), "-SN" if codes and k in wet else "null", 0.05 if k in wet else "0.00") for k in range(hours)]))


def claim(kind, a, b):
    t = lambda h: None if h is None else datetime(2030, 1, 21, tzinfo=UTC) + timedelta(hours=h)
    return {"kind": kind, "from": t(a), "to": t(b)}


def test_a_start_inside_the_hours_or_an_hour_off_is_right():
    rep = station(range(14, 20))                                       # first snow reported at 14:54
    assert w.check_time(claim("start", 13, 15), rep) == {"right": True, "came": True, "at": "2030-01-21T14:54:00Z", "off_h": 0.0}
    assert w.check_time(claim("start", 12, 14), rep)["right"]
    late = w.check_time(claim("start", 10, 12), rep)
    assert not late["right"] and late["off_h"] == 2.9


def test_a_stop_by_noon_can_be_early_but_not_late():
    rep = station(range(14, 20))                                       # first dry report at 20:54
    assert w.check_time(claim("stop", None, 23), rep)["right"] and not w.check_time(claim("stop", None, 18), rep)["right"]


def test_an_airfield_without_weather_codes_is_read_from_its_rain_gauge():
    got = w.check_time(claim("start", 13, 15), station(range(14, 20), codes=False))
    assert got["right"] and got["at"] == "2030-01-21T14:24:00Z"        # the middle of the first wet hour


def test_snow_that_never_came_and_an_airport_that_never_reported():
    assert w.check_time(claim("start", 13, 15), station([])) == {"right": False, "came": False}
    assert w.check_time(claim("start", 13, 15), station([], hours=8)) is None


def test_mostly_counts_the_water():
    rep = station(range(14, 20))
    assert w.check_time(claim("mostly", 14, 18), rep)["right"] and not w.check_time(claim("mostly", 8, 15), rep)["right"]


def test_dry_means_under_a_hundredth():
    assert not w.check_dry(claim("dry", 12, 24), station([14]))["right"]
    assert w.check_dry(claim("dry", 0, 12), station([14]))["right"]


def test_summary():
    rows = [{"kind": "start", "right": True, "off_h": 0.0}, {"kind": "start", "right": False, "off_h": -2.4},
            {"kind": "start", "right": None}, {"kind": "dry", "right": True}]
    assert w.summary(rows) == {"start": {"n": 2, "right": 1, "typical_off_h": 2.4}, "dry": {"n": 1, "right": 1}}
