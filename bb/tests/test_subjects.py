"""Step 4 Q4, item 2.8: one row a subject on Briefings."""

import json
from datetime import datetime, timezone

from bb import subjects

NOW = datetime(2027, 1, 14, 12, tzinfo=timezone.utc)


def ev(place="Denver, CO", var="snow_depth_new", start="2027-01-15T18:00:00Z", end="2027-01-18T05:00:00Z", **kw):
    return {"id": "E1", "place": {"kind": "point", "name": place}, "variable": var, "statistic": "total",
            "window": {"start_utc": start, "end_utc": end, "tz": "America/New_York"}, **kw}


def _case(root, cid, q):
    d = root / "cases" / cid
    d.mkdir(parents=True)
    (d / "question.json").write_text(json.dumps({"case": cid, "question": "?", **q}))


def test_other_words_and_a_later_ask_land_on_the_same_row(tmp_path):
    a = subjects.subject({"case": "a", "events": [ev()]}, tmp_path, {})
    b = subjects.subject({"case": "b", "events": [ev(start="2027-01-16T12:00:00Z")]}, tmp_path, {})
    assert a == {"id": "denver-snow-20270117", "title": "Denver snow · Fri 15 to Sun 17 Jan"} and b["id"] == a["id"]
    assert subjects.subject({"case": "c", "events": [ev(var="wind_gust")]}, tmp_path, {})["id"] != a["id"]


def test_a_night_is_named_for_its_evening_and_an_airport_by_its_town(tmp_path):
    e = ev("Raleigh-Durham airport (KRDU)", "air_temperature", "2027-01-16T00:00:00Z", "2027-01-16T18:00:00Z", statistic="min")
    assert subjects.subject({"events": [e]}, tmp_path, {})["title"] == "Raleigh-Durham cold · Fri 15 Jan"


def test_a_plan_groups_the_morning_briefings_with_his_own_questions(tmp_path):
    reg = {"tp-1": {"id": "tp-1", "type": "trip", "place": {"name": "Denver, CO"}, "start": "2027-01-15T18:00:00Z", "end": "2027-01-18T02:00:00Z", "tz": "America/New_York"},
           "fl-1": {"id": "fl-1", "type": "flight", "to": {"name": "Denver"}, "start": "2027-01-15T18:00:00Z", "end": "2027-01-15T22:00:00Z", "tz": "America/New_York"}}
    m = subjects.subject({"case": "morning-20270114", "plan_id": "tp-1", "events": [ev()]}, tmp_path, reg)
    assert m == {"id": "tp-1", "title": "Denver trip · Fri 15 to Sun 17 Jan"}
    assert subjects.subject({"plan_id": "fl-1", "events": [ev()]}, tmp_path, reg)["title"] == "Flight to Denver · Fri 15 Jan"
    assert subjects.subject({"plan_id": "gone", "events": [ev()]}, tmp_path, reg)["id"] == "denver-snow-20270117"


def test_an_update_stays_with_what_it_updates_and_a_loop_ends(tmp_path):
    _case(tmp_path, "one", {"events": [ev()]})
    _case(tmp_path, "two", {"events": [ev(var="ice_accretion")]})
    (tmp_path / "cases/two/follows.json").write_text(json.dumps({"case": "one"}))
    q = json.loads((tmp_path / "cases/two/question.json").read_text())
    assert subjects.subject(q, tmp_path, {})["id"] == "denver-snow-20270117"
    (tmp_path / "cases/one/follows.json").write_text(json.dumps({"case": "two"}))
    assert subjects.subject(q, tmp_path, {})


def test_the_hourly_card_lists_every_case_and_skips_an_odd_one(tmp_path):
    _case(tmp_path, "one", {"events": [ev()]})
    _case(tmp_path, "odd", {"events": [{"id": "E1"}]})
    _case(tmp_path, "kv", {"events": [ev("K-ville (Duke Chapel)")]})
    c = subjects.card(NOW, tmp_path)
    assert c["card_id"] == "ops/briefings/subjects"
    assert {k: v["title"] for k, v in c["payload"]["subjects"].items()} == {"one": "Denver snow · Fri 15 to Sun 17 Jan", "kv": "K-ville nights"}
    assert subjects.safe({"events": [{}]}, tmp_path) == {}
