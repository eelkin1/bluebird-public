"""Every trip ends with its receipt (bb.tripreceipt; step 4 P1)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import config, receipt, tripreceipt as tr

UTC = timezone.utc
PLAN = {"id": "tp-20380116-4236n7101w", "type": "trip", "status": "active", "start": "2038-01-16T23:00:00Z", "end": "2038-01-18T20:00:00Z",
        "tz": "America/New_York", "place": {"name": "Boston, MA", "lat": 42.36, "lon": -71.01, "code": None}}
NOW = datetime(2038, 1, 19, 18, tzinfo=UTC)


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "config").symlink_to(config.ROOT / "config")
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans/registry.jsonl").write_text(json.dumps(PLAN) + "\n")
    return tmp_path


def record(root, at, snow, rain):
    """One watch record: the stay's snow chance and rain on the 17th."""
    d = {"at_utc": at, "places": [{"id": PLAN["id"], "plan_id": PLAN["id"], "lat": 42.36, "lon": -71.01}],
         "trip_days": [{"plan_id": PLAN["id"], "place": PLAN["id"], "date": "stay", "basis": "ensembles", "snow_lo": snow}],
         "wires": [{"place": PLAN["id"], "group": "rain", "date": "2038-01-17", "p": rain, "line": 0.3, "source": "x"}]}
    p = root / "watch/refresh" / f"w{at.replace('-', '').replace(':', '')}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d))


def results(monkeypatch, **by_group):
    monkeypatch.setattr(tr, "happened", lambda plan, g, now, get, day=None: by_group.get(g))


def hap(hit, value):
    return {"hit": hit, "value": value, "source": "x", "why": None if hit is not None else "no report"}


def grid(at, snow_m):
    return [{"source": "nws_grid", "recorded_utc": at, "place": {"lat": 42.36, "lon": -71.01},
             "series": {"snowfall_m": [["2038-01-16T18:00:00Z", 60.0, snow_m]]}}]


def test_the_last_number_before_the_trip_counts(root):
    record(root, "2038-01-15T12:00:00Z", 0.2, 0.1)
    record(root, "2038-01-16T22:00:00Z", 0.8, 0.1)
    record(root, "2038-01-17T12:00:00Z", 1.0, 0.1)
    assert tr.said(PLAN, root) == {"at_utc": "2038-01-16T22:00:00Z", "late": False, "p": {"snow": 0.8, "rain": 0.1},
                                  "at": dict.fromkeys(("snow", "rain"), "2038-01-16T22:00:00Z"), "one_day": ["rain"], "days": {"rain": {"2038-01-17": 0.1}}}


def test_a_trip_added_after_it_began_uses_its_first_number(root):
    record(root, "2038-01-17T03:00:00Z", 0.6, 0.1)
    record(root, "2038-01-17T04:00:00Z", 0.9, 0.1)
    s = tr.said(PLAN, root)
    assert s["late"] and s["p"]["snow"] == 0.6


def test_a_miss_is_said_plainly_and_pushed(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.8, 0.1)
    results(monkeypatch, snow=hap(False, 0.0), rain=hap(False, 0.0))
    r = tr.build(PLAN, NOW, root, saved=grid("2038-01-16T21:00:00Z", 0.0))
    assert r["complete"] and r["rows"][0]["against_official"] == "they_won"
    assert r["lines"][1] == ("An inch or more of snow: Bluebird said 80%. It got no snow. The Weather Service said no snow. "
                             "The official forecast was right and Bluebird wasn't.")
    assert r["push"].startswith("Boston trip, how we did: we said 80% for an inch or more of snow; it got no snow.") and len(r["push"]) <= 178
    assert len(r["rows"]) == 1                      # 10% rain that didn't come isn't worth a line


def test_rain_that_came_anyway_is_on_the_receipt(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.05, 0.1)
    results(monkeypatch, snow=hap(False, 0.0), rain=hap(True, 0.04))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert [x["group"] for x in r["rows"]] == ["rain"] and r["rows"][0]["measured"] == "1.6 in of rain"
    r = tr.build(PLAN | {"want": {"what": "snow", "prefer": "yes", "groups": ["snow"]}}, NOW, root, saved=[])
    assert [x["group"] for x in r["rows"]] == ["snow", "rain"]


def test_a_day_s_chance_is_graded_on_that_day(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.0, 0.6)
    p = root / "watch/refresh/w20380116T220000Z.json"
    d = json.loads(p.read_text())
    d["wires"] += [d["wires"][0] | {"date": "2038-01-16", "p": 0.05}, d["wires"][0] | {"date": "2038-01-18", "p": 0.1}]
    p.write_text(json.dumps(d))
    monkeypatch.setattr("bb.wants.want_for", lambda plan, now: None)
    monkeypatch.setattr(tr, "happened", lambda plan, g, now, get, day=None: hap(False, 0.0) if g == "snow" else hap(day.day == 18, 0.04 if day.day == 18 else 0.0))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert [(x["what"][-13:], x["pct"], x["happened"]) for x in r["rows"]] == [("on Sun 17 Jan", 60, False), ("on Mon 18 Jan", 10, True)]
    assert "likeliest" not in " ".join(r["lines"])


def test_every_confident_day_shows_even_when_all_were_false_alarms(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.0, 0.9)
    p = root / "watch/refresh/w20380116T220000Z.json"
    d = json.loads(p.read_text())
    d["wires"] += [d["wires"][0] | {"date": "2038-01-16", "p": 0.4}, d["wires"][0] | {"date": "2038-01-18", "p": 0.8}]
    p.write_text(json.dumps(d))
    results(monkeypatch, snow=hap(False, 0.0), rain=hap(False, 0.0))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert [x["pct"] for x in r["rows"] if x["group"] == "rain"] == [90, 80]


def test_waits_for_a_late_report_then_gives_up(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.8, 0.1)
    results(monkeypatch, rain=hap(False, 0.0))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert not r or (not r["complete"] and r["push"] is None)
    r = tr.build(PLAN, NOW + timedelta(days=6), root, saved=[])
    assert r["complete"] and "isn't known" in r["lines"][1] and r["push"] is None


def test_snow_window_holds_the_whole_trip_in_the_station_s_own_days():
    a, b = tr.snow_window(PLAN, 24)
    assert (a, b) == (datetime(2038, 1, 16, 5, tzinfo=UTC), datetime(2038, 1, 19, 5, tzinfo=UTC))
    a, b = tr.snow_window(PLAN, 7)                  # a volunteer who reads at 7 am
    assert (a, b) == (datetime(2038, 1, 16, 12, tzinfo=UTC), datetime(2038, 1, 19, 12, tzinfo=UTC))


def test_written_once_complete_and_pushed_once(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.8, 0.1)
    results(monkeypatch, snow=hap(True, 0.03), rain=hap(False, 0.0))
    assert tr.update(NOW + timedelta(hours=1), root) == []          # not one of its hours
    assert tr.update(NOW, root) == [PLAN["id"]] and tr.update(NOW, root) == []
    assert receipt.card_part(PLAN["id"], root)["rows"][0]["pct"] == 80
    assert [p["plan"] for p in tr.pushable(set(), NOW, root)] == [PLAN["id"]]
    assert tr.pushable({PLAN["id"]}, NOW, root) == [] and tr.pushable(set(), NOW + timedelta(days=9), root) == []


def test_only_trips_that_are_over(root):
    assert tr.due(datetime(2038, 1, 18, 21, tzinfo=UTC), root) == []
    assert [p["id"] for p in tr.due(NOW, root)] == [PLAN["id"]]
    (root / "plans/registry.jsonl").write_text(json.dumps(PLAN | {"status": "ended"}) + "\n")       # the next morning's run marks it
    assert [p["id"] for p in tr.due(NOW, root)] == [PLAN["id"]]
    (root / "plans/registry.jsonl").write_text(json.dumps(PLAN | {"status": "removed"}) + "\n")
    assert tr.due(NOW, root) == []
    (root / "plans/registry.jsonl").write_text(json.dumps(PLAN | {"type": "flight"}) + "\n")
    assert tr.due(NOW, root) == []


def test_no_reports_is_never_called_a_quiet_trip(root, monkeypatch):
    record(root, "2038-01-16T22:00:00Z", 0.05, 0.1)
    monkeypatch.setattr("bb.wants.want_for", lambda plan, now: None)
    results(monkeypatch, snow=hap(None, None), rain=hap(None, None))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert r["complete"] and r["push"] is None and r["lines"][-1] == "No station nearby settled the rain or snow, so it isn't graded."
    results(monkeypatch, snow=hap(False, 0.0), rain=hap(None, None))
    assert tr.build(PLAN, NOW, root, saved=[])["push"] is None
    results(monkeypatch, snow=hap(False, 0.0), rain=hap(False, 0.0))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert "a quiet one" in r["push"] and r["lines"][-1] == "No rough weather was forecast and none was measured."


def test_the_stay_s_own_chance_is_used_even_when_a_newer_record_has_none(root):
    record(root, "2038-01-16T12:00:00Z", 0.79, 0.1)
    p = root / "watch/refresh/w20380116T220000Z.json"
    p.write_text(json.dumps({"at_utc": "2038-01-16T22:00:00Z", "places": [{"id": PLAN["id"], "plan_id": PLAN["id"], "lat": 42.36, "lon": -71.01}], "trip_days": [],
                             "wires": [{"place": PLAN["id"], "group": "snow", "date": "2038-01-17", "p": 0.48, "line": 0.3, "source": "x"}]}))
    s = tr.said(PLAN, root)
    assert s["at"]["snow"] == "2038-01-16T12:00:00Z" and s["p"]["snow"] == 0.79 and s["one_day"] == []


def one_day_record(root, at, snow, rain):
    """A record with no whole-stay chance: only days."""
    record(root, at, 0.0, rain)
    p = root / "watch/refresh" / f"w{at.replace('-', '').replace(':', '')}.json"
    d = json.loads(p.read_text())
    d["trip_days"] = []
    d["wires"].append({"place": PLAN["id"], "group": "snow", "date": "2038-01-17", "p": snow, "line": 0.3, "source": "x"})
    p.write_text(json.dumps(d))


def test_a_stay_number_from_after_the_start_never_replaces_one_from_before(root, monkeypatch):
    one_day_record(root, "2038-01-16T22:00:00Z", 0.7, 0.3)
    record(root, "2038-01-17T03:00:00Z", 0.05, 0.9)
    s = tr.said(PLAN, root)
    assert not s["late"] and s["p"] == {"snow": 0.7, "rain": 0.3} and s["one_day"] == ["snow", "rain"]
    results(monkeypatch, snow=hap(False, 0.0), rain=hap(False, 0.0))
    r = tr.build(PLAN, NOW, root, saved=[])
    assert r["lines"][1] == "An inch or more of snow: Bluebird said 70% on the likeliest day. It got no snow."
    assert "we said 70% on the likeliest day for an inch or more of snow" in r["push"]


def test_the_other_weather_comes_from_the_newest_record_before_the_start(root, monkeypatch):
    record(root, "2038-01-16T12:00:00Z", 0.79, 0.9)
    one_day_record(root, "2038-01-16T22:00:00Z", 0.4, 0.3)
    s = tr.said(PLAN, root)
    assert s["p"] == {"snow": 0.79, "rain": 0.3} and s["at_utc"] == s["at"]["rain"] == "2038-01-16T22:00:00Z"
    results(monkeypatch, snow=hap(True, 0.05), rain=hap(False, 0.0))
    lines = tr.build(PLAN, NOW, root, saved=[])["lines"]
    assert "Sat 16 Jan, 5:00 pm" in lines[0] and "said 80% (Sat 16 Jan, 7:00 am)." in lines[1]


def test_one_trip_s_trouble_never_holds_up_another(root, monkeypatch):
    other = PLAN | {"id": "tp-20380116-9999n9999w"}
    (root / "plans/registry.jsonl").write_text("".join(json.dumps(p) + "\n" for p in (other, PLAN)))
    record(root, "2038-01-16T22:00:00Z", 0.8, 0.1)
    results(monkeypatch, snow=hap(True, 0.03), rain=hap(False, 0.0))
    real = tr.build
    monkeypatch.setattr(tr, "build", lambda plan, *a: 1 / 0 if plan["id"] == other["id"] else real(plan, *a))
    assert tr.update(NOW, root) == [PLAN["id"]]


@pytest.mark.parametrize("total, inner, missing, want", [(0.03, 0.03, [], True), (0.03, 0.0, [], None), (0.01, 0.01, [], False), (0.03, 0.0, ["Wed"], None)])
def test_a_hand_made_receipt_s_row_says_what_its_text_says(root, total, inner, missing, want):
    rec = {"said": [{"made_utc": "2038-01-16T20:00:00Z", "items": [{"threshold_si": 0.0254, "pct": 80}]}], "lines": [], "complete": True,
           "total_snow_m": total, "inner_snow_m": inner, "missing": missing}
    assert tr.beside(rec, PLAN, root, saved=[])["rows"][0]["happened"] is want


def test_a_missed_snow_report_goes_to_the_next_nearest_station(monkeypatch):
    names = ["near", "next", "far"]
    monkeypatch.setattr("bb.watchspots.snow_station", lambda lat, lon, now, get, skip=(): next(({"id": n, "day_ends_h": 7} for n in names if n not in skip), None))
    said = {"near": None, "next": {"status": "verified", "hit": False, "value": 0.0, "source": "next"}, "far": None}
    monkeypatch.setattr(tr.outcomes, "decide", lambda ev, kind, now, get: said[ev["place"]["snow_station"]["id"]])
    assert tr.happened(PLAN, "snow", NOW, None) == {"hit": False, "value": 0.0, "source": "next", "why": None}
    said["next"] = None
    assert tr.happened(PLAN, "snow", NOW, None) is None             # nobody has it all yet: asked again later
    names.clear()
    assert tr.happened(PLAN, "snow", NOW, None)["why"] == "no snow station close enough"
