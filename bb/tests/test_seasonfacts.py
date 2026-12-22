"""Level 5.4 segment 3: the open season facts and their defaults."""

import copy
from datetime import date, datetime, timezone

from bb import config, doctor, seasonfacts as sf


def test_defaults_match_the_values_runs_use():
    kv = config.load("kville")
    f = {x["fact"]: x for x in sf.facts()}
    assert f["first_tenting_night"]["default"] == str(kv["first_tenting_night"])
    assert f["owner_period"]["default"] == kv["owner_period_start"]
    assert {"27708", "kville_gps"} <= set(kv["readings"]["locations"])
    assert kv["night_hours"]["sun_thu"] == {"start": "01:00", "end": "07:00"}
    assert kv["night_hours"]["fri_sat"] == {"start": "02:30", "end": "07:00"}


def test_due_from_1_jan_until_the_first_night_while_any_is_open():
    assert not sf.due(date(2026, 12, 31)) and sf.due(date(2027, 1, 1)) and sf.due(date(2027, 1, 10))
    assert not sf.due(date(2027, 1, 11))
    c = copy.deepcopy(sf.settings())
    c["confirmed"] = {k: "2027-01-02" for k in c["facts"]}
    assert sf.unconfirmed(c) == [] and not sf.due(date(2027, 1, 5), c)


def test_ask_text_lists_only_open_facts_numbered():
    c = copy.deepcopy(sf.settings())
    c["confirmed"] = {"owner_period": "2027-01-02"}
    t = sf.ask_text(c)
    assert "1. When is the first tenting night" in t and "tenting period" not in t
    assert t.count("Bluebird assumes:") == len(c["facts"]) - 1


def test_doctor_names_open_facts_only_in_january():
    assert doctor.check_season_facts(root=config.ROOT, now=datetime(2026, 12, 20, tzinfo=timezone.utc)) == []
    f = doctor.check_season_facts(root=config.ROOT, now=datetime(2027, 1, 3, tzinfo=timezone.utc))
    assert len(f) == 1 and f[0].severity == "notice" and "first_tenting_night" in f[0].detail
