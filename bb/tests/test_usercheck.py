"""Step 3 Q0"""

import json
from datetime import datetime, timedelta, timezone

from bb import cards, usercheck

NOW = datetime(2026, 12, 22, 15, 30, tzinfo=timezone.utc)
CFG = {"must_have": ["now/dashboard/top", "now/weather/here"], "fresh": {"now/dashboard/": 1, "trips/": 3}}


def _card(cid, payload=None, stale_h=2, issued=NOW):
    return {"card_id": cid, "version": cards.CONTRACT_VERSION, "issued_utc": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stale_after_utc": (issued + timedelta(hours=stale_h)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "desk_version": "abc1234", "writer": "w1", "model_runs": [], "payload": payload or {}}


def test_a_clean_page_has_no_problems():
    cs = [_card("now/dashboard/top"), _card("now/weather/here")]
    assert usercheck.problems(cs, NOW, CFG) == []


def test_missing_old_two_numbers_and_unreadable():
    old = _card("now/dashboard/top", issued=NOW - timedelta(hours=4))                 # stale 2 h ago, grace 1 h
    trip = _card("trips/tp1/plan", {"answer": {"question_id": "plan:tp1:snow_total:0.0254m", "shown": {"p": "55%"}}})
    watch = _card("trips/tp1/watch", {"rows": [{"question_id": "plan:tp1:snow_total:0.0254m", "shown": "60%"}]})
    bad = dict(_card("trips/tp2/plan"), version=99)
    ps = usercheck.problems([old, trip, watch, bad], NOW, CFG)
    kinds = sorted(p["kind"] for p in ps)
    assert kinds == ["missing", "old", "two_numbers", "unreadable"]
    two = next(p for p in ps if p["kind"] == "two_numbers")
    assert two["what"].endswith("shows 55% and 60%") and two["cards"] == ["trips/tp1/plan", "trips/tp1/watch"]


def test_what_the_run_wrote_lays_over_the_listing(tmp_path, monkeypatch):
    ld = tmp_path / "out/listing/cards"
    ld.mkdir(parents=True)
    (ld / "a.json").write_text(json.dumps({"data": _card("now/dashboard/top", issued=NOW - timedelta(hours=5))}))
    (ld / "b.json").write_text(json.dumps({"data": _card("now/weather/here")}))
    b = tmp_path / "out/hour_batch.json"
    b.write_text(json.dumps({"writer": "w1", "writes": [{"op": "set", "collection": "cards",
                                                          "doc_id": "now~dashboard~top", "data": _card("now/dashboard/top")}]}))
    monkeypatch.setattr(usercheck, "cfg", lambda: dict(CFG, enabled=True, listing_dir="out/listing/cards",
                                                       out_dir="ops/runs/usercheck", quiet_until="2026-12-28"))
    out = usercheck.run("w20261222T152700Z", NOW, tmp_path, [b])
    assert out["result"] == "clean" and out["quiet"] is True
    rec = json.loads((tmp_path / out["record"]).read_text())
    assert rec["cards"] == 2 and rec["problems"] == []
    out = usercheck.run("w20261222T162700Z", NOW, tmp_path, [])            # without the write: the old card shows
    assert out["result"] == "1 problem(s)" and out["problems"][0]["kind"] == "old"


def test_a_day_above_the_whole_stay_is_named_quietly():
    """Review S9: a day's chance above the stay's, for the same line, is a problem to record."""
    days = [{"date": "2026-12-22", "snow": {"p": 0.6, "line": 0.0254}}, {"date": "2026-12-23", "snow": {"p": 0.3, "line": 0.0254}}]
    trip = _card("trips/tp1/plan", {"answer": {"p": 0.5, "line_m": 0.0254}, "days": days})
    ps = usercheck.problems([_card("now/dashboard/top"), _card("now/weather/here"), trip], NOW, CFG)
    assert [p["key"] for p in ps] == ["day_above_stay:trips/tp1/plan:2026-12-22"]


def test_it_reads_the_folder_the_listing_is_saved_in():
    """"""
    from bb import appdb
    assert usercheck.cfg()["listing_dir"] == f"{appdb.FOLDERS['cards']}/cards"


def test_a_finished_flights_card_is_not_called_old():
    gone = _card("trips/fl-1/plan", {"ended": True, "days": []}, issued=NOW - timedelta(days=3))
    assert usercheck.problems([_card("now/dashboard/top"), _card("now/weather/here"), gone], NOW, CFG) == []
