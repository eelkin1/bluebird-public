"""How often the daily watch cries wolf, and what it misses (step 4 P1 segment 7)."""

import json
from datetime import datetime, timezone

from bb import config, ledger, outcomes, watchrate


def _push(root, case, group, sent, **kw):
    d = root / "alerts"
    d.mkdir(exist_ok=True)
    (d / f"sw-heads-up-{case}-{sent[:10]}.json").write_text(json.dumps(
        {"kind": "sw_heads_up", "case": case, "group": group, "sent_utc": sent, "status": "sent", "mode": "on", "p": 0.6} | kw))


def _card(case, place, group, first, last, made):
    return {"kind": "prediction", "issuer": "watch_card", "event": f"card:{case}", "made_utc": made, "status": "ok", "p_raw": 0.6,
            "frame": {"type": "screen_span", "place": place, "group": group, "first": first, "last": last}}


def _seen(place, day, group, lead=1):
    return {"kind": "prediction", "issuer": "watch_screen", "event": f"watch:{place}:{day}:{group}", "made_utc": "2026-12-01T12:00:00Z",
            "status": "ok", "p_raw": 0.1, "lead_days": lead, "frame": {"type": "screen_day", "place": place, "group": group, "date": day}}


def _truth(event, hit, status="verified"):
    return {"kind": "outcome_event", "event": event, "status": status, "hit": hit, "value": None}


def _root(tmp_path, lines):
    ledger.append(lines, "m20261220T120000Z", datetime(2026, 12, 20, tzinfo=timezone.utc), root=tmp_path / "ledger")
    return tmp_path


def test_false_alarms_count_each_weather_once_and_leave_open_ones_out(tmp_path):
    root = _root(tmp_path, [_card("a", "kbos", "wind", "2026-12-10", "2026-12-10", "2026-12-08T12:00:00Z"),
                            _truth("card:a", False), _truth("card:b", True), _truth("card:d", None, "unverified")])
    for c in "abcd":
        _push(root, c, "wind", "2026-12-08T12:15:00Z")
    _push(root, "a", "wind", "2026-12-09T12:15:00Z")              # the same weather again
    _push(root, "e", "wind", "2026-12-08T12:15:00Z", status="failed")
    r = watchrate.live(root)
    assert (r["heads_ups"], r["over"], r["came"], r["false_alarms"], r["open"], r["unknown"]) == (4, 2, 1, 1, 1, 1)
    assert r["list"][0]["name"] == "Boston"


def test_a_miss_is_weather_no_card_named_by_that_morning(tmp_path):
    root = _root(tmp_path, [
        _card("s", "kbos", "snow", "2026-12-10", "2026-12-11", "2026-12-08T12:00:00Z"),
        _card("w", "kbos", "wind", "2026-12-12", "2026-12-12", "2026-12-13T12:00:00Z"),        # named only afterwards
        *[_seen("kbos", d, g) for d, g in (("2026-12-11", "snow"), ("2026-12-11", "snow_major"), ("2026-12-12", "wind"), ("2026-12-13", "rain"))],
        _seen("kbos", "2026-12-14", "cold", lead=0),
        _card("r", "kbos", "rain", "2026-12-15", "2026-12-15", "2026-12-15T12:00:00Z"), _seen("kbos", "2026-12-15", "rain"),
        _truth("watch:kbos:2026-12-15:rain", True),              # named only that morning: neither a warning nor a miss
        _truth("watch:kbos:2026-12-11:snow", True), _truth("watch:kbos:2026-12-11:snow_major", True),
        _truth("watch:kbos:2026-12-12:wind", True), _truth("watch:kbos:2026-12-13:rain", False),
        _truth("watch:kbos:2026-12-14:cold", True)])              # first looked at that very morning: not the watch's miss
    r = watchrate.live(root)
    assert (r["days_checked"], r["days_with_weather"], r["caught"], r["same_morning"]) == (4, 3, 1, 1)
    assert r["missed"] == [{"place": "kbos", "name": "Boston", "group": "wind", "day": "2026-12-12"}]


def test_the_two_past_winters_are_the_replays_own_counts():
    got = {a["name"]: a for a in watchrate.archive(config.ROOT)}
    s = json.loads((config.ROOT / "data/tripwire/score.json").read_text())["chosen"]["by_place"]
    assert got["Durham"]["false_alarms"] == s["krdu"]["headups"] - s["krdu"]["headups_with_event"]
    assert (got["Boston"]["caught"], got["Boston"]["days_with_weather"]) == (s["kbos"]["caught"], s["kbos"]["events"])


def test_an_old_trip_line_without_its_point_is_checked_at_the_trips_place(tmp_path, monkeypatch):
    ledger.append([{**_seen("tp-x", "2026-12-11", "snow")}], "m20261209T120000Z", datetime(2026, 12, 9, tzinfo=timezone.utc), root=tmp_path)
    monkeypatch.setattr(outcomes, "_plan_places", lambda notes: {"tp-x": {"name": "Somewhere", "lat": 39.19, "lon": -106.82}})
    asked = []
    monkeypatch.setattr(outcomes, "decide_at", lambda f, now, get: asked.append(f["at"]) or {"status": "verified", "hit": True, "value": 0.05})
    got, notes = outcomes.run(datetime(2026, 12, 20, tzinfo=timezone.utc), tmp_path / "none", tmp_path, get=lambda *a: b"")
    assert asked == [{"name": "Somewhere", "lat": 39.19, "lon": -106.82}]
    assert got[0]["event"] == "watch:tp-x:2026-12-11:snow" and not notes


def test_one_storm_over_his_town_and_the_airport_near_it_is_one_day(tmp_path):
    """"""
    home, plan = {"name": "Home town", "lat": 42.36, "lon": -71.06}, {"name": "Exampleton", "lat": 42.20, "lon": -70.95}

    def at(ln, pt):
        return ln | {"frame": ln["frame"] | {"at": pt}}
    lines = [_seen("kbos", "2030-03-12", "wind") | {"on_screen": False}, _seen("kbos", "2030-03-08", "wind"),
             *[at(_seen("home-town", d, "wind"), home) for d in ("2030-03-08", "2030-03-12", "2030-03-14")], at(_seen("p-x", "2030-03-12", "wind"), plan),
             at(_card("h", "home-town", "wind", "2030-03-12", "2030-03-12", "2030-03-10T12:00:00Z"), home),
             _card("k", "kbos", "wind", "2030-03-08", "2030-03-08", "2030-03-03T12:00:00Z"),
             *[_truth(f"watch:{p}:{d}:wind", True) for p, d in (("kbos", "2030-03-08"), ("home-town", "2030-03-08"), ("kbos", "2030-03-12"),
                                                                ("home-town", "2030-03-12"), ("p-x", "2030-03-12"), ("home-town", "2030-03-14"))]]
    r = watchrate.live(_root(tmp_path, lines))
    assert (r["days_with_weather"], r["caught"], [m["day"] for m in r["missed"]]) == (3, 2, ["2030-03-14"])


def test_a_storm_only_the_unseen_airport_had_is_not_a_miss(tmp_path):
    r = watchrate.live(_root(tmp_path, [_seen("kbos", "2030-03-12", "wind") | {"on_screen": False}, _truth("watch:kbos:2030-03-12:wind", True)]))
    assert (r["days_checked"], r["missed"]) == (0, [])
