""""""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import config, triage
from bb.tests.test_triage_expected import Refs

REF = "origin/claude/engine"
NOW = datetime(2027, 1, 20, 11, 47, tzinfo=timezone.utc)                # 6:47 am in New York; that day's numbers are in since 5:53 am


def branch(days=20, settled=20, wrong=(), **last):
    out = {}
    for i in range(days):
        d = NOW - timedelta(days=i)
        out[f"days/{d:%Y%m%d}.json"] = json.dumps({"made": f"{d:%Y-%m-%d}T10:53:00Z", "wrong": list(wrong) if i < 3 else []})
    for i in range(days - settled, days):
        d = NOW - timedelta(days=i)
        out[f"settled/{d:%Y%m%d}T1055.json"] = json.dumps({"owed": [], "empty": [], "than_blend": {"rain": {"pct": 7.0, "mornings": 14}}} | (last if i == days - settled else {}))
    return {REF: out}


def flaws(files, now=NOW):
    return triage.engine_flaws(now, Refs(files), triage.settings())


def test_a_healthy_engine_files_nothing():
    assert flaws(branch()) == [] and flaws({}) == []


def test_a_scoring_step_that_left_no_record_is_filed_once_it_is_late():
    f = branch(settled=19)                                                                 # this morning's is missing
    assert flaws(f, NOW.replace(hour=11, minute=10)) == []                                 # 17 minutes after the numbers: still running
    got = flaws(f)
    assert [x.kind for x in got] == ["engine_unscored"] and "20270120" in got[0].detail


def test_mornings_from_before_the_record_existed_are_not_owed_one():
    first = datetime(2026, 12, 26, 13, tzinfo=timezone.utc)
    assert flaws({REF: {"days/20261226.json": json.dumps({"made": "2026-12-26T10:53:00Z", "wrong": []})}}, first) == []


def test_unscored_or_empty_mornings_are_filed():
    got = flaws(branch(owed=["20270108", "20270109"], empty=["low"]))
    assert [x.kind for x in got] == ["engine_unscored"] * 2 and "20270108" in got[0].detail and "low" in got[1].detail


def test_a_morning_whose_lessons_were_lost_is_filed():
    got = flaws(branch(lost=["20270119"]))
    assert [x.kind for x in got] == ["engine_unscored"] and "20270119" in got[0].detail and "never saved" in got[0].detail


def test_two_weeks_behind_the_blend_is_filed_and_is_his_to_decide_only_when_the_switch_is_on(monkeypatch):
    behind = {"high": {"pct": -0.4, "mornings": 14}, "rain": {"pct": 3.0, "mornings": 14}}
    got = flaws(branch(than_blend=behind))
    assert [x.kind for x in got] == ["engine_behind_off"] and "high" in got[0].detail
    assert flaws(branch(than_blend={"high": {"pct": -0.4, "mornings": 13}})) == []         # two weeks, not less
    real = config.load
    monkeypatch.setattr(config, "load", lambda n: real(n) | {"switches": {"rain": False, "heavy": False, "temps": True}} if n == "engine" else real(n))
    assert [x.kind for x in flaws(branch(than_blend=behind))] == ["engine_behind"]
    assert config.load("triage")["bins"]["engine_behind"] == "his"


def test_a_source_wrong_three_mornings_running_is_filed():
    got = flaws(branch(wrong=["gfs"]))
    assert [x.kind for x in got] == ["engine_source"] and "gfs" in got[0].detail


def scored(n, now=NOW, who="scored", late=(), saved=(), kind="rain", tag=None):
    """"""
    f = branch(settled=20)
    days = [f"{datetime(2026, 12, 26) + timedelta(days=i):%Y%m%d}" for i in range(n)]
    for d in days:
        name = f"days/{d}.json" if tag is None else f"second/{d}-{tag(d)}.json"
        f[REF][name] = json.dumps({"made": f"{d[:4]}-{d[4:6]}-{d[6:]}T{'13:10' if d in late else '10:53'}:00Z", "wrong": []})
    f[REF] |= {f"verdict/{s}.json": "{}" for s in saved}
    last = sorted(p for p in f[REF] if p.startswith("settled/"))[-1]
    f[REF][last] = json.dumps({"made": f"{now - timedelta(minutes=50):%Y-%m-%dT%H:%M:%SZ}", "owed": [], "empty": [], who: {kind: days}})
    return f


def test_ten_scored_mornings_without_a_saved_verdict_are_filed():
    got = flaws(scored(10))
    assert [x.kind for x in got] == ["engine_verdict"] and "verdict/towns-rain.json" in got[0].detail and "10 mornings" in got[0].detail
    assert config.load("triage")["bins"]["engine_verdict"] == "broken"
    assert flaws(scored(9)) == [] and flaws(scored(10, saved=["towns-rain"])) == [] and len(flaws(scored(10, saved=["towns-temps"]))) == 1
    assert flaws(scored(10, late=["20261228"])) == [] and len(flaws(scored(11, late=["20261228"]))) == 1          # a morning saved after 7:00 doesn't count
    early = NOW.replace(day=11)
    assert not [x for x in flaws(scored(10, early), early) if x.kind == "engine_verdict"]
    assert flaws(scored(10), NOW - timedelta(minutes=40)) == []                                                   # the scoring has only just finished


def test_the_second_versions_verdict_is_watched_by_its_own_count():
    tag = lambda d: "without" if d < "20261228" else "with"      # noqa: E731
    assert [x.kind for x in flaws(scored(16, who="second", kind="temps", tag=tag))] == ["engine_verdict"]
    assert flaws(scored(15, who="second", kind="temps", tag=tag)) == [] and flaws(scored(20, who="second", kind="rain", tag=tag)) == []


@pytest.mark.parametrize("what", ["engine_unscored", "engine_verdict", "engine_behind", "engine_behind_off", "engine_source", "sameday_missing"])
def test_each_finding_has_a_bin(what):
    assert what in config.load("triage")["bins"]


# ----- the same-day numbers ---------------------------------------------------------------------------------------------------------
def today(moments=range(6), wrong=(), said=True, **last):
    f = {f"today/20270119-{n}.json": json.dumps({"made": "2027-01-19T12:33:00Z", "wrong": list(wrong) if n > 2 else [], "why": {} if said else {"high": "the HRRR: not posted in time"}, "places": [{"name": "x", "high": [1, 2, 3]} if said else {"name": "x"}]}) for n in moments}
    return {REF: f | {"sameday/20270119T105800.json": "{}", "sameday/20270120T105800.json": json.dumps({"failed": [], "owed": [], "score": {"high": {"days": 20, "than_blend": 8.0}}} | last)}}


def told(files, now=NOW):
    return [(x.kind, x.detail) for x in triage.sameday_flaws(now, Refs(files), triage.settings())]


def test_a_healthy_day_of_same_day_numbers_files_nothing_and_nothing_is_asked_before_its_first_day():
    assert told(today()) == []
    assert told({REF: {}}, datetime(2026, 12, 28, 12, tzinfo=timezone.utc)) == []


@pytest.mark.parametrize("files, kind, says", [
    (today(moments=[0, 1, 2, 4, 5]), "sameday_missing", "16:27"), (today(moments=range(1, 6)), "sameday_missing", "6:15 am ET"), (today(said=False), "sameday_missing", "not posted in time"),
    (today(wrong=["hrrr"]), "engine_source", "hrrr"), (today(failed=["lesson: OSError: x"]), "engine_unscored", "lesson"), (today(lost=["20270110-2", "20270119-4"]), "sameday_missing", "20270119-4"), (today(owed=["20270108"]), "engine_unscored", "20270108"),
    (today(score={"high": {"days": 20, "than_blend": -1.0}}), "engine_behind_off", "behind")])
def test_each_same_day_fault_is_one_finding(files, kind, says):
    (k, d), = told(files)
    assert k == kind and says in d


def test_a_morning_that_left_no_record():
    f = today()
    f[REF] = {k: v for k, v in f[REF].items() if not k.startswith("sameday/")} | {"sameday/20270117T105800.json": "{}"}
    (k, d), = told(f)
    assert k == "engine_unscored" and "20270117" in d
