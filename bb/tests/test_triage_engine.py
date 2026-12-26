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


@pytest.mark.parametrize("what", ["engine_unscored", "engine_behind", "engine_behind_off", "engine_source"])
def test_each_finding_has_a_bin(what):
    assert what in config.load("triage")["bins"]
