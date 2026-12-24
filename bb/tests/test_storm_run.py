"""V7 the scheduled Storm Table: a run is read once, parts go before the card, and nothing is left behind."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import cards, stormrun as R, stormtrack

NOW = datetime(2027, 1, 10, 3, tzinfo=timezone.utc)
T0 = NOW - timedelta(hours=9)


def _track(km_e, at, hours=(24, 144)):
    """A storm moving north, `km_e` km east of the place at hour `at`."""
    out = []
    for h in range(hours[0], hours[1] + 1, 6):
        la = 40.0 + (h - at) * 0.35
        out.append((h, round(la, 2), round(-75.0 + km_e / 85.0, 2), 98500.0))
    return out


@pytest.fixture
def world(tmp_path):
    asked = []
    state = {"storm": True, "missing": set()}

    def puller(lat, lon, now, first_h=0, last_h=999, get=None, fams=(), inits=None, log=None):
        out = {"lat": lat, "lon": lon, "families": {}, "gaps": []}
        for f in fams:
            asked.append(f)
            if f in state["missing"]:
                out["gaps"].append(f"{f}: none")
                continue
            m = {"gefs": "gep", "ecmwf": "pf", "geps": "gep"}[f]
            ts = {f"{m}{i:02d}": [_track((100 if i % 2 else 600) + 2 * i, 72 if i % 2 else 84)] if state["storm"] else [] for i in range(1, 31)}
            out["families"][f] = {"init_utc": cards.utc_text((inits or {}).get(f, T0)), "members": ts}
        return out

    def wx(lat, lon, a, b, now, runs, get=None):
        v = {(f, f"_member{i:02d}"): 0.02 for f in runs for i in range(1, 31)}
        return {"rain": v, "snow": {}, "gust": {}, "six": []}, []

    def bake(run, now=NOW, inits=None, where=None):
        res = R.bake(run, now, tmp_path, puller=puller, inits=inits or {f: T0 for f in ("gefs", "ecmwf", "geps")}, weather=wx,
                     where=where or (lambda n, r: {"name": "Here", "lat": 40.0, "lon": -75.0, "tz": "America/New_York"}),
                     fields=lambda t: {"steps": [], "ways": [], "gaps": []}, maps=lambda la, lo: {"lat": la}, sea=lambda x, y: True)
        return res

    bake.asked, bake.state, bake.root = asked, state, tmp_path
    return bake


def _done(world, res, **wrote):
    return R.record(res, {"parts": "written", "cards": "written", "deletes": "written"} | wrote, world.root)


def test_a_first_run_writes_the_map_the_parts_and_a_card_that_names_them(world):
    res = world("w1")
    ids = [d["doc_id"] for d in res["docs"]]
    assert ids[0] == "storm-4000n7500w" and ids[1].startswith("storm-4000n7500w~202701100300~0")
    card = json.loads(open(res["batch"]).read())["writes"][0]["data"]
    assert card["card_id"] == "now/storm/4000n7500w" and [p["id"] for p in card["payload"]["index"]["parts"]] == ids[1:]
    assert len(card["payload"]["ways"]) >= 2 and sum(w["pct"] for w in card["payload"]["ways"]) == 100 and res["deletes"] is None
    for d in res["docs"]:                                # inside the folder the write rule allows
        assert str(world.root / "out" / "column") in d["file"]


def test_the_same_runs_are_read_once_and_only_a_new_one_is_fetched(world):
    _done(world, world("w1"))
    world.asked.clear()
    assert world("w2", NOW + timedelta(hours=1))["result"] == "nothing due" and world.asked == []
    res = world("w3", NOW + timedelta(hours=2), {"gefs": T0, "ecmwf": T0 + timedelta(hours=12), "geps": T0})
    assert world.asked == ["ecmwf"]
    assert res["docs"] and not any("~" not in d["doc_id"] for d in res["docs"]), "the map is written once, ever"
    assert res["delete_ids"] == ["storm-4000n7500w~202701100300~0"]


def test_parts_of_a_failed_write_are_cleared_by_the_next(world):
    _done(world, world("w1"))
    _done(world, world("w2", NOW + timedelta(hours=1), {"gefs": T0 + timedelta(hours=6), "ecmwf": T0, "geps": T0}), parts="failed", cards="failed", deletes="failed")
    res = world("w3", NOW + timedelta(hours=2), {"gefs": T0 + timedelta(hours=6), "ecmwf": T0, "geps": T0})
    assert res["delete_ids"] == ["storm-4000n7500w~202701100300~0", "storm-4000n7500w~202701100400~0"]
    _done(world, res)
    assert R.leftover(R.records(world.root)) == ["storm-4000n7500w~202701100500~0"]


def test_a_centre_that_did_not_arrive_is_asked_for_once_more(world):
    world.state["missing"] = {"geps"}
    _done(world, world("w1"))
    world.asked.clear()
    _done(world, world("w2", NOW + timedelta(hours=1)))
    assert world.asked == ["geps"]
    assert world("w3", NOW + timedelta(hours=2))["result"] == "nothing due"


def test_a_storm_that_has_gone_is_taken_down_and_a_calm_place_writes_nothing(world):
    world.state["storm"] = False
    res = world("w0")
    assert res["result"] == "no storm in reach" and not res["docs"] and res["batch"] is None
    _done(world, res)
    world.asked.clear()
    assert world("w0b", NOW + timedelta(hours=1))["result"] == "nothing due" and world.asked == []
    world.state["storm"] = True
    later = {f: T0 + timedelta(hours=6) for f in ("gefs", "ecmwf", "geps")}
    _done(world, world("w1", NOW + timedelta(hours=6), later))
    world.state["storm"] = False
    gone = {f: T0 + timedelta(hours=12) for f in later}
    res = world("w2", NOW + timedelta(hours=12), gone)
    assert json.loads(open(res["batch"]).read())["writes"][0]["data"]["payload"]["none"] is True
    assert not res["docs"] and res["delete_ids"]


def test_in_the_air_the_last_table_stays_and_a_step_away_is_the_same_place(world):
    _done(world, world("w1"))
    assert world("w2", NOW + timedelta(hours=1), where=lambda n, r: None)["result"] == "in the air"
    near = lambda n, r: {"name": "Here", "lat": 40.03, "lon": -75.0, "tz": "America/New_York"}
    assert world("w3", NOW + timedelta(hours=1), where=near)["result"] == "nothing due"
    far = lambda n, r: {"name": "There", "lat": 36.0, "lon": -79.0, "tz": "America/New_York"}
    res = world("w4", NOW + timedelta(hours=1), where=far)
    assert res["docs"][0]["doc_id"] == "storm-3600n7900w" and res["delete_ids"] == ["storm-4000n7500w~202701100300~0"]
