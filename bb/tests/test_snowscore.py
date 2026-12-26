"""bb.snowscore: the locked rules of the snow trial, as code. Offline."""
import json
from datetime import date, timedelta

import pytest

from bb import config, snowscore as S

EARLY, LOOK = date(2027, 2, 1), date(2027, 4, 14)


def test_the_locked_file_and_the_code_say_the_same():
    rules = (config.ROOT / "ops/prereg/snow-forecasters.md").read_text()
    for words in ("within 500 km", "lasts at most 3 days", "60 storms or more", "on 14 April", "On 1 March, with 30 or more storms".replace("On", "on"), "fewer than 20 hourly reports",
                  "0.25 in or more of water falling as snow alone at 31 F or colder", "under half an inch"):
        assert words in rules
    assert (S.LINK_KM, S.MOST_DAYS, S.STORMS, S.HARM_STORMS, S.HOURS, S.FLAG_WATER, S.FLAG_F, S.FLAG_TOTAL) == (500, 3, 60, 30, 20, .25, 31, .5)


@pytest.mark.parametrize("v,want", [("1.0", 1.0), ("0.9", 0.9), ("T", 0.0), ("M", None), ("3.0A", None), ("S", None), ("0.0", 0.0), ("", None)])
def test_a_total_as_the_record_writes_it(v, want):
    assert S.total(v) == want


def test_snowfall_is_read_by_airport_and_day():
    body = json.dumps({"data": [{"meta": {"sids": ["14739 1", "KBOS 5"]}, "data": [["2.1"], ["M"]]}]}).encode()
    assert S.snowfall(date(2027, 1, 6), date(2027, 1, 7), lambda u, b: body) == {("BOS", "2027-01-06"): "2.1", ("BOS", "2027-01-07"): "M"}


def rep(t, wx="", f="30.0", p="0.00", st="BOS", rmk="AO2"):
    return {"station": st, "valid": t, "tmpf": f, "p01i": p, "metar": f"K{st} 060454Z 03010KT 2SM {wx} OVC010 M01/M03 A2990 RMK {rmk}"}


def test_ice_is_what_the_report_names_not_its_remarks():
    d = S.by_day([rep("2027-01-06 12:54", "-FZRA BR"), rep("2027-01-07 12:54", "-SN", rmk="AO2 PLB05E10"), rep("2027-01-08 12:54", "-SNPL"), rep("2027-01-09 12:54", "-FZDZ"), rep("2027-01-10 12:54", "FZFG")])
    assert [d["BOS", f"2027-01-{k:02d}"]["ice"] for k in (6, 7, 8, 9, 10)] == [True, False, True, True, False]


def test_a_day_is_local_standard_time():
    d = S.by_day([rep("2027-01-07 04:54", "PL"), rep("2027-01-07 05:00", "SN")])
    assert d["BOS", "2027-01-06"]["ice"] and not d["BOS", "2027-01-07"]["ice"]


def test_a_day_with_few_reports_is_dropped_unless_it_has_ice():
    assert S.iced({"hours": 19, "ice": False}) is None and S.iced({"hours": 19, "ice": True}) is True and S.iced({"hours": 20, "ice": False}) is False and S.iced(None) is None


def test_water_as_snow_alone_in_the_cold_counts_towards_a_doubtful_total():
    d = S.by_day([rep("2027-01-06 12:54", "SN", "28.0", "0.20"), rep("2027-01-06 13:54", "-SN BLSN", "31.0", "0.10"), rep("2027-01-06 14:54", "RASN", "31.0", "0.30"),
                  rep("2027-01-06 15:54", "SN", "33.0", "0.30"), rep("2027-01-06 16:20", "PL", "30.0", "0.10"), rep("2027-01-06 16:54", "SN", "30.0", "0.20")])
    assert d["BOS", "2027-01-06"]["cold_snow"] == pytest.approx(0.30)


def test_storms_chain_by_distance_and_day_and_last_three_days_at_most():
    g = S.storms([("BOS", "2027-01-06"), ("PHL", "2027-01-06"), ("PIT", "2027-01-07"), ("SEA", "2027-01-06"), ("BOS", "2027-01-09")])
    assert g["BOS", "2027-01-06"] == g["PHL", "2027-01-06"] == g["PIT", "2027-01-07"]
    assert len({g["BOS", "2027-01-06"], g["SEA", "2027-01-06"], g["BOS", "2027-01-09"]}) == 3
    long = S.storms([("BUF", f"2027-01-{k:02d}") for k in range(6, 13)])
    assert sorted(list(long.values()).count(s) for s in set(long.values())) == [1, 3, 3]


def test_the_grouping_never_depends_on_the_order_given():
    days = [(a, f"2027-01-{k:02d}") for a in ("BOS", "BUF", "CLE", "IND", "STL", "OKC") for k in range(6, 12)]
    same = lambda g: {frozenset(k for k in g if g[k] == s) for s in g.values()}  # noqa: E731
    assert same(S.storms(days)) == same(S.storms(days[::-1]))


def morning(k, code=0.5, words=0.8, **more):
    d, t = date(2027, 1, 5) + timedelta(days=4 * k), date(2027, 1, 6) + timedelta(days=4 * k)
    r = {"place": "BOS", "date": str(t), "ahead": 1, "start": code, "doubt": True, "ice_doubt": False, "ice_start": 0.0, "blend": 0.4, "ice_blend": None, "center": 0.6}
    q = {"id": "S1", "kind": "snow", "place": "BOS", "date": str(t), "ahead": 1, "start": code}
    a = {"words": {"answers": {"S1": {"chance": words}}}, "pictures": {"answers": {"S1": {"chance": words}}}} | more
    return {"day": str(d), "start": {"rows": [r]}, "questions": [q], "answers": a}, ("BOS", str(t))


def test_a_better_claude_passes_only_on_the_day_and_with_sixty_storms():
    M, days = zip(*[morning(k) for k in range(60)])
    snow = dict.fromkeys(days, "4.0")
    assert S.score(M, snow, {}, EARLY)["verdict"] == "Too early to say."
    r = S.score(M, snow, {}, LOOK)
    assert r["storms"] == 60 and r["main"]["better"] == pytest.approx(1 - .04 / .25) and r["verdict"].startswith("Claude keeps")
    assert r["keep_pictures"] is False                    # no better than the version without
    assert S.score(M[:59], snow, {}, LOOK)["verdict"].startswith("No verdict: 59")
    assert "Claude without the largest storm" in S.text(r, LOOK)


def test_a_worse_claude_stops_on_the_first_of_march_and_a_tie_fails():
    M, days = zip(*[morning(k) for k in range(60)])
    none = dict.fromkeys(days, "0.0")
    assert S.score(M[:30], none, {}, date(2027, 3, 1))["verdict"].startswith("STOP")
    assert S.score(M[:29], none, {}, date(2027, 3, 1))["verdict"] == "Too early to say."
    M, days = zip(*[morning(k, words=0.5) for k in range(60)])
    assert S.score(M, dict.fromkeys(days, "4.0"), {}, LOOK)["verdict"].startswith("Claude stops")


def test_missing_totals_are_dropped_and_an_airport_with_many_is_named():
    M, days = zip(*[morning(k) for k in range(10)])
    snow = dict.fromkeys(days, "4.0")
    snow[days[0]] = "M"
    assert S.score(M, snow, {}, EARLY)["gaps"] == []                 # one in ten is not more than one in ten
    snow[days[1]] = "2.0A"
    r = S.score(M, snow, {}, EARLY)
    assert r["gaps"] == ["BOS"] and r["days"] == 8 == r["storms"]


def test_a_morning_without_the_first_forecaster_is_lost_for_everyone():
    M, days = zip(*[morning(0), morning(1, words=0.8)])
    M[0]["answers"]["words"] = {"lost": ["no hand-back"]}
    r = S.score(M, dict.fromkeys(days, "4.0"), {}, EARLY)
    assert r["days"] == 1 and r["lost"] == [str(date(2027, 1, 5))]


def test_practice_is_never_read():
    asked = []
    assert S.mornings(read=lambda f: {}, names=lambda under: asked.append(under) or []) == [] and asked == ["mornings/"]
