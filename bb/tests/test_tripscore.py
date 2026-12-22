"""bb.tripscore: trip cases, catch, heads-ups and the tuning rule (level 2.6, JC-38)."""

from bb import tripscore as t


def test_group_of_maps_snow_and_ice_wires_by_place():
    for place in ("krdu", "kbos", ""):
        assert t.group_of(place, "snow_lo") == "snow" and t.group_of(place, "snow_hi") == "snow_major"
    assert t.group_of("krdu", "ice") == "ice" and t.group_of("kbos", "ice") is None
    assert t.group_of("kbos", "ice_hi") == "ice_hi" and t.group_of("kbos", "gust") == "wind"


def test_consecutive_dates_are_one_case():
    cs = t.cases({("kbos", "snow"): {"2025-01-05", "2025-01-06", "2025-01-09"}})
    assert cs == [("kbos", "snow", "2025-01-05", "2025-01-06"), ("kbos", "snow", "2025-01-09", "2025-01-09")]


ODDS = {("2025-01-04", "krdu", "snow", "2025-01-06"): 0.25,
        ("2025-01-05", "krdu", "snow", "2025-01-06"): 0.35,
        ("2025-01-06", "krdu", "snow", "2025-01-06"): 0.40,
        ("2025-01-07", "krdu", "snow", "2025-01-06"): 0.90}   # issued after the day: ignored


def test_tripped_takes_the_first_morning_on_or_before_the_day():
    f = t.tripped(ODDS, set(), {"snow": 0.20})
    assert f == {("krdu", "snow", "2025-01-06"): "2025-01-04"}
    assert t.tripped(ODDS, set(), {"snow": 0.95}) == {}


def test_catch_counts_covered_event_days_only():
    truth = {("krdu", "snow", "2025-01-06"): True, ("krdu", "snow", "2025-01-20"): True}
    cover = t.covered(ODDS, set())
    assert t.catch(t.tripped(ODDS, set(), {"snow": 0.2}), truth, cover, "snow", ["krdu"]) == (1, 1)


def test_headup_needs_two_mornings_running():
    assert t.headups(ODDS, 0.30) == {("krdu", "snow", "2025-01-06"): "2025-01-06"}
    assert t.headups(ODDS, 0.38) == {}


def test_jump_wire_fires_on_a_25_point_move():
    series = {("krdu", "snow", "2025-01-08"): {"2025-01-04": 0.05, "2025-01-05": 0.31}}
    assert t.jumps(series, 25) == {("krdu", "jump", "2025-01-08"): "2025-01-05"}
    assert t.jumps(series, 30) == {}


def test_tune_keeps_the_default_when_catch_is_out_of_reach():
    sw = {"wind": [{"trip_p": 0.1, "caught": 9, "events": 10}, {"trip_p": 0.3, "caught": 8, "events": 10},
                   {"trip_p": 0.5, "caught": 5, "events": 10}],
          "snow": [{"trip_p": 0.1, "caught": 1, "events": 4}, {"trip_p": 0.2, "caught": 1, "events": 4}]}
    got = t.tune(sw, {"wind": 0.2, "snow": 0.2}, 0.8)
    assert got["wind"]["trip_p"] == 0.3 and got["wind"]["meets_catch"]
    assert got["snow"] == {"trip_p": 0.2, "default": 0.2, "meets_catch": False}


def test_place_override_beats_the_default_line():
    from bb import tripwires
    table = {"snow": 0.20, ("krdu", "snow"): 0.15}
    assert tripwires.line(table, "krdu", "snow") == 0.15 and tripwires.line(table, "kbos", "snow") == 0.20
    odds = {("2025-01-05", "krdu", "snow", "2025-01-06"): 0.17, ("2025-01-05", "kbos", "snow", "2025-01-06"): 0.17}
    assert set(t.tripped(odds, set(), table)) == {("krdu", "snow", "2025-01-06")}


def test_config_holds_owners_durham_lines():
    from bb import tripwires
    assert tripwires.trip_p("krdu", "snow") == 0.15 and tripwires.trip_p("krdu", "wind") == 0.05
    assert tripwires.trip_p("krdu", "cold") == 0.10 and tripwires.trip_p("kbos", "wind") == 0.20
    assert tripwires.trip_p("kbos", "cold") == 0.30
