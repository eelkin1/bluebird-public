"""bb.newjobs and bb.failsigns: the forecasters' new jobs (engine plan, thread 5; JC-NJ-1 to 6). Offline."""

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import assemble, brief, config, desk, failsigns, newjobs, rehearse, staff

UTC, RUN = timezone.utc, "d20261208T165031Z"
NIGHT = {"start_utc": "2026-12-12T00:00:00Z", "end_utc": "2026-12-12T18:00:00Z", "tz": "America/New_York"}
RDU = {"kind": "station", "station": "KRDU", "lat": 35.8776, "lon": -78.7875, "name": "Raleigh-Durham airport (KRDU)"}
LOW = {"id": "E1", "variable": "air_temperature", "statistic": "min", "threshold": {"op": "<", "units": "K", "value": 273.15}, "place": RDU, "window": NIGHT,
       "wording": "KRDU drops below freezing", "verifying_source": "KRDU"}
GUST = LOW | {"id": "E2", "variable": "wind_gust", "statistic": "max", "threshold": {"op": ">=", "units": "m/s", "value": 20.1}, "wording": "gusts of 45 mph"}
Q = {"case": "rdu-x", "asked_utc": "2026-12-08T16:49:20Z", "events": [LOW, GUST]}
USED = {"nbm_day": {"E1": {"town": {"days": [{"engine": "used"}]}}}}
JOBS = {"movers": ["local-analyst", "mesoscale-analyst"], "failure_seats": ["red-team", "wildcard"]}
SIGN = {"what": "temperature", "is": "stays above", "line": 38, "at": "KGSO", "place": "Greensboro airport", "from_utc": "2026-12-12T03:00:00Z", "until_utc": "2026-12-12T06:00:00Z"}
FAIL = {"event": "E1", "how": "cloud from the west holds the night above freezing", "sign": SIGN, "do": "leave the pipes alone and look again at 6 am"}


def memo(**sign):
    return {"seat_extra": {"failure": FAIL | {"sign": SIGN | sign}}}


@pytest.fixture()
def on(monkeypatch):
    """The switch on, everywhere it is read."""
    real = config.load
    monkeypatch.setattr(config, "load", lambda name: real(name) | {"enabled": True} if name == "newjobs" else real(name))


# ----- off ---------------------------------------------------------------------------------------------------------------------
def test_it_is_off_in_the_repo_and_leaves_no_file(tmp_path):
    assert config.load("newjobs")["enabled"] is False
    assert newjobs.start(tmp_path, Q) is None and not list(tmp_path.iterdir())
    assert newjobs.section(Q, "local-analyst", None, {}) == "" and failsigns.collect(tmp_path, Q, None) == []


def test_kville_never_gets_them(on, tmp_path):
    assert newjobs.on(Q) and not newjobs.on(Q, True) and not newjobs.on(Q | {"night_desk": True}) and not newjobs.on(Q | {"case": "kville-20270115"})


# ----- who may change which number ------------------------------------------------------------------------------------------------
def test_only_numbers_the_trained_code_made_are_closed():
    assert assemble.closed(Q, {}) == {} and assemble.closed(Q, {"nbm_day": {"E1": {"town": {"days": [{}]}}}}) == {}
    assert list(assemble.closed(Q, USED)) == ["E1"]                       # never the gusts
    rain = LOW | {"variable": "precip_amount", "statistic": "total", "threshold": {"op": ">=", "units": "m", "value": 0.00254}}
    made = lambda p: assemble.closed({"events": [rain]}, {"nbm_day": {"E1": {"engine": {"p": p}}}})  # noqa: E731
    assert list(made(0.4)) == ["E1"] and made(None) == {}                 # None: the Blend stood in for it


def test_a_long_window_is_the_codes_only_when_it_made_every_day():
    days = lambda *x: {"town": {"days": [{"engine": "used"} if u else {} for u in x]}}  # noqa: E731
    assert assemble.by_engine(days(1)) and assemble.by_engine(days(1, 1, 1)) and not assemble.by_engine(days(1, 1, 0)) and not assemble.by_engine(days(0))
    assert not assemble.by_engine(days()) and not assemble.by_engine({}) and not assemble.by_engine(None)


def _run(tmp_path, inputs=USED, jobs=None):
    r = tmp_path / "cases" / "rdu-x" / "runs" / RUN
    (r / "memos" / "r1").mkdir(parents=True)
    (tmp_path / "cases" / "rdu-x" / "question.json").write_text(json.dumps(Q))
    (r / "baseline_inputs.json").write_text(json.dumps(inputs))
    if jobs:
        (r / "jobs.json").write_text(json.dumps(jobs))
    mv = lambda ev: {"event": ev, "mechanism_code": "RADIATIONAL_DECOUPLING", "form": "degF_shift", "target": "low", "magnitude": -2.0}  # noqa: E731
    for s in ("local-analyst", "ensemble-analyst"):
        (r / "memos" / "r1" / f"{s}.json").write_text(json.dumps({"seat": s, "moves": [mv("E1"), mv("E2")]}))
    return r


def test_a_closed_number_is_refused_up_front_even_against_the_chief(tmp_path):
    key = ("local-analyst", "RADIATIONAL_DECOUPLING")
    acc = desk.build_accept(_run(tmp_path), {}, {key: "I insist"}, final=True)
    got = {(m["seat"], m["event"]): (m["accepted"], m.get("closed")) for m in acc["moves"]}
    assert got[("local-analyst", "E1")] == (False, True) == got[("ensemble-analyst", "E1")]
    assert got[("local-analyst", "E2")] == (True, None) == got[("ensemble-analyst", "E2")]
    assert list(acc["closed"]) == ["E1"]


def test_with_the_new_jobs_only_two_forecasters_change_numbers(tmp_path):
    acc = desk.build_accept(_run(tmp_path, {}, JOBS), {}, {}, final=True)
    assert {(m["seat"], m["event"]) for m in acc["moves"] if m["accepted"]} == {("local-analyst", "E1"), ("local-analyst", "E2")}
    assert "closed" not in acc


def test_with_nothing_marked_accept_is_what_it_was(tmp_path):
    acc = desk.build_accept(_run(tmp_path, {}), {}, {}, final=True)
    assert set(acc) == {"moves", "notes"} and all(m["accepted"] and "closed" not in m for m in acc["moves"])


# ----- the briefs -----------------------------------------------------------------------------------------------------------------
def test_each_forecaster_is_told_its_own_job():
    shut = assemble.closed(Q, USED)
    text = {s: newjobs.section(Q, s, JOBS, shut) for s in ("local-analyst", "ensemble-analyst", "red-team", "wildcard", "scout")}
    assert "the number for E1" in text["local-analyst"] and "E2 is open" in text["local-analyst"]
    assert "leave `moves` empty" in text["ensemble-analyst"] and "leave `moves` empty" not in text["local-analyst"]
    assert all("seat_extra.failure" in text[s] for s in ("red-team", "wildcard")) and text["red-team"] != text["wildcard"]
    assert "seat_extra.failure" not in text["local-analyst"] and text["scout"] == ""


def test_a_closed_number_is_told_even_with_the_new_jobs_off():
    """"""
    shut = assemble.closed(Q, USED)
    for s in ("local-analyst", "ensemble-analyst", "wildcard"):
        assert "the number for E1" in newjobs.section(Q, s, None, shut) and newjobs.section(Q, s, None, {}) == ""


def test_a_trial_can_close_the_number(tmp_path):
    import shutil
    from bb import evalcase, evalrun
    for d in ("evals", "config"):
        (tmp_path / d).mkdir()
    shutil.copytree(evalcase.frozen_root(config.ROOT) / "rdu-freeze-tonight", evalcase.frozen_root(tmp_path) / "rdu-freeze-tonight")
    got = evalrun.setup("rdu-freeze-tonight", "local-analyst", root=tmp_path, new_jobs=True, closed=True)
    text = (tmp_path / got["brief"]).read_text()
    assert "Trained code makes the number for E1" in text and "is open" not in text
    assert json.loads((tmp_path / "evals" / "active.json").read_text())["closed"] == ["E1"]


def test_the_example_in_the_ask_can_be_read():
    q = {"asked_utc": "2027-01-07T12:00:00Z", "events": [LOW | {"window": NIGHT | {"start_utc": "2027-01-09T00:00:00Z", "end_utc": "2027-01-09T13:00:00Z"}}]}
    x, why = failsigns.read({"seat_extra": {"failure": json.loads(failsigns.ask(q, "red-team").split("`{")[1].split("}`")[0].join("{}"))}}, q)
    assert why is None and x["sign"]["place"]["asos"] == "GSO"


def test_a_brief_carries_the_job_and_no_note_on_changes_that_cant_count(tmp_path):
    r = _run(tmp_path, {}, JOBS)
    q = Q | {"seat_questions": {"local-analyst": "?", "ensemble-analyst": "?"}}
    text = lambda s: brief.render(q, s, RUN, tmp_path / "cases")  # noqa: E731
    assert "scenario_reweight" in text("local-analyst") and "scenario_reweight" not in text("ensemble-analyst")
    assert "## Your job on this case" in text("ensemble-analyst")
    (r / "jobs.json").unlink()
    assert "scenario_reweight" in text("ensemble-analyst") and "Your job" not in text("ensemble-analyst")


def test_the_ensemble_analyst_rests_on_a_quiet_morning_only_when_on(on):
    q = Q | {"tier": "full", "playbook": "overnight_low"}
    assert "ensemble-analyst" in staff.staff(q, p_base=[0.5], quiet=True)["rested"]
    assert "ensemble-analyst" not in staff.staff(q, p_base=[0.5])["rested"]


def test_the_ensemble_analyst_works_quiet_mornings_while_off():
    assert "ensemble-analyst" not in staff.staff(Q | {"tier": "full", "playbook": "overnight_low"}, p_base=[0.5], quiet=True)["rested"]


# ----- reading a sign -------------------------------------------------------------------------------------------------------------
def test_a_sign_is_read_in_si_and_told_with_codes_numbers():
    x, why = failsigns.read(memo(), Q)
    assert why is None and x["sign"]["line"] == pytest.approx(276.483, abs=1e-3)
    assert failsigns.words(x["sign"]) == "the temperature at Greensboro airport staying above 38°F between 10 pm on Friday and 1 am ET on Saturday"
    at_event = failsigns.read(memo(at="E1", what="gust", **{"is": "reaches"}), Q)[0]["sign"]
    assert failsigns.words(at_event).startswith("gusts at Raleigh-Durham airport reaching 38 mph or more between")
    assert failsigns.words(failsigns.read(memo(what="sky", **{"is": "cloudy"}), Q)[0]["sign"]).startswith("clouds over Greensboro airport between")
    assert failsigns.words(failsigns.read(memo(what="warning", at="E1", line="flood"), Q)[0]["sign"]).startswith("a flood warning from the Weather Service for Raleigh")


@pytest.mark.parametrize("bad, why", [
    ({"until_utc": "2026-12-12T16:00:00Z"}, "too late"), ({"from_utc": "2026-12-09T00:00:00Z"}, "hours don't work"),
    ({"from_utc": "2026-12-12T07:00:00Z"}, "hours don't work"), ({"from_utc": "2026-12-08T09:00:00Z", "until_utc": "2026-12-08T12:00:00Z"}, "already over"),
    ({"at": "Greensboro"}, "place"), ({"what": "fog"}, "read"), ({"line": "low"}, "read"), ({"is": "wobbles"}, "no such reading"),
    ({"at": "KRDU", "is": "drops to", "line": 31}, "the event itself"), ({"at": "E1", "is": "drops to", "line": 32}, "the event itself"),
    ({"at": "E1", "is": "stays below", "line": 32}, "the event itself"),
    ({"what": "rain", "is": "drops to"}, "no such reading"), ({"what": "warning", "line": "flood"}, "place")])
def test_a_sign_code_cant_use_leaves_the_words(bad, why):
    x, no = failsigns.read(memo(**bad), Q)
    assert why in no and x["sign"] is None and x["how"] == FAIL["how"]


def test_gusts_that_stay_above_the_line_are_the_event_itself():
    gusts = lambda **s: failsigns.read({"seat_extra": {"failure": FAIL | {"event": "E2", "sign": SIGN | {"what": "gust"} | s}}}, Q)  # noqa: E731
    assert "the event itself" in gusts(**{"at": "E2", "is": "stays above", "line": 46})[1]
    assert gusts(**{"at": "E2", "is": "stays above", "line": 30})[1] is None and gusts(**{"at": "KGSO", "is": "stays above", "line": 46})[1] is None


def test_what_isnt_a_failure_is_left_out():
    for extra in ({}, {"failure": "cloud"}, {"failure": []}, {"failure": FAIL | {"event": "E7"}}, {"failure": FAIL | {"how": " "}}):
        assert failsigns.read({"seat_extra": extra}, Q)[0] is None
    assert failsigns.read({}, Q)[0] is None and failsigns.read({"seat_extra": {"failure": [FAIL]}}, Q)[1] is None


# ----- which one the briefing shows ----------------------------------------------------------------------------------------------
def _file(r, seat, failure):
    (r / "challenge").mkdir(exist_ok=True)
    (r / "challenge" / f"{seat}.json").write_text(json.dumps({"seat": seat, "seat_extra": {"failure": failure}}))


def test_a_sign_code_can_check_comes_first(tmp_path):
    r = _run(tmp_path, {}, JOBS)
    _file(r, "red-team", FAIL | {"sign": None})
    _file(r, "wildcard", FAIL)
    assert [x["seat"] for x in failsigns.collect(r, Q, JOBS)] == ["wildcard", "red-team"]
    _file(r, "red-team", FAIL)
    assert [x["seat"] for x in failsigns.collect(r, Q, JOBS)] == ["red-team", "wildcard"]
    _file(r, "red-team", FAIL | {"event": "E2"})
    assert [x["seat"] for x in failsigns.collect(r, Q, JOBS)] == ["wildcard", "red-team"]


# ----- did it show ----------------------------------------------------------------------------------------------------------------
def rep(h, **k):
    return {"t": datetime(2026, 12, 12, tzinfo=UTC) + timedelta(hours=h), "temp_k": 280.0, "dew_k": 270.0, "wind_ms": 2.0, "gust_ms": None, "sky": "CLR", "precip_m": 0.0} | k


def test_signs_are_looked_up_in_the_airports_reports():
    warm = [rep(h) for h in range(2, 8)]
    s = failsigns.read(memo(), Q)[0]["sign"]
    assert failsigns.showed(s, warm) is True
    assert failsigns.showed(s, [rep(h, temp_k=270.0 if h == 5 else 280.0) for h in range(2, 8)]) is False
    assert failsigns.showed(s, [rep(3)]) is None and failsigns.showed(s, []) is None                    # too little to say
    sky = lambda how: failsigns.read(memo(what="sky", **{"is": how}), Q)[0]["sign"]  # noqa: E731
    cloud = [rep(h, sky="FEW OVC") for h in range(2, 8)]
    assert failsigns.showed(sky("cloudy"), cloud) and not failsigns.showed(sky("clear"), cloud) and failsigns.showed(sky("clear"), warm)
    wet = [rep(h, precip_m=0.0051 if h == 5 else 0.0) for h in range(2, 8)]
    rain = lambda how, x: failsigns.read(memo(what="rain", line=x, **{"is": how}), Q)[0]["sign"]  # noqa: E731
    assert failsigns.showed(rain("reaches", 0.2), wet) and not failsigns.showed(rain("reaches", 0.3), wet) and failsigns.showed(rain("stays below", 0.1), warm)
    gust = failsigns.read(memo(what="gust", line=30, **{"is": "reaches"}), Q)[0]["sign"]
    assert failsigns.showed(gust, warm) is False and failsigns.showed(gust, warm + [rep(5.5, gust_ms=15.0)]) is True


def test_a_sign_is_settled_once_after_its_hours(tmp_path):
    r = _run(tmp_path, {}, JOBS)
    _file(r, "red-team", FAIL)
    failsigns.collect(r, Q, JOBS)
    args, yes = (tmp_path / "cases", tmp_path / "ledger"), lambda x, now: {"status": "verified", "hit": True}
    t = lambda h: datetime(2026, 12, 12, h, tzinfo=UTC)  # noqa: E731

    def down(x, now):
        raise OSError("down")
    assert failsigns.run(t(5), "m1", *args, look=yes) == [] == failsigns.run(t(12), "m1", *args, look=down)
    assert failsigns.run(t(12), "m1", *args, dry=True, look=yes) and not failsigns.recorded(args[1])
    assert [x["key"] for x in failsigns.run(t(12), "m2", *args, look=yes)] == [f"rdu-x:{RUN}:red-team"]
    assert failsigns.run(t(12), "m3", *args, look=yes) == []


def test_the_verdict_waits_for_enough_briefings_and_misses():
    row = lambda missed, sign: {"missed": missed, "sign": sign}  # noqa: E731
    few = [row(True, True)] * 4 + [row(False, False)] * 60
    assert failsigns.judge(few)["ready"] is False and failsigns.judge([])["ready"] is False
    good = [row(True, True)] * 4 + [row(True, False)] + [row(False, False)] * 30 + [row(False, True)] * 5
    assert failsigns.judge(good) == {"briefings": 40, "misses": 5, "ready": True, "sign_on_misses": 0.8, "sign_on_the_rest": 0.143, "keep": True}
    assert failsigns.judge([row(True, False)] * 6 + [row(False, True)] * 34)["keep"] is False


def test_a_miss_is_the_wrong_side_of_even(tmp_path, monkeypatch):
    r = _run(tmp_path, {}, JOBS)
    _file(r, "red-team", FAIL)
    failsigns.collect(r, Q, JOBS)
    failsigns.run(datetime(2026, 12, 13, tzinfo=UTC), "m", tmp_path / "cases", tmp_path / "ledger", look=lambda x, now: {"status": "verified", "hit": True})
    (r / "assembled.json").write_text(json.dumps({"events": [{"event": "E1", "p_team": 0.7}]}))
    from bb import ledger
    for hit in (True, False):
        monkeypatch.setattr(ledger, "read", lambda root, hit=hit: [{"kind": "outcome_event", "event": "rdu-x:E1", "status": "verified", "hit": hit}])
        (p,) = failsigns.pairs(tmp_path / "cases", tmp_path / "ledger")
        assert p["sign"] is True and p["missed"] is (not hit)


# ----- a whole briefing with everything on, through the real driver, hook, check and page ------------------------------------------
def test_a_whole_briefing_with_the_new_jobs_on(on, monkeypatch):
    sc = copy.copy(next(s for s in rehearse.SCENARIOS if s.id == "freeze-friday"))
    seen = {}
    real = rehearse._hook

    def hook():
        mod = real()
        route = mod.route

        def with_failure(seat, text, *a):
            if seat == "red-team":
                i = text.index("{")
                d, end = json.JSONDecoder().raw_decode(text, i)
                d.setdefault("seat_extra", {})["failure"] = FAIL
                text = text[:i] + json.dumps(d) + text[end:]
            return route(seat, text, *a)
        mod.route = with_failure
        return mod
    monkeypatch.setattr(rehearse, "_hook", hook)

    def look(root, sc, run):
        r = root / "cases" / sc.case / "runs" / run
        seen.update({n: (r / n).read_text() for n in ("briefing.md", "factsheet.md", "draft.md", "accept.json", "failures.json", "assembled.json")},
                    brief=(r / "briefs" / "red-team.md").read_text())
    monkeypatch.setattr(assemble, "by_engine", lambda day: True)      # the recorded case has no town curve to mark
    sc.checks = [*sc.checks, look]
    got = rehearse.run_one(sc)
    assert got["pass"], got["problems"]
    assert "**How this could go wrong:**" in seen["briefing.md"]
    assert "The first sign would be the temperature at Greensboro airport staying above 38°F between 10 pm on Friday and 1 am ET on Saturday." in seen["briefing.md"]
    assert "seat_extra.failure" in seen["brief"]
    e = json.loads(seen["assembled.json"])["events"][0]
    assert e["p_team"] == e["p_base"] and not any(m["accepted"] for m in json.loads(seen["accept.json"])["moves"])
    assert "Nobody changes these numbers" in seen["factsheet.md"] and "How this could go wrong" in seen["factsheet.md"]
    assert "held back" not in seen["briefing.md"]


# ----- the trial and the verdict -----------------------------------------------------------------------------------------------------
def test_a_trial_says_whether_the_new_job_was_done():
    from bb import evalrun
    assert evalrun.new_job_done(memo(), "red-team", Q)["pass"] and not evalrun.new_job_done(memo(line="low"), "red-team", Q)["pass"]
    assert evalrun.new_job_done({"moves": []}, "ensemble-analyst", Q)["pass"] and not evalrun.new_job_done({"moves": [1]}, "ensemble-analyst", Q)["pass"]


def test_the_daily_check_raises_the_result_once_it_is_ready(monkeypatch, tmp_path):
    from bb import doctor
    monkeypatch.setattr(failsigns, "pairs", lambda *a: [{"missed": i < 6, "sign": i < 3} for i in range(40)])
    assert doctor.check_failure_signs(tmp_path) == []                                   # switched off
    c = config.load("newjobs")
    monkeypatch.setattr(failsigns, "cfg", lambda: c | {"enabled": True})
    (f,) = doctor.check_failure_signs(tmp_path)
    assert "50% of 6 missed" in f.detail and "the job stays" in f.fix
    monkeypatch.setattr(failsigns, "cfg", lambda: c | {"enabled": True, "judge": c["judge"] | {"decided": "2027-03-01"}})
    assert doctor.check_failure_signs(tmp_path) == []
