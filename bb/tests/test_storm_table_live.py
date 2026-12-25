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


def test_ways_that_read_alike_are_told_apart_by_what_they_bring():
    q = lambda name, hour, rain, km=400, snow=0.0: {"name": name, "short": "Out to sea, " + name.split()[-1], "hour": hour, "km": km, "away": False, "here": {"rain": {"p50": rain}, "snow": {"p50": snow}}}
    a = [q("Out to sea, Tuesday evening", 132, 0.012), q("Out to sea, Tuesday night", 136, 0.0005)]
    T._tell_apart(a)
    assert [x["name"] for x in a] == ["Out to sea, Tuesday evening, with rain", "Out to sea, Tuesday night, mostly dry"] and [x["short"] for x in a] == ["With rain, evening", "Mostly dry, night"]
    b = [q("Out to sea, Tuesday evening", 132, 0.012, 300), q("Out to sea, Tuesday night", 136, 0.012, 600)]
    T._tell_apart(b)
    assert [x["name"].split(", ")[-1] for x in b] == ["190 miles off", "370 miles off"]
    c = [q("Out to sea, Monday evening", 108, 0.012), q("Out to sea, Tuesday night", 136, 0.012)]
    T._tell_apart(c)
    assert c[0]["name"] == "Out to sea, Monday evening"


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


def _two_ways(fams=("gefs", "geps")):
    """Twenty futures from each centre: twelve pass close on day 3, eight far out half a day later."""
    out = {}
    for i in range(20):
        far, h0 = (4.0, 78) if i >= 12 else (1.0, 66)
        out[f"gep{i:02d}"] = [[(h, 42.0 + (h - h0) * 0.12 - far * 0.7 + i * 0.01, -83.0 + (h - h0) * 0.12 + far, 98000.0) for h in range(h0 - 30, h0 + 31, 6)]]
    return {"lat": 42.0, "lon": -83.0, "gaps": [], "families": {f: {"init_utc": "2026-12-23T12:00:00Z", "members": out} for f in fams}}


def test_the_table_holds_every_run_once_and_adds_to_100():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 23, 18, tzinfo=timezone.utc)
    d = T.table(_two_ways(), now, "America/New_York", None, lambda x, y: True)
    assert sum(q["pct"] for q in d["ways"]) == 100 and [q["pct"] for q in d["ways"]] == [60, 40]
    assert len(d["runs"]) == 40 and sum(r["middle"] for r in d["runs"]) == 2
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
        return _two_ways(fams) if fams == ("gefs",) else {"families": {}, "gaps": [f"{fams[0]}: none"]}
    got = T.pull(42.0, -83.0, datetime(2026, 12, 23, 18, tzinfo=timezone.utc), puller=puller)
    assert [a[0] for a in asked] == ["gefs", "ecmwf", "geps"] and asked[1][1] >= 12 and asked[1][2] <= 140
    assert got["gaps"] == ["ecmwf: none", "geps: none"]


T12 = "2026-12-23T12:00:00Z"


def _served(monkeypatch, rain, snow=None, init=T12):
    """Open-Meteo's answers for one centre: `rain`, one value a time it is asked."""
    asked = []

    def windows(lat, lon, wins, thr, now, get, fams, var="snowfall"):
        if var == "snowfall":
            return {"s": {f: {"init_utc": init, "members": snow or {}} for f in fams}}, []
        asked.append(var)
        v = rain[min(len(asked), len(rain)) - 1]
        return {k: {f: {"init_utc": init, "members": {"_member01": v if k == "s" else v / 2}} for f in fams} for k, _, _ in wins}, []
    monkeypatch.setattr(T.snowfamilies, "windows", windows)
    monkeypatch.setattr(T, "gusts", lambda *a: ({"_member01": 20.0}, [(1, 2, {"_member01": 20.0})]))
    return asked


def _weather(agrees, fam="ecmwf", runs=T12):
    from datetime import datetime, timedelta, timezone
    t = datetime(2026, 12, 28, tzinfo=timezone.utc)
    return T.weather(42.0, -83.0, t, t + timedelta(hours=12), t, {fam: runs}, lambda u: b"", agrees)


def test_weather_from_another_run_is_left_out(monkeypatch):
    _served(monkeypatch, [0.02], init="2026-12-23T18:00:00Z")
    wx, gaps = _weather(lambda *a: True)
    assert not wx["rain"] and gaps[0] == "ecmwf rain: the 2026-12-23T18Z run, not the tracks' own" and not wx["stale"]


def test_rain_that_is_not_the_named_runs_is_asked_for_again(monkeypatch):
    """"""
    asked = _served(monkeypatch, [0.02, 0.04])
    wx, gaps = _weather(lambda fam, init, kind, blocks, *a: kind == "gust_max" or blocks[0][2]["_member01"] == 0.02)
    assert len(asked) == 2 and wx["rain"] == {("ecmwf", "_member01"): 0.04} and [s[("ecmwf", "_member01")] for s in wx["six"]] == [0.02, 0.02] and not wx["stale"] and not gaps


def test_when_it_stays_wrong_the_centres_own_files_are_read_and_the_storm_is_made_again(monkeypatch):
    from bb import stormfresh
    asked = _served(monkeypatch, [0.02], snow={"_member01": 0.0})
    monkeypatch.setattr(stormfresh, "own", lambda *a, **k: {"_member01": 0.04})
    wx, gaps = _weather(lambda fam, init, kind, *a: False)
    assert len(asked) == 3 and wx["rain"] == {("ecmwf", "_member01"): 0.04} and wx["six"] == [{}, {}] and wx["stale"] == ["ecmwf rain"]
    assert not wx["gust"] and any("own files" in g for g in gaps) and any(g.startswith("ecmwf gusts") for g in gaps)


def test_a_check_that_cannot_be_made_stops_nothing_but_is_said(monkeypatch):
    _served(monkeypatch, [0.02])
    wx, gaps = _weather(lambda *a: None)
    assert wx["rain"] and wx["gust"] and gaps == ["ecmwf rain: not compared with the centre's own files"]


def test_snow_that_holds_more_water_than_fell_is_another_runs(monkeypatch):
    _served(monkeypatch, [0.002], snow={"_member01": 0.2})
    wx, gaps = _weather(lambda *a: True)
    assert not wx["snow"] and wx["stale"] == ["ecmwf snow"] and gaps == ["ecmwf snow: Open-Meteo still gave an older run's"]


def test_the_check_compares_the_block_that_differs_most_and_gusts_on_each_side_of_the_change(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from bb import stormfresh as F
    t0, read = datetime(2026, 12, 24, 6, tzinfo=timezone.utc), []
    by = lambda k: {f"_member{i:02d}": k * i for i in range(1, 11)}                                      # noqa: E731
    block = lambda h, k: (t0 + timedelta(hours=h - 6), t0 + timedelta(hours=h), by(k))                   # noqa: E731
    true = {84: 1.0, 90: 2.0, 96: 1.0, 102: 3.0}

    def own(fam, init, kind, a, b, lat, lon, now, get, only, limit):
        h = int((b - t0).total_seconds() / 3600)
        read.append(h)
        return {k: by(true[h])[k] for k in only}
    monkeypatch.setattr(F, "own", own)
    say = lambda kind, **bad: F.agrees("ecmwf", t0, kind, [block(h, bad.get(f"h{h}", k)) for h, k in true.items()], 40.0, -74.0, t0)          # noqa: E731
    assert say("gust_max") is True and read == [90, 102]
    assert say("gust_max", h102=9.0) is False
    read.clear()
    assert say("precip_total") is True and read == [102]
    monkeypatch.setattr(F, "own", lambda *a: {})
    assert say("precip_total") is None
    assert [F.number(F.own_name(f, k)) for f in ("ecmwf", "gefs", "geps") for k in ("_control", "_member07")] == ["_control", "_member07"] * 3


def _storms(*passes, fams=("gefs", "geps"), last=None):
    """Every run of every centre brings a storm at each of these hours."""
    def track(h0, i):
        return [(h, 42.0 + (h - h0) * 0.12 + i * 0.01, -83.0 + (h - h0) * 0.12 + 1.0, 98000.0) for h in range(h0 - 24, h0 + 25, 6) if last is None or h <= last]
    return {"lat": 42.0, "lon": -83.0, "gaps": [], "families": {f: {"init_utc": "2026-12-23T12:00:00Z", "members": {f"gep{i:02d}": [track(h, i) for h in passes] for i in range(20)}} for f in fams}}


def test_every_storm_ahead_is_listed_and_a_far_one_has_no_odds():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    got = T.ahead(_storms(60, 108, 150), now)
    assert [abs((s["pass"] - now).total_seconds() / 3600 - h) <= 6 for s, h in zip(got, (60, 108, 150))] == [True] * 3 and [s["early"] for s in got] == [False, False, True]
    d = T.table(_storms(60, 108, 150), now, "America/New_York", None, storm=got[2])
    assert d["early"] and len(d["ways"]) == 1 and d["ways"][0]["name"] == "Around Tuesday, Dec 29"
    assert [len(T.ahead(_storms(60, 108, 150), now + timedelta(hours=h))) for h in (70, 120, 160)] == [2, 1, 0]
    assert T.ahead(_storms(60, 186), now)[-1]["pass"] < now + timedelta(hours=160)
    assert T.coming(_storms(150), now) is None, "the next storm with odds: none yet"


def test_a_centre_whose_run_stops_too_soon_has_no_say():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    p = _storms(60, 120, fams=("gefs", "geps"))
    p["families"]["geps"] = _storms(60, 120, last=126)["families"]["gefs"]
    a, b = T.ahead(p, now)
    assert set(a["fams"]) == {"gefs", "geps"} and set(b["fams"]) == {"gefs"}
    assert [r["model"] for r in T.table(p, now, "America/New_York", None, storm=b)["model_runs"]] == ["gefs"]


def test_the_other_centres_are_read_from_the_first_storm_to_the_last():
    from datetime import datetime, timezone
    now, asked = datetime(2026, 12, 23, 12, tzinfo=timezone.utc), []

    def puller(lat, lon, now, first_h=0, last_h=999, get=None, fams=(), log=None, inits=None):
        asked.append((fams[0], first_h, last_h))
        return _storms(60, 120) if fams[0] == "gefs" else {"families": {}, "gaps": []}
    T.pull(42.0, -83.0, now, puller=puller, inits={f: now for f in ("gefs", "ecmwf", "geps")})
    assert asked == [("gefs", 0, 999), ("ecmwf", 12, 162), ("geps", 12, 162)]
