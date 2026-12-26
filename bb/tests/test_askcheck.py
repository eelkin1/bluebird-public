"""Does an answer give what was asked, with every number labelled? (bb.askcheck, bb.askextra, bb.asktest). Invented towns and dates."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from bb import askcheck, askextra, asktest, chat, config

UTC = timezone.utc
RAIN = "What are the chances of 4+ inches of rain in Elmsworth?"


@pytest.mark.parametrize("question, parts", [
    (RAIN, [{"want": "chance", "kind": "rain", "line": "4 inches"}]),
    ("How much snow will Elmsworth get? And when will it snow?", [{"want": "amount", "kind": "snow"}, {"want": "timing", "kind": "snow"}]),
    ("snow odds for each day?", [{"want": "chance", "kind": "snow"}, {"want": "daily", "kind": "snow"}]),
    ("has the snow chance in Elmsworth changed since this morning?", [{"want": "chance", "kind": "snow"}, {"want": "change", "kind": "snow"}]),
    ("How will the weather be in Elmsworth?", [{"want": "general"}]),
    ("Will it drop below freezing tonight?", [{"want": "chance", "kind": "temp"}]),
])
def test_a_question_is_read_for_what_it_asks(question, parts):
    assert askcheck.parts(question) == parts


def test_it_means_what_was_asked_before():
    got = askcheck.parts("Give me a full briefing on it", RAIN)
    assert {"want": "chance", "kind": "rain", "line": "4 inches"} in got and {"want": "general"} in got


@pytest.mark.parametrize("question, answer, ok", [
    (RAIN, "4 inches of rain or more is unlikely (30%).", True),
    (RAIN, "Rain is almost certain (100%).", False),                       # some rain isn't 4 inches
    (RAIN, "An inch of snow is very unlikely (8%). 4 inches of rain or more: 30%.", False),      # leads with what wasn't asked
    (RAIN, "4 inches of rain or more is unlikely (30%). Models very unlikely (10%).", False),    # a bare number
    ("How much snow will it be?", "An inch or more of snow is likely (75%).", False),
    ("How much snow will it be?", "Snow: about 2 inches, most likely 1 to 3.", True),
    ("How much snow will it be?", "About 2 inches, all of it in the morning.", True),
    ("How much snow and how much rain?", "About 2 inches, all of it in the morning.", False),
    ("has the snow chance changed since this morning?", "Any snow is at 40%.", False),
    ("has the snow chance changed since this morning?", "Yes: any snow was 5% this morning and is 40% now.", True),
    ("snow odds for each day?", "Snow is 20% on Friday. Snow is 60% on Saturday.", True),
    ("snow odds for each day?", "Snow is 60% over the stay.", False),
    ("snow odds for each day?", "The chance of snow each day is Fri 9 Mar 0%, Sat 10 Mar 85%, Sun 11 Mar 100%.", True),
    ("Any chance of snow?", "Snow is likely, 80%. The American gives an inch or more 6%. The European has 40% for an inch or more.", True),
    ("Any chance of snow?", "Snow is likely, 80%. Bring boots. It could be 40%, or 60%.", False),
    ("How will the weather be?", "Rain, with a high near 50 degrees and gusts to 30 mph.", True),
    ("How will the weather be?", "No snow: 0%.", False),
])
def test_an_answer_is_graded(question, answer, ok):
    c = askcheck.check(question, answer)
    assert c["ok"] is ok, c
    assert bool(askcheck.why(c)) is not ok


def test_a_question_for_reasons_asks_for_no_number():
    for said in ("", RAIN):
        assert askcheck.parts("Why do the models disagree?", said) == []
        assert askcheck.check("Why do the models disagree?", "They start from different maps.", said)["ok"]


def test_no_such_number_is_honest_and_still_a_miss():
    c = askcheck.check(RAIN, "I don't have a chance for 4 inches of rain.")
    assert c["cant"] and not c["missing"] and not c["ok"]


# ----- the extras ---------------------------------------------------------------------------------------------------

def _ev(start, end, thr=0.00254, kind="snow_total"):
    return SimpleNamespace(kind=kind, lat=40.0, lon=-83.0, start=start, end=end, hit=lambda v: v >= thr)


def test_days_are_cut_at_local_midnight():
    tz = ZoneInfo("America/New_York")
    a, b = datetime(2032, 12, 4, 20, tzinfo=UTC), datetime(2032, 12, 7, 5, tzinfo=UTC)
    days = askextra.day_windows(a, b, tz, 8)
    assert [d[0] for d in days] == ["2032-12-04", "2032-12-05", "2032-12-06"]
    assert days[0][1] == a and days[-1][2] == b and all(x[2] == y[1] for x, y in zip(days, days[1:]))
    # the day the clocks go forward is 23 hours long
    d = askextra.day_windows(datetime(2027, 3, 14, 5, tzinfo=UTC), datetime(2027, 3, 15, 4, tzinfo=UTC), tz, 8)
    assert len(d) == 1 and d[0][2] - d[0][1] == timedelta(hours=23)


def test_each_day_gets_the_ensembles_average():
    now = datetime(2032, 12, 5, 5, tzinfo=UTC)

    def windows(lat, lon, wins, thr, at, **kw):
        assert kw["var"] == "snowfall"
        two = {"gefs": {"n": 2, "members": {"a": 0.0, "b": 0.01}}, "ecmwf": {"n": 2, "members": {"a": 0.01, "b": 0.01}}}
        return {wins[0][0]: two, wins[1][0]: {"gefs": two["gefs"]}}, []
    got, whole, _ = askextra.by_day(_ev(now, now + timedelta(days=2)), "America/New_York", now, windows)
    assert [(d["day"], d["p"], d["sure"]) for d in got] == [("2032-12-05", 0.75, "good"), ("2032-12-06", 0.5, "rough")]
    assert whole == 0.75                           # each member's own total over the days its family reaches: half of one, all of the other


def test_since_this_morning():
    at, words = askextra.since("changed since this morning?", datetime(2032, 12, 6, 1, tzinfo=UTC), "America/New_York")
    assert words == "this morning" and at.isoformat() == "2032-12-05T08:00:00-05:00"
    _, words = askextra.since("changed since this morning?", datetime(2032, 12, 5, 14, tzinfo=UTC), "America/New_York")
    assert words == "this time yesterday"                                           # it still is this morning


def test_before_and_now_come_from_the_same_model():
    now = datetime(2032, 12, 6, 1, tzinfo=UTC)

    def entry(ev, at):
        return {"p": 0.4 if at == now else 0.05, "n": 31, "init_utc": "2032-12-05T18:00:00Z" if at == now else "2032-12-05T06:00:00Z"}, []
    q = {"question": "has the snow chance changed since this morning?", "events": [{"window": {"tz": "America/New_York"}}]}
    b, gaps = askextra.before(_ev(now, now + timedelta(days=1)), q["question"], "America/New_York", now, entry)
    assert (b["p"], b["now_p"], b["when"], gaps) == (0.05, 0.4, "this morning", [])
    said = chat.odds_lines([{"event": "E1", "wording": "Any snow", "p": 0.4, "basis": "ensembles", "before": b}])[1]
    assert "since this morning, by the American ensemble alone: 5% then (its 1 AM Sun run), 40% now (its 1 PM Sun run)" in said
    same = lambda ev, at: ({"p": 0.4, "n": 31, "init_utc": "2032-12-05T18:00:00Z"}, [])  # noqa: E731
    b, gaps = askextra.before(_ev(now, now + timedelta(days=1)), q["question"], "America/New_York", now, same)
    assert b is None and "no newer run" in gaps[0]


def test_a_wind_question_gets_the_top_gust_now_and_then(tmp_path):
    """"""
    now = datetime(2032, 12, 6, 1, tzinfo=UTC)                                      # 8 pm on the 5th
    ev = SimpleNamespace(kind="gust_max", lat=40.00, lon=-83.05, start=now, end=now + timedelta(days=2))
    d = tmp_path / "watch/runs"
    d.mkdir(parents=True)
    rec = {"places": [{"id": "elm", "lat": 40.01, "lon": -83.05}], "nws_gusts": {"elm": {"2032-12-06": 20.0}}}
    (d / "m20321205T121200Z.json").write_text(json.dumps(rec))
    (d / "m20321205T230000Z.json").write_text(json.dumps(rec | {"nws_gusts": {"elm": {"2032-12-06": 99.0}}}))     # after 8 am: not "then"
    fn = lambda la, lo: {"2032-12-05": 15.0, "2032-12-06": 25.0}  # noqa: E731
    got, gaps = askextra.gusts(ev, "how windy, and has it changed since this morning?", "America/New_York", now, True, fn, tmp_path)
    assert got["days"] == [{"day": "2032-12-05", "ms": 15.0}, {"day": "2032-12-06", "ms": 25.0, "was_ms": 20.0}] and gaps == []
    said = askextra.say({"gusts": got})
    assert "top gust: Sun 5 Dec 34 mph, Mon 6 Dec 56 mph (45 mph this morning)" in said
    away = SimpleNamespace(**{**vars(ev), "lat": 35.0})
    got, gaps = askextra.gusts(away, "changed?", "America/New_York", now, True, fn, tmp_path)
    assert "was_ms" not in got["days"][1] and "wasn't watching" in gaps[0]


def test_a_flood_question_gets_the_tide_gauge(monkeypatch):
    from bb import events
    now = datetime(2032, 12, 5, 12, tzinfo=UTC)
    monkeypatch.setattr(events, "parse", lambda e: SimpleNamespace(kind="gust_max", lat=1.0, lon=2.0, start=now, end=now))
    q = {"question": "Will the road flood at high tide?", "events": [{"variable": "precip_amount", "window": {}}]}
    rows = [{"gaps": []}]
    askextra.add(q, rows, now, water_fn=lambda ev, t: ({"words": "Water peaks around 11 am today, 0.9 ft short of flooding at Elm Harbor."}, []))
    assert rows[0]["water"]["words"].startswith("Water peaks") and "0.9 ft short" in askextra.say(rows[0])


def test_only_what_was_asked_is_pulled_and_a_failure_is_a_gap(monkeypatch):
    from bb import events
    monkeypatch.setattr(events, "parse", lambda e: e)
    q = {"question": "Any chance of snow?", "events": [{"window": {}}]}
    monkeypatch.setattr(events, "parse", lambda e: _ev(datetime(2032, 12, 5, tzinfo=UTC), datetime(2032, 12, 8, tzinfo=UTC)))
    rows = [{"p": 0.3, "gaps": []}]
    askextra.add(q, rows, datetime(2032, 12, 5, tzinfo=UTC), lambda *a: 1 / 0, lambda *a: 1 / 0)
    assert rows == [{"p": 0.3, "gaps": []}]
    q["question"] = "snow odds for each day?"
    askextra.add(q, rows, datetime(2032, 12, 5, tzinfo=UTC), lambda *a: 1 / 0)
    assert rows[0]["gaps"][0].startswith("by_day: ZeroDivisionError") and "by_day" not in rows[0]


def test_amounts_and_days_are_printed():
    row = {"event": "E1", "wording": "Any snow", "p": 0.5, "basis": "ensembles", "amounts": {"noaa": {"p10": 0.0, "p50": 0.0508, "p90": 0.1016}},
           "by_day": [{"day": "2031-03-09", "p": 0.2}, {"day": "2031-03-10", "p": 0.6}]}
    line = chat.odds_lines([row])[1]
    assert "amount: about 2.0 in, most members 0.0 in to 4.0 in" in line and "day by day: Sun 9 Mar 20%, Mon 10 Mar 60%" in line


# ----- the check on a live chat answer --------------------------------------------------------------------------------

def test_a_miss_goes_back_once_and_never_twice(tmp_path):
    rec = {"id": "q-abcdef0101010101", "text": RAIN}
    first = chat._asked_check(rec, "Rain is almost certain (100%).", tmp_path)
    assert "4 inches or more of rain" in first["again"]
    assert chat._asked_check(rec, "Rain is almost certain (100%).", tmp_path) == {}
    assert chat._asked_check({"id": "q-abcdef0101010102", "text": RAIN}, "4 inches of rain or more: 30%.", tmp_path) == {}


# ----- the replay -----------------------------------------------------------------------------------------------------

Q = {"id": "elm", "asked": "Sun 9 Mar 2031", "question": RAIN, "parts": [{"want": "chance", "kind": "rain", "line": "4 inches"}],
     "rows": [{"event": "E1", "wording": "4 inches of rain or more in Elmsworth", "p": 0.3, "basis": "ensembles"}], "text": "",
     "was": {"ok": False, "why": "never gave it", "answer": "Rain is almost certain (100%)."}}


def _root(tmp_path, *qs):
    p = tmp_path / asktest.BANK
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"questions": list(qs)}))
    return tmp_path


def test_offline_finds_each_kind_of_problem():
    assert asktest.offline([Q]) == []
    assert "a person reads" in asktest.offline([Q | {"parts": [{"want": "general"}], "was": None, "text": "rain, 50 degrees, wind"}])[0]
    assert "a person said the opposite" in asktest.offline([Q | {"was": Q["was"] | {"ok": True}}])[0]
    assert "gives the writer nothing for the chance of 4 inches" in asktest.offline([Q | {"rows": []}])[0]


def test_replay_grades_sends_back_once_and_files_the_record(tmp_path):
    root, run, now = _root(tmp_path, Q, Q | {"id": "elm2"}), "t20310105T120000Z", datetime(2032, 12, 5, 12, tzinfo=UTC)
    assert asktest.start(run, now=now, root=root)["questions"] == 2
    d = asktest.folder(run, root)
    assert "Elmsworth: 30%" in (d / "1.md").read_text()
    (d / "1.answer.md").write_text("chief: Rain is almost certain (30%).")
    assert "4 inches" in asktest.check(run, 1, root)["why"]
    (d / "1.answer.md").write_text("chief: 4 inches of rain or more is unlikely (30%).")
    assert asktest.check(run, 1, root)["graded"] == "pass"
    (d / "2.answer.md").write_text("chief: 4 inches of rain or more is at 55%.")
    assert "55" in asktest.check(run, 2, root)["why"]                                # a number no tool printed
    assert asktest.check(run, 2, root)["graded"] == "miss"
    assert "1 of 2" in asktest.finish(run, now, root)["closing"]
    rec = json.loads((root / asktest.RECORDS / f"{run}.json").read_text())
    assert (rec["pass"], rec["good"], rec["first_try"]) == (False, 1, 0)


def test_due_after_a_change_and_not_before(tmp_path, monkeypatch):
    root, now = _root(tmp_path, Q), datetime(2032, 12, 5, 12, tzinfo=UTC)
    monkeypatch.setattr(asktest, "fingerprint", lambda root=None: "a")
    assert asktest.due(now, root) == "never replayed"
    asktest.finish("t20310105T110000Z", now, root)
    assert asktest.due(now + timedelta(days=1), root) is None
    assert asktest.start("t20310106T110000Z", now=now + timedelta(days=1), root=root)["skip"]
    assert asktest.due(now + timedelta(days=30), root)
    monkeypatch.setattr(asktest, "fingerprint", lambda root=None: "b")
    assert "changed" in asktest.due(now + timedelta(days=1), root)


def test_his_own_questions():
    """The real ones, where they are kept (never in the shared copy)."""
    qs = asktest.bank(config.ROOT)
    if not qs:
        pytest.skip("no question bank here")
    assert asktest.offline(qs) == []


def test_the_replay_files_exist():
    from pathlib import Path
    root = Path(asktest.__file__).resolve().parents[1]
    assert [f for f in config.load("askcheck")["replay"]["files"] if not f.startswith("evals/") and not (root / f).exists()] == []



def test_the_watcher_flags_an_answer_that_missed():
    from bb import triage
    rec = {"id": "q-x", "mode": "chat", "action": "ask", "status": "done", "text": RAIN, "answer_md": "Rain is almost certain (100%)."}
    assert [f.kind for f in triage.answer_flaws(rec, "w")] == ["not_answered"]
    assert triage.answer_flaws(rec | {"answer_md": "4 inches of rain or more: 30%."}, "w") == []
    assert triage.answer_flaws(rec | {"done_utc": "2032-12-05T12:00:00Z"}, "w")[0].at == datetime(2032, 12, 5, 12, tzinfo=UTC)      # dated, so a miss already fixed doesn't "come back"
    assert triage.answer_flaws(rec | {"text": "watch Elmsworth"}, "w") == []
    assert [f.kind for f in triage.replay_flaws({"results": [{"ok": False, "question": RAIN, "why": "x"}, {"ok": True}]}, "w")] == ["replay_miss"]


def test_which_days_is_a_day_by_day_question():
    """"""
    for q in ("In Elm Harbor, when over the next 2 weeks will it go below 32 degrees?", "Which nights will it freeze?", "What days next week will be above 50 degrees?",
              "How many days will it rain?", "Over the next ten days, when will it snow?", "chance of gusts each night?"):
        assert any(p["want"] == "daily" for p in askcheck.parts(q)), q
    for q in ("When will it start snowing tonight?", "Will it freeze this weekend?", "What time will the rain stop?"):
        assert not any(p["want"] == "daily" for p in askcheck.parts(q)), q
    ask = "Which nights will it freeze?"
    for a in ("Sun 9 Mar (65%) and Mon 10 Mar (70%) are the likeliest nights to freeze.", "Every night stays above freezing: 5% or less.",
              "A freeze is a coin flip on Fri 14 Mar, at 50%. The other nights are 10% or less."):
        assert askcheck.check(ask, a)["ok"], a
    assert not askcheck.check(ask, "I couldn't get a percent chance for each day, but Friday looks like a freeze.")["ok"]



HIKE = "Should I go hiking near Oakport on Sunday or Monday? Rain, wind and flood risk matter."


def test_what_to_do_is_answered_by_a_call():
    want = [{"want": "advice"}] + [{"want": "about", "kind": k} for k in ("rain", "wind", "flood")]
    assert askcheck.parts(HIKE) == want
    good = "Go Sunday. Rain holds off until 8 pm and the wind is light. Rivers may still flood a trail."
    assert askcheck.check(HIKE, good)["ok"]
    # whether it is a plain call is the reviewer's to read (intent pack Q-4), in either direction: a word list can't tell
    assert askcheck.check(HIKE, "Monday looks like the one for the hike. Rain and wind ease by then, and no river floods.")["ok"]
    assert not askcheck.check(HIKE, "")["ok"]
    assert askcheck.check(HIKE, "Go Sunday. Rain holds off.")["missing"] == [want[2], want[3]]
    assert askcheck.check(HIKE, "Go Sunday. Rain holds off.", details="The wind is light. No river floods.")["ok"]
    # the call comes first; which number comes first after it is the writer's choice, and a second place for the same line needs no repeat
    assert askcheck.check("Is it safe to go hiking, with the flood warning?", "No. An inch of rain or more at Elmsworth on Sunday: 90%. On Monday, at Oakport: unlikely (35%). "
                          "Two rivers will flood.")["ok"]
    assert askcheck.unlabelled("Bring boots. On Monday, at Oakport: unlikely (35%).")
    safe = askcheck.parts("With a flood warning out, is it safe to go hiking?")
    assert safe == [{"want": "advice"}, {"want": "about", "kind": "flood"}]


def test_a_question_of_what_to_do_can_ask_for_odds_too():
    got = askcheck.parts("Should we leave Friday? What are the chances of 4+ inches of rain?")
    assert got == [{"want": "advice"}, {"want": "chance", "kind": "rain", "line": "4 inches"}]
    assert {"want": "chance", "kind": "snow"} in askcheck.parts("Should I leave Friday, and what are the odds of snow?")
    assert not any(p["want"] == "advice" for q in ("Will it be a good beach day?", "Do I need a coat on Saturday?", "Should it snow Friday?") for p in askcheck.parts(q))
    assert "daily" in askextra.wants({"question": HIKE})              # each day's chance is still fetched to decide on


def test_high_winds_are_not_a_temperature():
    assert askcheck.parts("when do the high winds come in Elmsworth?") == [{"want": "timing", "kind": "wind"}]
    assert askcheck.kinds("What is the high tomorrow?") == ["temp"]


def test_the_watcher_reads_the_whole_briefing_and_skips_an_answer_it_cannot_see():
    from bb import triage
    rec = {"id": "q-x", "mode": "full", "action": "ask", "status": "done", "text": HIKE, "answer_md": "The full briefing is ready. Go Sunday, rain bef"}
    assert triage.answer_flaws(rec, "w")
    page = "# Should I go hiking, rain or wind or flood?\n\n**Go Sunday.** Rain holds off.\n\n## Details\n\n- Light wind.\n- No river floods.\n"
    assert triage.answer_flaws(rec, "w", page) == []
    assert triage.answer_flaws(rec, "w", page.replace("- Light wind.\n", ""))        # the title repeats the question; that is no answer
    assert triage.answer_flaws(rec | {"mode": "instant", "answer_md": None}, "w") == []
