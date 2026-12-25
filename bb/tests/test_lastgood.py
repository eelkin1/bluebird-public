"""bb.lastgood"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import lastgood, nwsapi, wants, watch

NOW = datetime(2030, 1, 24, 14, 27, tzinfo=timezone.utc)
ALERT = {"event": "High Wind Warning", "ends": "2030-01-25T06:00:00+00:00"}
ROW = {"issued": "2030-01-24", "place": "x", "date": "2030-01-25", "day": 2, "hazard": "gust", "p": 0.6, "cycle": "core a qmd b"}


def down(*a):
    raise OSError("503")


def sources(ok=True):
    f = (lambda v: (lambda *a: v)) if ok else (lambda v: down)
    return watch.Sources(f([ROW]), f([ROW]), f([]), f([ALERT]), lambda *a: {}, lambda *a: [], gusts=f({"2030-01-24": 27.0}))


def saved(tmp_path, keep):
    d = tmp_path / "refresh"
    d.mkdir(exist_ok=True)
    (d / "w20300124T142700Z.json").write_text(json.dumps({"last_good": keep.dump()}))
    return [d]


def after(tmp_path, hours, ok=False):
    keep = lastgood.LastGood({}, NOW)
    s = lastgood.wrap(sources(), keep)
    s.nbm(NOW.date(), {"x": (1, 2)}), s.gefs(NOW.date(), {"x": (1, 2)}), s.alerts(1, 2), s.gusts(1, 2), s.spc(1, 2, NOW.date())
    keep2 = lastgood.load(saved(tmp_path, keep), NOW + timedelta(hours=hours))
    return lastgood.wrap(sources(ok), keep2), keep2


def test_a_source_that_is_down_is_answered_from_its_last_reading(tmp_path):
    s, keep = after(tmp_path, 1)
    assert s.nbm(NOW.date(), {"x": (1, 2)})[0]["p"] == 0.6 and s.alerts(1, 2) == [ALERT] and s.gusts(1, 2) == {"2030-01-24": 27.0}
    assert {k["source"] for k in keep.kept()} == {"nbm", "alerts", "gusts"}
    assert all("used the answer from 2030-01-24T14:27:00Z" in e for e in keep.errors)
    assert "Weather Service warnings from Thu 9:27 am" in lastgood.words(keep.kept(), watch.TZ)


def test_a_reading_keeps_its_own_time_and_ages_out(tmp_path):
    s, keep = after(tmp_path, 10)
    s.alerts(1, 2)
    later = lastgood.load(saved(tmp_path, keep), NOW + timedelta(hours=13))       # ten hours, then three more: 13 in all
    with pytest.raises(OSError):
        lastgood.wrap(sources(False), later).alerts(1, 2)


def test_a_warning_stops_at_its_own_end(tmp_path):
    long_after = datetime(2030, 1, 25, 6, 30, tzinfo=timezone.utc)
    keep = lastgood.LastGood({"alerts|1.000,2.000": {"at_utc": "2030-01-25T01:00:00Z", "got": [ALERT]}}, long_after)
    assert lastgood.wrap(sources(False), keep).alerts(1, 2) == []


def test_no_run_with_every_file_is_a_source_that_is_down(tmp_path):
    s, keep = after(tmp_path, 1)
    src = sources()
    src.gefs = lambda *a: [{"hazard": "gap"}]
    assert lastgood.wrap(src, keep).gefs(NOW.date(), {"x": (1, 2)})[0]["p"] == 0.6


def test_a_live_answer_wins_and_with_neither_the_error_goes_up(tmp_path):
    s, keep = after(tmp_path, 1, ok=True)
    s.alerts(1, 2)
    assert keep.kept() == [] and lastgood.words([], watch.TZ) == ""
    with pytest.raises(OSError):
        lastgood.wrap(sources(False), lastgood.LastGood({}, NOW)).alerts(1, 2)


def test_an_alerts_reply_without_a_list_is_not_no_alerts():
    assert nwsapi.parse_alerts({"features": []}) == []
    with pytest.raises(nwsapi.NwsError):
        nwsapi.parse_alerts({})


PLAN = {"id": "t", "type": "trip", "start": "2030-01-24T17:00:00Z", "end": "2030-01-26T17:00:00Z", "place": {"name": "W", "lat": 40.0, "lon": -83.0}}


def rec(flags=(), gaps=()):
    return {"places": [{"id": "t", "plan_id": "t", "lat": 40.0, "lon": -83.0}], "wires": [], "flags": list(flags), "gaps": list(gaps)}


def calm(r, status="No weather trouble in sight", meter=None):
    return wants._never_a_false_calm(PLAN, r, ["wind", "rain"], status, meter or {"level": "low", "share": 0.0, "groups": [], "label": ""})


def test_a_standing_warning_is_never_a_calm():
    f = {"place": "t", "group": "wind", "date": "2030-01-24", "source": "nws", "what": "High Wind Warning"}
    text, meter = calm(rec([f]))
    assert text == "Weather could cause trouble: High Wind Warning" and meter["level"] == "high"
    assert calm(rec([dict(f, what="Wind Advisory")]))[1]["level"] == "watch"
    assert calm(rec([dict(f, date="2030-01-28")]))[1]["level"] == "low"          # after the trip


def test_missing_odds_are_never_a_calm():
    text, meter = calm(rec(gaps=["nbm: HTTPError: 503"]))
    assert "can't call it clear" in text and meter is None
    assert calm(rec(gaps=["nbm all: HTTPError; used the answer from 2030-01-24T14:27:00Z"]))[1]["level"] == "low"
    assert calm(rec())[0] == "No weather trouble in sight"


def test_a_card_names_what_is_missing():
    got = lastgood.missing_words(["nws alerts x: HostDown", "nws alerts y: HostDown", "tide x: OSError", "nbm all: OSError; used the answer from 2030-01-24T14:27:00Z"])
    assert got == " Didn't come in: Weather Service warnings; the tide gauge."
    assert lastgood.missing_words([]) == ""


def test_a_briefing_is_never_told_none_when_the_source_was_down(tmp_path):
    """With the Weather Service off, the forecasters read "Warnings in force: None" under a High Wind Warning."""
    from bb import ground
    q = {"events": [{"id": "E1", "place": {"kind": "place", "name": "W, OH", "lat": 40.0, "lon": -83.0}, "window": {"start_utc": "2030-01-24T17:00:00Z"}}]}
    r = rec() | {"at_utc": "2030-01-24T14:27:00Z", "local_date": "2030-01-24", "run": "w1", "wn3": {}, "trip_days": [], "wires": [], "cards": [
        {"id": "sw-t-wind-2030-01-24", "place": "t", "group": "wind", "first": "2030-01-24", "last": "2030-01-25", "level": "heads_up", "p_max": None,
         "why": "High Wind Warning", "official": "High Wind Warning"}]}
    r["places"][0] |= {"name": "W, OH", "line_place": None, "role": "trip"}
    d = tmp_path / "watch" / "refresh"
    d.mkdir(parents=True)
    (d / "w20300124T142700Z.json").write_text(json.dumps(r))
    got = ground.gather(q, NOW + timedelta(hours=1), down)
    got["last"] = ground.last_reading(q, NOW + timedelta(hours=1), tmp_path)
    page = ground.text(got, NOW + timedelta(hours=1))
    assert "- None" not in page and page.count("Not known") == 3
    assert "last reading, from 9:27 AM Thu" in page and "High Wind Warning" in page
    assert ground.last_reading(q, NOW + timedelta(hours=20), tmp_path) is None             # too old to stand in
    calm = ground.gather(q, NOW, lambda u: {"features": []})
    assert "- None." in ground.text(calm, NOW)
