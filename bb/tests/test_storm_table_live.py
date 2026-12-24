"""V7 the live Storm Table: finding the next storm, reading the other centres around it, and the words."""

from bb import stormtable as T


def test_when_uses_the_places_own_clock_and_the_night_before():
    from datetime import datetime, timezone
    u = lambda *a: datetime(*a, tzinfo=timezone.utc)
    assert T.when(u(2026, 12, 29, 0), "America/New_York") == "Monday evening"
    assert T.when(u(2026, 12, 29, 7), "America/New_York") == "Monday night"          # 2 am Tuesday
    assert T.when(u(2026, 12, 28, 12), "America/New_York") == "Monday morning"
    assert T.when(u(2026, 12, 29, 0), "America/Los_Angeles") == "Monday afternoon"


def test_toward_is_a_compass_point():
    assert [T.toward(*p) for p in ((0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1))] == list(T.POINTS)


def test_a_way_is_named_by_distance_and_time():
    from datetime import datetime, timezone
    t0 = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    n = lambda km, sea=True, **k: T.name({"km": km, "hour": 132, "toward": "southeast"} | k, t0, "America/New_York", sea)
    assert n(40) == "Right over you, Monday evening"
    assert n(160) == "Close by, Monday evening"
    assert n(400) == "Out to sea, Monday evening"
    assert n(400, sea=False) == "Well to the southeast, Monday evening"
    assert n(0, away=True) == "Never comes near"
    b = lambda km, sea=True, **k: T.short({"km": km, "hour": 132, "toward": "southeast", "sea": sea} | k, t0, "America/New_York")
    assert [b(40), b(160), b(400), b(400, sea=False), b(0, away=True)] == \
        ["Over you, Mon evening", "Close, Mon evening", "Out to sea, Mon evening", "To the southeast, Mon evening", "Never near"]


def test_two_ways_never_share_a_name():
    ways = [{"name": "Close by, Monday evening", "km": k, "away": False} for k in (100, 200)] + [{"name": "Never comes near", "away": True}]
    T._tell_apart(ways)
    assert [q["name"] for q in ways] == ["Close by, Monday evening, 60 miles off", "Close by, Monday evening, 120 miles off", "Never comes near"]


def test_means_leads_with_what_the_middle_run_does():
    q = lambda r, s=0.0, share=0.0, g=0.0: {"rain": {"p50": r * T.IN}, "snow": {"p50": s * T.IN, "share": share}, "gust": {"p50": g * T.MPH}}
    assert T.means(q(2.08)) == "About 2 inches of rain"
    assert T.means(q(0.94, share=0.14, g=44)) == "About 1 inch of rain, 15% chance of an inch of snow, gusts near 45 mph"
    assert T.means(q(0.04)) == "Little or no rain"
    assert T.means(q(1.4, s=6.1, share=0.8)) == "About 6 inches of snow"
    assert T.means(q(2.6)) == "About 2½ inches of rain"
    assert T.means({}) == ""


def test_a_way_with_too_few_runs_read_says_nothing():
    w = {("gefs", f"gep{i:02d}"): 0.1 for i in range(10)}
    way = {"members": list(w), "share": 1.0}
    wx = lambda n: {"rain": {("gefs", f"_member{i:02d}"): 0.0254 for i in range(n)}, "snow": {}, "gust": {}}
    assert T.here(way, w, wx(4)) == {}
    assert T.here(way, w, wx(6))["rain"]["share"] == 1.0


def test_member_names_match_open_meteos():
    assert T.same("gefs", "gec00") == ("gefs", "_control") and T.same("ecmwf", "pf07") == ("ecmwf", "_member07")


def _two_ways():
    """Twenty American futures: twelve pass close on day 3, eight far out half a day later."""
    out = {}
    for i in range(20):
        far, h0 = (4.0, 78) if i >= 12 else (1.0, 66)
        out[f"gep{i:02d}"] = [[(h, 40.0 + (h - h0) * 0.12 - far * 0.7 + i * 0.01, -83.0 + (h - h0) * 0.12 + far, 98000.0) for h in range(h0 - 30, h0 + 31, 6)]]
    return {"lat": 40.0, "lon": -83.0, "gaps": [], "families": {"gefs": {"init_utc": "2026-12-23T12:00:00Z", "members": out}}}


def test_the_table_holds_every_run_once_and_adds_to_100():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 23, 18, tzinfo=timezone.utc)
    d = T.table(_two_ways(), now, "America/New_York", None, lambda x, y: True)
    assert sum(q["pct"] for q in d["ways"]) == 100 and [q["pct"] for q in d["ways"]] == [60, 40]
    assert len(d["runs"]) == 20 and sum(r["middle"] for r in d["runs"]) == 2
    assert d["ways"][0]["km"] < d["ways"][1]["km"] and all(q["toward"] in ("east", "southeast") for q in d["ways"])
    assert len({q["name"] for q in d["ways"]}) == 2 and all(q["means"] == "" for q in d["ways"])


def test_a_storm_that_has_passed_is_not_the_next_one():
    from datetime import datetime, timezone
    assert T.coming(_two_ways(), datetime(2026, 12, 27, 12, tzinfo=timezone.utc)) is None


def test_the_other_centres_are_read_around_the_storm_only():
    from datetime import datetime, timezone
    asked = []

    def puller(lat, lon, now, first_h=0, last_h=999, get=None, fams=(), log=None, inits=None):
        asked.append((fams[0], first_h, last_h))
        return _two_ways() if fams == ("gefs",) else {"families": {}, "gaps": [f"{fams[0]}: none"]}
    got = T.pull(40.0, -83.0, datetime(2026, 12, 23, 18, tzinfo=timezone.utc), puller=puller)
    assert [a[0] for a in asked] == ["gefs", "ecmwf", "geps"] and asked[1][1] >= 12 and asked[1][2] <= 140
    assert got["gaps"] == ["ecmwf: none", "geps: none"]


def test_weather_from_another_run_is_left_out(monkeypatch):
    from datetime import datetime, timezone
    t = datetime(2026, 12, 28, tzinfo=timezone.utc)
    entry = lambda init: {"init_utc": init, "members": {"_member01": 0.02}}
    monkeypatch.setattr(T.snowfamilies, "windows", lambda *a, **k: ({"s": {"gefs": entry("2026-12-23T18:00:00Z"), "geps": entry("2026-12-23T12:00:00Z")}}, []))
    monkeypatch.setattr(T, "gusts", lambda *a: {})
    wx, gaps = T.weather(40.0, -83.0, t, t, t, {"gefs": "2026-12-23T12:00:00Z", "geps": "2026-12-23T12:00:00Z"})
    assert set(wx["rain"]) == {("geps", "_member01")} and any(g.startswith("gefs rain") for g in gaps)
