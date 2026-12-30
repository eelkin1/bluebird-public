"""bb.desk: the live desk's seat rounds (level 3.5 segment 4)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from bb import config, desk

RUN = "d20261208T162329Z"
CASE = "rdu-freeze-zz"
START = datetime(2026, 12, 12, 0, tzinfo=UTC)


def _w(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj))


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(desk.bbbrief, "roster", lambda: {"ensemble-analyst", "local-analyst", "red-team"})
    monkeypatch.setattr(desk, "pinned_model", lambda seat: {"ensemble-analyst": "sonnet", "local-analyst": "opus",
                                                            "red-team": "claude-fable-5-2"}[seat])
    c = tmp_path / "cases" / CASE
    q = {"case": CASE, "events": [{"id": "E1", "variable": "air_temperature", "statistic": "min",
                                   "threshold": {"op": "<", "units": "K", "value": 273.15},
                                   "place": {"kind": "station", "station": "KRDU", "lat": 35.8776, "lon": -78.7875,
                                             "name": "KRDU"},
                                   "window": {"start_utc": "2026-12-12T00:00:00Z", "end_utc": "2026-12-12T18:00:00Z",
                                              "tz": "America/New_York"}}],
         "seat_questions": {"ensemble-analyst": "q1", "local-analyst": "q2", "mesoscale-analyst": "q3"}}
    _w(c / "question.json", q)
    _w(c / "runs" / RUN / "staff.json", {"seats": [
        {"seat": "ensemble-analyst", "model": "sonnet"}, {"seat": "local-analyst", "model": "opus"},
        {"seat": "red-team", "model": "claude-fable-5-2"}]})
    return c


def memo(seat, rnd, moves, extra=None):
    return {"seat": seat, "round": rnd, "moves": moves, "seat_extra": extra or {}}


def mv(code, mag=1.0, form="degF_shift"):
    return {"event": "E1", "mechanism_code": code, "form": form, "target": "night min", "magnitude": mag,
            "range": [0, 2], "evidence": ["ev1"]}


def test_briefs_add_red_team_question_and_models(case, monkeypatch):
    written = []
    monkeypatch.setattr(desk.bbbrief, "write_brief",
                        lambda c, s, r, root=None: written.append(s) or (config.ROOT / "cases" / c / "runs" / r / "briefs" / f"{s}.md"))
    out = desk.briefs(CASE, RUN)
    assert [o["seat"] for o in out["round_one"]] == ["ensemble-analyst", "local-analyst"]
    assert out["challenge"][0]["seat"] == "red-team" and out["challenge"][0]["model"] is None
    assert out["challenge"][0]["pinned"] == "claude-fable-5-2"      # Fable pin honoured by leaving it out
    # analysts always name their model (charter: model on every spawn), even when it equals the pin
    assert [o["model"] for o in out["round_one"]] == ["sonnet", "opus"]
    q = json.loads((case / "question.json").read_text())
    assert "red-team" in q["seat_questions"] and "accept-provisional.json" in q["seat_questions"]["red-team"]


def test_accept_registered_default_rejects_and_rebutted_novel(case):
    r = case / "runs" / RUN
    _w(r / "memos" / "r1" / "local-analyst.json", memo("local-analyst", 1, [mv("RADIATIONAL_DECOUPLING", -1.0)]))
    _w(r / "memos" / "r1" / "ensemble-analyst.json", memo("ensemble-analyst", 1, [mv("NEW_FOG_LID", 0.5)]))
    _w(r / "memos" / "r1" / "ensemble-analyst.check.json", {"ok": True, "null": False})
    _w(r / "challenge" / "red-team.json", memo("red-team", 1, [], {"move_verdicts": [
        {"seat": "ensemble-analyst", "mechanism_code": "NEW_FOG_LID", "verdict": "rebut", "reason": "no check"}]}))
    acc = desk.build_accept(r, {}, {}, final=True)
    by = {m["mechanism_code"]: m for m in acc["moves"]}
    assert by["RADIATIONAL_DECOUPLING"]["accepted"] is True
    assert by["NEW_FOG_LID"]["accepted"] is False and "rebutted" in by["NEW_FOG_LID"]["reason"]
    acc = desk.build_accept(r, {("local-analyst", "RADIATIONAL_DECOUPLING"): "clouds all night"},
                            {("ensemble-analyst", "NEW_FOG_LID"): "checkable via cloud base"}, final=True)
    by = {m["mechanism_code"]: m for m in acc["moves"]}
    assert by["RADIATIONAL_DECOUPLING"]["accepted"] is False
    assert by["NEW_FOG_LID"]["accepted"] is True and by["NEW_FOG_LID"]["rebutted"] is True


def test_round_two_memo_replaces_round_one_and_invalid_memo_is_null(case):
    r = case / "runs" / RUN
    _w(r / "memos" / "r1" / "local-analyst.json", memo("local-analyst", 1, [mv("RADIATIONAL_DECOUPLING", -1.0)]))
    _w(r / "memos" / "r2" / "local-analyst.json", memo("local-analyst", 2, []))
    _w(r / "memos" / "r1" / "ensemble-analyst.json", memo("ensemble-analyst", 1, [mv("RADIATIONAL_DECOUPLING")]))
    _w(r / "memos" / "r1" / "ensemble-analyst.check.json", {"ok": False, "null": True})
    assert desk.build_accept(r, {}, {}, final=True)["moves"] == []


def test_unregistered_move_is_refused_by_code_not_fatal(case):
    r = case / "runs" / RUN
    _w(r / "memos" / "r1" / "local-analyst.json", memo("local-analyst", 1, [mv("MADE_UP_THING")]))
    (m,) = desk.build_accept(r, {}, {}, final=True)["moves"]
    assert m["accepted"] is False and m["reason"].startswith("refused by code")


def test_scenario_reweight_waits_for_scenarios(case):
    r = case / "runs" / RUN
    _w(r / "memos" / "r1" / "ensemble-analyst.json",
       memo("ensemble-analyst", 1, [mv("RADIATIONAL_DECOUPLING", 1.5, form="scenario_reweight")]))
    (m,) = desk.build_accept(r, {}, {}, final=True)["moves"]
    assert m["accepted"] is False and "scenario code doesn't have" in m["reason"] and "S-under" in m["reason"]


def test_challenge_strips_numbers(case):
    r = case / "runs" / RUN
    _w(r / "challenge" / "red-team.json", memo("red-team", 1, [], {
        "move_verdicts": [{"seat": "local-analyst", "mechanism_code": "RADIATIONAL_DECOUPLING", "verdict": "rebut",
                           "reason": "wind stays 10 kt and 70% cloud; a 2.5°F shift is too big"}],
        "audit": ["All guidance is 18 hours old."], "bust_stories": [{"text": "Low hits 28F if clouds clear."}]}))
    out = desk.challenge(CASE, RUN)
    text = (config.ROOT / out["path"]).read_text()
    body = text.split("## Verdicts", 1)[1]
    assert not any(ch.isdigit() for ch in body.replace("round 2 memo", "")), body
    assert "rebut" in text and "[n]" in text


class Series:
    def __init__(self, init, var, p10, p50, p90):
        self.init, self.lead_h = init, np.arange(1, 100)
        self.values = {f"{var}_p10": np.full(99, p10), f"{var}_p50": np.full(99, p50), f"{var}_p90": np.full(99, p90)}


class FakeCache:
    def __init__(self, station=None, surface=None, arrivals=None):
        self.s = {"station": station, "surface": surface}
        self.arrivals = arrivals or {}

    def newest(self, place, kind):
        return self.s[kind] if place == "krdu" else None


def test_wn3_uses_grid_when_station_misses_window(case):
    init = START - timedelta(hours=40)
    grid = Series(init, "temperature_2m", 271.0, 273.7, 276.0)
    station_short = Series(START - timedelta(hours=120), "station_head_temperature_2m", 270, 271, 272)
    out = desk.wn3(CASE, RUN, cache=FakeCache(station=station_short, surface=grid))
    assert out["gaps"] == [] and out["events"] == [{"event": "E1", "index": 0, "source": "0.1 degree grid"}]
    rec = json.loads((case / "data" / f"{out['ref']}.json").read_text())
    (e,) = rec["data"]["events"]
    assert 0.3 < e["p"] < 0.5 and e["hours"] == 18 and "WeatherNext" in rec["data"]["attribution"]
    assert e["arrived_utc"] is None and e["lead_start_h"] == 40 and len(e["hourly"]) == e["hours"]


def test_wn3_arrival_time_grid_uses_bigquery(case):
    init = START - timedelta(hours=40)
    grid = Series(init, "temperature_2m", 271.0, 273.7, 276.0)
    t0 = int(init.timestamp())
    out = desk.wn3(CASE, RUN, cache=FakeCache(surface=grid, arrivals={t0: [t0 + 5 * 3600, t0 + 7 * 3600]}))
    (e,) = json.loads((case / "data" / f"{out['ref']}.json").read_text())["data"]["events"]
    assert e["arrived_utc"] == (init + timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_wn3_gap_outside_fetch_places(case):
    q = json.loads((case / "question.json").read_text())
    # KBOS joined the fetch places in level 4.4a (JC-139); Denver is still outside them
    q["events"][0]["place"] = {"kind": "station", "station": "KDEN", "lat": 39.86, "lon": -104.67, "name": "KDEN"}
    (case / "question.json").write_text(json.dumps(q))
    out = desk.wn3(CASE, RUN, cache=FakeCache())
    assert out["events"] == [] and "fetched only for" in out["gaps"][0]


def test_spawn_model_red_team_on_opus_is_passed(monkeypatch):
    monkeypatch.setattr(desk, "pinned_model", lambda seat: "claude-fable-5-2")
    assert desk.spawn_model("red-team", "opus") == {"model": "opus"}


# ---- level 4.4b: the Wildcard ------------------------------------------------------------------

def test_wildcard_is_a_challenge_seat_with_its_own_question(case, monkeypatch):
    monkeypatch.setattr(desk.bbbrief, "roster", lambda: {"ensemble-analyst", "local-analyst", "red-team", "wildcard"})
    monkeypatch.setattr(desk, "pinned_model", lambda seat: {"wildcard": "sonnet"}.get(seat, "opus"))
    _w(case / "runs" / RUN / "staff.json", {"seats": [{"seat": "local-analyst", "model": "opus"},
                                                       {"seat": "red-team", "model": "opus"},
                                                       {"seat": "wildcard", "model": "sonnet"}]})
    monkeypatch.setattr(desk.bbbrief, "write_brief",
                        lambda c, s, r, root=None: config.ROOT / "cases" / c / "runs" / r / "briefs" / f"{s}.md")
    out = desk.briefs(CASE, RUN)
    assert [o["seat"] for o in out["round_one"]] == ["local-analyst"]
    assert sorted(o["seat"] for o in out["challenge"]) == ["red-team", "wildcard"]
    q = json.loads((case / "question.json").read_text())
    assert "S-other" in q["seat_questions"]["wildcard"] and "worst case" in q["seat_questions"]["wildcard"]


def test_every_wildcard_move_needs_the_chief(case):
    r = case / "runs" / RUN
    _w(r / "challenge" / "wildcard.json", memo("wildcard", 1, [mv("CAD_COLD_BIAS", -1.0), mv("NEW_FZDZ_WARM_TOP", -0.5)]))
    _w(r / "challenge" / "red-team.json", memo("red-team", 1, [], {"move_verdicts": []}))
    by = {m["mechanism_code"]: m for m in desk.build_accept(r, {}, {}, final=True)["moves"]}
    assert by["CAD_COLD_BIAS"]["accepted"] is False and by["CAD_COLD_BIAS"]["seat"] == "wildcard"
    assert by["NEW_FZDZ_WARM_TOP"]["accepted"] is False and "Chief" in by["NEW_FZDZ_WARM_TOP"]["reason"]
    assert desk.build_accept(r, {}, {("wildcard", "CAD_COLD_BIAS"): "damming is in the obs"},
                             final=True)["moves"][0]["accepted"] is True
    by = {m["mechanism_code"]: m for m in desk.build_accept(
        r, {}, {("wildcard", "NEW_FZDZ_WARM_TOP"): "soundings show the warm top"}, final=True)["moves"]}
    assert by["NEW_FZDZ_WARM_TOP"]["accepted"] is True
    # before the challenge closes (provisional), the Wildcard hasn't spoken
    assert all(m["seat"] != "wildcard" for m in desk.build_accept(r, {}, {}, final=False)["moves"])


def test_challenge_file_carries_the_wildcards_candidates_without_numbers(case):
    r = case / "runs" / RUN
    _w(r / "challenge" / "red-team.json", memo("red-team", 1, [], {"move_verdicts": []}))
    _w(r / "challenge" / "wildcard.json", memo("wildcard", 1, [], {
        "s_other": [{"mechanism": "Freezing drizzle under a cloud top near -8C.", "signpost": "12Z soundings by 3 pm"}],
        "worst_case": "Glaze on walkways by 2 am with 0.05 in of ice."}))
    out = desk.challenge(CASE, RUN)
    text = (config.ROOT / out["path"]).read_text()
    part = text.split("## Outside the main story", 1)[1]
    assert out["wildcard_memo"] and "Freezing drizzle" in part and "Reasonable worst case" in part
    assert not any(ch.isdigit() for ch in part.replace("round 2 memo", "")), part
    assert text.rstrip().endswith("exactly why).")       # the hand-back instruction stays last


def test_factsheet_reads_the_wildcards_worst_case(tmp_path):
    from bb import factsheet
    r = tmp_path / "run"
    assert factsheet._wild(r) is None
    _w(r / "challenge" / "wildcard.json", memo("wildcard", 1, [], {"worst_case": "Glaze by dawn.", "s_other": []}))
    assert factsheet._wild(r)["worst_case"] == "Glaze by dawn."
    _w(r / "challenge" / "wildcard.check.json", {"ok": False, "null": True})
    assert factsheet._wild(r) is None


def test_weathernext_is_named_when_it_reaches_only_part_of_the_window(case):
    """"""
    from bb import skeleton
    q = json.loads((case / "question.json").read_text())
    q["events"][0]["window"]["end_utc"] = (START + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (case / "question.json").write_text(json.dumps(q))
    grid = Series(START - timedelta(hours=10), "temperature_2m", 271.0, 273.7, 276.0)
    grid.values["temperature_2m_p50"][60] = 270.0
    out = desk.wn3(CASE, RUN, cache=FakeCache(surface=grid))
    assert out["events"] == [] and out["reach"] == 1
    (r,) = json.loads((case / "data" / f"{out['ref']}.json").read_text())["data"]["reach"]
    assert 2 <= len(r["nights"]) <= 4 and r["nights"][r["far"]]["p50_k"] == 270.0
    text, code = skeleton.build(CASE, RUN, wn3_ref=out["ref"])
    below = text.split(skeleton.FOLD)[1]
    assert "Google's WeatherNext 3 reaches" in below and f"{out['ref']}.reach.0.nights.{r['far']}.p50_k|degF" in below
    assert "Includes Google DeepMind WeatherNext 3 data" in below and sum("WeatherNext" in c for c in code) == 2
