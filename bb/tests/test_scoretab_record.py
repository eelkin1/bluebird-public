""""""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import ledger, scoretab, scoring

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
FRI = ("2026-12-12T00:00:00Z", "2026-12-12T18:00:00Z")
SAT = ("2026-12-13T00:00:00Z", "2026-12-13T18:00:00Z")


def ask(root, case, events, asked="2026-12-08T12:00:00Z", question="Will it freeze?", **extra):
    d = root / "cases" / case
    (d / "data").mkdir(parents=True)
    (d / "question.json").write_text(json.dumps({"case": case, "question": question, "asked_utc": asked, **extra, "events": [
        {"id": eid, "place": {"kind": "station", "station": "KRDU"}, "variable": "air_temperature", "statistic": "min",
         "threshold": {"op": "<", "units": "K", "value": 273.15}, "wording": f"{case} {eid}",
         "window": {"start_utc": s, "end_utc": e, "tz": "America/New_York"}} for eid, (s, e) in events.items()]}))
    return d


def quick(d, p, made="2026-12-08T12:01:00Z", basis="nbm"):
    (d / "data" / "q.json").write_text(json.dumps({"command": "bb pull --quick", "data": {
        "pulled_utc": made, "events": [{"event": "E1", "p": p, "basis": basis}]}}))


def pred(event, issuer, p, made="2026-12-08T13:00:00Z"):
    return {"kind": "prediction", "issuer": issuer, "event": event, "made_utc": made, "status": "ok", "p_raw": p}


def out(event, hit, **kw):
    return {"kind": "outcome_event", "event": event, "status": "verified", "hit": hit, "value": 272.0, "event_kind": "temp_min", **kw}


@pytest.fixture
def lines(monkeypatch):
    got = []
    monkeypatch.setattr(ledger, "read", lambda p: list(got))
    monkeypatch.setattr(scoring, "guidance_lines", lambda p: [])
    return got


def places(rec, case):
    return [k for k in ("cases", "waiting", "unscored") for r in rec[k] if r["case"] == case]


def test_team_against_the_models(tmp_path, lines):
    ask(tmp_path, "c1", {"E1": FRI})
    lines += [pred("c1:E1", "desk_team", 0.30), pred("c1:E1", "desk_baseline", 0.03), pred("c1:E1", "guidance:noaa", 0.0, "2026-12-08T12:30:00Z"),
              out("c1:E1", True)]
    r = scoretab.record(tmp_path, NOW)["cases"][0]
    assert (r["team_pct"], r["baseline_pct"], r["happened"], r["verdict"]) == (30, 3, True, "closer than the computer models")
    assert r["guidance"] == [{"system": "noaa", "name": "American model (NOAA)", "pct": 0}]
    assert r["measured"] == "Lowest temperature 30°F"
    line = scoretab.cases_card(NOW, tmp_path, version="abc1234", writer="w1")["payload"]["line"]
    assert line == ("1 scored forecast from 1 question you asked: the forecasters were closer than the computer models on 1, "
                    "further on 0, the same on 0.")


@pytest.mark.parametrize("team, base, verdict", [(0.04, 0.03, "same"), (0.868, 0.887, "same"), (0.54, 0.50, "same"), (0.55, 0.50, "closer"), (0.80, 0.90, "further")])
def test_a_change_of_a_point_or_two_is_the_same_number(tmp_path, lines, team, base, verdict):
    """"""
    ask(tmp_path, "c1", {"E1": FRI})
    lines += [pred("c1:E1", "desk_team", team), pred("c1:E1", "desk_baseline", base), out("c1:E1", True)]
    assert scoretab.record(tmp_path, NOW)["cases"][0]["verdict"].startswith(verdict)


def test_one_place_is_one_place_and_from_now_is_one_question():
    """Review of JC-SC-1: 42.3601 and 42.36 split one question in two; so did asking "by Friday" again twelve hours later."""
    t = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    end = t + timedelta(days=3)

    def row(key, start, asked, lat=42.3601, **pl):
        return {"key": key, "asked_utc": asked.strftime("%Y-%m-%dT%H:%M:%SZ"), "start": start, "end": end, "auto": False,
                "what": ("snow_depth_new", "total", ">=", 0.00254), "place": {"lat": lat, "lon": -71.0589, **pl}}
    h = timedelta(hours=12)
    groups = lambda *r: sorted(len(g) for g in scoretab.same_question(list(r)))
    assert groups(row("a", t, t), row("b", t, t, lat=42.36)) == [2]
    assert groups(row("a", t, t), row("b", t, t, lat=42.60)) == [1, 1]
    assert groups(row("a", t, t), row("b", t + h, t + h)) == [2]
    assert groups(row("a", t, t), row("b", t + h, t)) == [1, 1]                # tomorrow's window, not "from now"


def test_a_quick_answer_is_scored_when_the_team_never_finished(tmp_path, lines):
    """"""
    quick(ask(tmp_path, "c1", {"E1": FRI}), 0.85, basis="history")
    quick(ask(tmp_path, "c2", {"E1": SAT}), 0.60)
    lines += [out("c1:E1", True), out("c2:E1", True)]
    r = scoretab.record(tmp_path, NOW)["cases"]
    r = next(x for x in r if x["case"] == "c1")
    assert (r["quick_pct"], r["quick_basis"], r["team_pct"], r["verdict"]) == (85, "history", None, None)
    line = scoretab.cases_card(NOW, tmp_path, version="abc1234", writer="w1")["payload"]["line"]
    assert "1 scored forecast from" in line and "1 had only a quick answer" in line and "1 more was answered from past years only" in line


def test_asked_again_is_one_row_scored_on_the_newest_answer(tmp_path, lines):
    """"""
    for n, (case, p) in enumerate({"c1": 0.2, "c1-2": 0.3, "c1-4": 0.85}.items()):
        ask(tmp_path, case, {"E1": FRI}, asked=f"2026-12-0{n + 6}T12:00:00Z")
        lines += [pred(f"{case}:E1", "desk_team", p, f"2026-12-0{n + 6}T13:00:00Z"), out(f"{case}:E1", True)]
    rec = scoretab.record(tmp_path, NOW)
    assert [(r["case"], r["team_pct"], r["times_asked"]) for r in rec["cases"]] == [("c1-4", 85, 3)]
    assert [e["pct"] for e in rec["cases"][0]["earlier"]] == [20, 30]


def test_every_unscored_question_shows_with_its_reason(tmp_path, lines):
    ask(tmp_path, "nonumber", {"E1": FRI})
    ask(tmp_path, "norecord", {"E1": ("2026-12-13T00:00:00Z", "2026-12-13T18:00:00Z")})
    ask(tmp_path, "running", {"E1": ("2026-12-19T00:00:00Z", "2026-12-23T00:00:00Z")})
    ask(tmp_path, "settling", {"E1": ("2026-12-18T00:00:00Z", "2026-12-19T00:00:00Z")})
    lines += [out("nonumber:E1", False), pred("norecord:E1", "desk_team", 0.4), pred("running:E1", "desk_team", 0.5),
              {**out("norecord:E1", None), "status": "unverified", "value": None, "reason": "no reports in the window"}]
    rec = scoretab.record(tmp_path, NOW)
    assert {c: places(rec, c) for c in ("nonumber", "norecord", "running", "settling")} == {
        "nonumber": ["unscored"], "norecord": ["unscored"], "running": ["waiting"], "settling": ["waiting"]}
    why = {r["case"]: r["why"] for r in rec["unscored"]}
    assert "gave no odds" in why["nonumber"] and "airport didn't report" in why["norecord"]
    assert {r["case"]: r["over"] for r in rec["waiting"]} == {"running": False, "settling": True}


def test_part_of_a_question_still_open_is_said(tmp_path, lines):
    """"""
    ask(tmp_path, "dec", {"E1": FRI, "E2": ("2026-12-12T18:00:00Z", "2027-01-01T05:00:00Z")})
    lines += [pred("dec:E1", "desk_team", 0.03), pred("dec:E2", "desk_team", 0.03), out("dec:E1", False)]
    rec = scoretab.record(tmp_path, NOW)
    assert rec["cases"][0]["still_open"] == ["dec E2"] and rec["waiting"][0]["event"] == "E2"
    assert scoretab.record(tmp_path, datetime(2027, 1, 2, tzinfo=timezone.utc))["cases"][0]["still_open"] == []


def test_mornings_are_marked_and_the_night_desk_left_out(tmp_path, lines):
    ask(tmp_path, "morning-20261211", {"E1": FRI})
    ask(tmp_path, "kville-20261211", {"E1": FRI}, night_desk=True)
    lines += [pred("morning-20261211:E1", "desk_team", 0.3), out("morning-20261211:E1", True), out("kville-20261211:E1", True)]
    rec = scoretab.record(tmp_path, NOW)
    assert [(r["case"], r["auto"]) for r in rec["cases"]] == [("morning-20261211", True)] and rec["unscored"] == []
    assert "None of your questions" in scoretab.cases_card(NOW, tmp_path, version="abc1234", writer="w1")["payload"]["line"]


def test_chat_questions_join_their_case_or_show_as_unscored(tmp_path, lines):
    ask(tmp_path, "c1", {"E1": FRI}, question="Has the Boston chance changed?")
    lines += [pred("c1:E1", "desk_team", 0.3), out("c1:E1", True)]
    d = tmp_path / "requests" / "2026-12"
    d.mkdir(parents=True)
    base = {"action": "ask", "status": "done", "sent_utc": "2026-12-09T00:00:00Z"}
    for i, r in enumerate([{"text": "When will it start?", "target": {"case": "c1"}}, {"text": "has the Boston chance changed"},
                           {"text": "Is it windy in Maine?"}, {"text": "Live test of the team chat"}, {"text": "x", "case": "c1"}]):
        (d / f"q-{i}.json").write_text(json.dumps(base | r))
    rec = scoretab.record(tmp_path, NOW)
    assert rec["cases"][0]["follow_ups"] == ["When will it start?"]
    assert [r["question"] for r in rec["unscored"]] == ["Is it windy in Maine?"]


def test_a_later_pull_does_not_change_the_answer_that_counts(tmp_path, lines):
    """"""
    d = ask(tmp_path, "bos", {"E1": ("2026-12-19T00:00:00Z", "2026-12-23T00:00:00Z")})
    quick(d, 0.40, made="2026-12-19T00:01:00Z")
    (d / "data" / "q2.json").write_text((d / "data" / "q.json").read_text().replace("0.4", "0.02").replace("19T00:01", "19T20:00"))
    assert scoretab.record(tmp_path, NOW)["waiting"][0]["pct"] == 40
    lines += [out("bos:E1", True)]
    assert scoretab.record(tmp_path, datetime(2026, 12, 25, tzinfo=timezone.utc))["cases"][0]["quick_pct"] == 40
