"""The Scorecard's first screen (step 4 P1 segment 9): 30 seconds, misses showing, every sentence made by code."""

import json
from datetime import datetime, timezone

from bb import cards, proof, scoretab

NOW = datetime(2027, 1, 20, 15, tzinfo=timezone.utc)


def _case(date, pct, happened, against, **kw):
    off = None if against is None else {"words": "low of 29°F", "yes": True, "right": happened, "made_utc": "2026-12-08T12:00:00Z"}
    return {"case": f"c-{date}", "event": "E1", "question": "Will it freeze?", "wording": "w", "date": date, "team_pct": pct, "quick_pct": None,
            "quick_basis": None, "auto": False, "happened": happened, "official": off, "against_official": against} | kw


def _word(kind, right, **kw):
    return {"key": f"{kind}{kw}", "kind": kind, "right": right, "quote": "Snow starts around 6 am.", "case": "c", "made": "2026-12-20T12:00:00Z"} | kw


def _empty(monkeypatch, cases=(), days=(), said=()):
    monkeypatch.setattr(scoretab, "record", lambda root, now: {"cases": list(cases)})
    monkeypatch.setattr(proof.dayscore, "scored", lambda root: list(days))
    monkeypatch.setattr(proof.words, "written", lambda root: list(said))


def test_seasons_put_january_in_the_winter_that_began_in_december():
    assert proof.season("2026-12-20") == proof.season("2027-02-01") == ("2026-9", "Winter 2026-27")
    assert proof.season("2027-03-01") == ("2027-1", "Spring 2027") and proof.season("2026-11-30") == ("2026-3", "Autumn 2026")
    assert sorted(["2026-9", "2026-3", "2027-1"]) == ["2026-3", "2026-9", "2027-1"]


def test_your_questions_beside_the_official_forecast():
    q = proof.questions([_case("2026-12-11", 4, True, "they_won"), _case("2026-12-12", 85, True, "both_right"), _case("2026-12-13", 50, True, "no_lean"),
                         _case("2026-12-14", 3, False, None)])
    assert proof.question_line(q) == ("Bluebird was right on 2 of 3. On 1 more, it sat too near even odds to count. "
                                       "An official forecast was saved for 2 of them: it was right on 2, Bluebird on 1. Too few to judge yet.")
    assert "right on 1 of 1. None has an official forecast" in proof.question_line(proof.questions([_case("2026-12-14", 3, False, None)]))
    assert proof.question_line(proof.questions([])) == "None of your questions has been scored yet."


def test_a_miss_shows_what_was_said_and_what_happened(monkeypatch, tmp_path):
    _empty(monkeypatch, [_case("2026-12-11", 4, True, "they_won"), _case("2026-12-12", 85, True, "both_right"), _case("2026-12-13", 55, False, "no_lean")],
           said=[_word("start", False, at="2026-12-21T11:24:00Z", off_h=2.4, came=True), _word("dry", True, happened_m=0.0, **{"from": "a", "to": "b"}), _word("stop", None)])
    d = proof.payload(tmp_path, NOW)
    assert [(m["day"], m["happened"]) for m in d["misses"]] == [("Sun 20 Dec", "It started Mon 21 Dec at 6:24 am."), ("Fri 11 Dec", "It happened.")]
    soon = proof.payload(tmp_path, datetime(2026, 12, 22, 15, tzinfo=timezone.utc))["misses"]        # a wrong call of the last month leads
    assert [m["day"] for m in soon] == ["Fri 11 Dec", "Sun 20 Dec"]
    assert d["misses"][1]["official"] == "The official forecast (low of 29°F) was right." and d["miss_count"] == 2
    assert d["words"]["checked"] == 2 and d["words"]["kinds"][0]["off"] == "typically 2.4 hours off"
    assert [t["id"] for t in d["tiles"]] == ["questions", "days", "words", "watch"]


def test_dry_days_never_hide_the_hours_and_a_usual_move_is_not_graded(monkeypatch, tmp_path):
    fri = {"place": "X", "from": "2026-12-11T05:00:00Z", "to": "2026-12-12T05:00:00Z", "happened_m": 0.0}
    sat = fri | {"from": "2026-12-12T12:00:00Z", "to": "2026-12-13T05:00:00Z"}
    said = [_word("dry", True, n=k, **fri) for k in range(4)] + [_word("dry", True, **sat), _word("start", False, came=False),
            _word("move", None, past=True, moved_points=20, points=16), _word("move", None, past=False, moved_points=3, points=5)]
    _empty(monkeypatch, said=said)
    d = proof.payload(tmp_path, NOW)
    assert d["tiles"][2]["line"] == ("When rain or snow would start, stop or fall: right 0 of 1. Dry days: right 5 of 5, about 2 separate stretches.")
    assert "They moved further 1 of 2." in d["words"]["moves"] and "1 in 3" in d["words"]["moves"]
    assert [m["happened"] for m in d["misses"]] == ["It never came."] and d["words"]["checked"] == 6


def test_wrong_trips_and_k_ville_nights_are_misses_and_a_sentence_is_one(monkeypatch, tmp_path):
    from bb import config, scoring
    two = [_word("start", False, came=False), _word("stop", False, came=False), _word("amount", False, happened_m=0.03048)]
    _empty(monkeypatch, said=two)
    night = {"issuer": "bb_baseline", "checkpoint": "evening", "date": "2027-01-18", "p": 0.2, "y": 1.0}
    monkeypatch.setattr(scoring, "kville_items", lambda lines: [night, night | {"checkpoint": "base"}, night | {"date": "2027-01-17", "y": 0.0}])
    d = tmp_path / config.load("receipts")["out_dir"]
    d.mkdir(parents=True)
    x = {"what": "an inch or more of snow", "pct": 80, "one_day": True, "happened": False, "measured": "no snow",
         "official": {"words": "no snow", "right": True}, "against_official": "they_won"}
    trip = {"plan_id": "tp-1", "title": "How Boston turned out", "ended_utc": "2027-01-16T20:00:00Z", "complete": True,
            "rows": [x, x | {"happened": True}, x | {"happened": None}, x | {"pct": 50}]}
    (d / "tp-1.json").write_text(json.dumps(trip))
    (d / "hand.json").write_text(json.dumps(trip | {"plan_id": config.load("receipts")["receipts"][0]["plan"]}))
    got = [(m["said"], m["happened"], m["official"]) for m in proof.payload(tmp_path, NOW)["misses"]]
    assert got == [("Said 20%: grace in K-ville at the start of your shift.", "Grace came.", None),
                   ("Said 80% on the likeliest day: an inch or more of snow, Boston trip.", "It got no snow.", "The official forecast (no snow) was right."),
                   ("“Snow starts around 6 am.”", "It never came. It got 1.2 in.", None)]


def test_what_the_record_showed_in_words():
    f = proof.found
    assert f(_word("dry", False, happened_m=0.00508)) == "0.20 in fell."
    assert f(_word("amount", False, happened_m=0.03048)) == "It got 1.2 in."
    assert f(_word("start", False, came=False)) == "It never came."


def test_the_app_is_set_beside_the_weather_service_on_the_same_days():
    rows = []
    for day, nws, app in (("2026-12-19", 1.0, 2.0), ("2026-12-20", 1.0, -2.0), ("2026-12-21", 5.0, None)):
        for who, e in (("nws", nws), ("openmeteo", app)):
            if e is not None:
                rows.append({"place": "kbos", "date": day, "lead": 1, "var": "high", "who": who, "value": 280 + e, "truth": 280, "error": e, "inside": None, "cal": False, "q": {}})
    b = proof.board(rows)
    assert proof.board_line(b) == ("A day ahead, Open-Meteo (a feed free weather apps use) missed by 3.6°F; the Weather Service by 1.8°F. "
                                    "Bluebird's own aren't scored yet.")
    mine = rows + [rows[0] | {"who": "shown", "error": 0.5, "value": 280.5}]
    assert proof.board_line(proof.board(mine)).endswith("WeatherNext, which Bluebird shows you, missed by 0.9°F; the Weather Service by 1.8°F on the same days.")
    assert b["early"] and b["days"] == 3 and proof.board([]) is None


def test_nothing_scored_yet_still_makes_a_valid_card(monkeypatch, tmp_path):
    _empty(monkeypatch)
    c = proof.card(NOW, tmp_path)
    assert c["card_id"] == "scorecard/proof/latest" and cards.validate_card(c)
    assert c["payload"]["misses"] == [] and c["payload"]["seasons"] == []
    assert "%" not in json.dumps(c["payload"]["tiles"])
