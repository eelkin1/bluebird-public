""""""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bb import cards, chat, config, localcast, nwsapi, plans, requests, watchspots, whereabouts

NOW = datetime(2030, 1, 17, 16, 0, tzinfo=timezone.utc)
RUN = "r20300117T160000Z"
ASPEN = {"name": "Aspen, CO", "lat": 39.1911, "lon": -106.8175}
PERIOD = {"name": "Friday", "start_utc": "2030-01-18T11:00:00Z", "end_utc": "2030-01-18T23:00:00Z", "high_k": 270.93, "chance": "40%",
          "short": "Snow", "words": "Snow likely, with a high near 28."}


def fake(p, now, **kw):
    return {"kind": "local", "place": localcast.pictures.spot_id(p["lat"], p["lon"]), "name": p["name"], "lat": p["lat"], "lon": p["lon"],
            "source": "National Weather Service", "forecast_utc": "2030-01-17T15:00:00Z", "periods": [PERIOD],
            "alerts": [{"event": "Winter Storm Warning", "headline": "Winter Storm Warning until 7 PM MST"}]}


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "ops" / "policy").mkdir(parents=True)
    (tmp_path / "ops" / "policy" / "seats.json").write_text((config.ROOT / "ops" / "policy" / "seats.json").read_text())
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "registry.jsonl").write_text("")
    monkeypatch.setenv("BLUEBIRD_MEMO_DIR", str(tmp_path / "memos"))
    monkeypatch.setattr(localcast, "FETCH", fake)
    monkeypatch.setattr(localcast, "spot", lambda name, lat=None, lon=None, **kw: ASPEN)
    return tmp_path


def ask_line(place=ASPEN):
    return json.dumps({"v": 1, "id": "q-aspen001", "text": "How will the weather be in Aspen?", "door": "app", "mode": "chat", "action": "ask",
                       "chat": {"thread": "t-abc123", "need": "the forecast for Aspen itself", "history": [], **({"place": place} if place else {})}})


def test_the_weather_services_words_and_alerts_for_the_point(monkeypatch):
    fc = {"updated": "2030-01-17T10:00:00-07:00", "generated": None, "periods": [
        {"name": "Overnight", "start": "2030-01-17T01:00:00-07:00", "end": "2030-01-17T06:00:00-07:00", "daytime": False,
         "temperature_k": 265.0, "pop": 0.1, "short": "Gone", "detailed": "Over."},
        {"name": "Tonight", "start": "2030-01-17T18:00:00-07:00", "end": "2030-01-18T06:00:00-07:00", "daytime": False,
         "temperature_k": 268.15, "pop": 0.44, "short": "Snow", "detailed": "Snow, with a low around 23. Chance of precipitation is 40%."}]}
    monkeypatch.setattr(nwsapi, "points", lambda *a, **k: {"forecast_url": "x"})
    monkeypatch.setattr(nwsapi, "forecast", lambda *a, **k: fc)
    monkeypatch.setattr(nwsapi, "alerts", lambda *a, **k: [{"event": "Wind Advisory", "headline": "Wind Advisory until 7 PM"}])
    p = localcast._nws(ASPEN, NOW)
    assert [(x["name"], x["low_k"], x["chance"]) for x in p["periods"]] == [("Tonight", 268.15, "40%")]      # an over period is gone
    assert p["alerts"] == [{"event": "Wind Advisory", "headline": "Wind Advisory until 7 PM"}]

    def down(*a, **k):
        raise nwsapi.NwsError("down")
    monkeypatch.setattr(nwsapi, "alerts", down)
    assert localcast._nws(ASPEN, NOW)["alerts"] is None                                            # never "no alerts" unread


def test_abroad_the_models_give_each_day_and_say_so():
    day = {"date": "2030-01-18", "partial": False, "models": {"e": {"high_k": [280.0 + i for i in range(10)], "low_k": [270.0 + i for i in range(10)],
           "precip_m": [0.0] * 5 + [0.002] * 5, "snow_m": [0.0] * 10, "gust_ms": [10.0] * 10}, "single": {"high_k": 400.0, "low_k": 400.0}}}
    p = localcast.from_hours({"models": [{"id": "e", "ensemble": True, "run_utc": "2030-01-17T12:00:00Z"},
                                         {"id": "single", "ensemble": False, "run_utc": "2030-01-17T12:00:00Z"}], "days": [day]})
    x = p["periods"][0]
    assert p["source"] == "computer models" and p["alerts"] is None and x["name"] == "Fri 18 Jan"
    assert x["chance"] == "50%" and x["high_k"] < 300 and "°F" in x["words"]


def test_every_place_he_has_a_stake_in_once_and_never_a_station_for_a_town(monkeypatch):
    town = {"name": "Exampleton, CO", "lat": 39.7392, "lon": -104.9903, "start": "2030-01-18T00:00:00Z"}
    far = {"name": "Late, MA", "lat": 42.60, "lon": -71.60, "start": "2030-03-18T00:00:00Z"}
    monkeypatch.setattr(whereabouts, "here", lambda now, root=None: {"place": "Exampleton", "lat": 39.74, "lon": -104.99})
    monkeypatch.setattr(plans, "watch_places", lambda now, root=None: [town, far])
    monkeypatch.setattr(watchspots, "active", lambda root=None: [ASPEN])
    names = [p["name"] for p in localcast.places(NOW)]
    assert names[:2] == ["Exampleton", "Aspen, CO"] and "Late, MA" not in names and "Exampleton, CO" not in names
    c = localcast.settings()
    assert len(names) == 2 + len(c["always"]) + 1 and names[-1] == c["towns"]["kbos"]["name"]     # Durham shares K-ville's
    monkeypatch.setattr(localcast, "FETCH", fake)
    got = localcast.build(NOW, RUN, version="t")
    assert len({c["card_id"] for c in got}) == len(names) and not any(cards.retired(c["card_id"]) for c in got)
    assert [c["payload"]["name"] for c in localcast.build(NOW, RUN, version="t", only=[ASPEN])] == ["Aspen, CO"]


def test_a_question_about_a_town_brings_its_forecast_back_with_the_answer(root):
    out = requests.take(RUN, ask_line(), NOW, root)
    assert "Aspen, CO's own forecast" in out["local"] and "Winter Storm Warning" in out["local"]
    ans = root / "a.md"
    ans.write_text("chief: Snow is likely in Aspen on Friday, with a high near 28, a light wind and a 40% chance.\nNOT SCORED: he asked in general")
    got = chat.reply(RUN, "q-aspen001", ans.read_text(), NOW, root, confirm="chg-1")
    assert got["ok"], got
    data = {w["data"]["card_id"]: w["data"] for w in json.loads(Path(got["batch"]).read_text())["writes"]}
    local = [c for k, c in data.items() if k.endswith("/local")]
    assert len(local) == 1 and local[0]["payload"]["name"] == "Aspen, CO" and local[0]["payload"]["hide_after_utc"] == "2030-01-18T16:00:00Z"
    assert data["replies/q-aspen001/reply"]["payload"]["confirm"] == {"change_id": "chg-1", "label": "Confirm"}


def test_a_forecast_that_cant_be_had_is_said(root, monkeypatch):
    def down(p, now, **kw):
        raise ValueError("nobody answered")
    monkeypatch.setattr(localcast, "FETCH", down)
    assert requests.take(RUN, ask_line(), NOW, root)["local"].startswith("no forecast for Aspen, CO")
    assert localcast.saved("q-aspen001", root) == []


def test_the_desk_can_fetch_another_town(root):
    requests.take(RUN, ask_line(None), NOW, root)
    out = chat.local(RUN, "q-aspen001", "Aspen, CO", now=NOW, root=root)
    assert out["ok"] and "high near 28" in out["output"] and len(localcast.saved("q-aspen001", root)) == 1
    assert not chat.local(RUN, "q-nothere1", "Aspen, CO", now=NOW, root=root)["ok"]


def test_an_airport_is_marked_and_the_town_it_stands_in_for_has_its_own_point(monkeypatch):
    air, town = config.place("kbos"), localcast.settings()["towns"]["kbos"]
    monkeypatch.setattr(whereabouts, "here", lambda now, root=None: {"place": "Boston", "lat": air["lat"], "lon": air["lon"]})
    monkeypatch.setattr(plans, "watch_places", lambda now, root=None: [
        {"name": air["name"], "lat": air["lat"], "lon": air["lon"], "start": "2030-01-18T00:00:00Z"}])
    monkeypatch.setattr(watchspots, "active", lambda root=None: [])
    got = localcast.places(NOW)
    assert got[0] == {k: town[k] for k in ("name", "lat", "lon")}
    assert [p["name"] for p in got if p.get("station")] == [air["name"]]
    monkeypatch.setattr(nwsapi, "points", lambda *a, **k: {"forecast_url": "x"})
    monkeypatch.setattr(localcast, "_nws", lambda p, now, session=None: {"source": "s"})
    assert localcast.fetch(got[1], NOW)["station"] is True and "station" not in localcast.fetch(got[0], NOW)


def test_the_page_uses_the_same_distances():
    js = (config.ROOT / "app" / "assist.js").read_text()
    assert f"SAME_KM = {localcast.near('same_spot_km'):g}, NAME_KM = {localcast.near('same_name_km'):g};" in js
