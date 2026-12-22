"""Level 3.1 segment 2: memo and question schemas and their checker.

The valid memo is the Agent Manual's example memo, read from the Manual itself so the schema
can never drift from the contract the seats are taught.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from bb import memo as bbmemo
from bb import question as bbq
from bb import schemalite

ROOT = Path(__file__).resolve().parents[2]
FIX = Path(__file__).parent / "fixtures" / "memo"


def manual_example() -> dict:
    text = (ROOT / "docs" / "plan" / "agent-manual" / "00-overview-and-desk-standards.md").read_text()
    contract = text[text.index("## The memo contract"):]
    block = re.search(r"```json\n(.*?)\n```", contract, re.S).group(1)
    return json.loads(block)


@pytest.fixture
def m() -> dict:
    return manual_example()


@pytest.fixture
def q() -> dict:
    return json.loads((FIX / "question-boston.json").read_text())


def test_manual_example_memo_is_valid(m, q):
    assert bbmemo.check(m) == []
    assert bbmemo.check(m, question=q) == []


def test_desk_standards_copy_has_the_same_example(m):
    text = (ROOT / "knowledge" / "desk-standards.md").read_text()
    block = re.search(r"```json\n(.*?)\n```", text[text.index("## The memo contract"):], re.S)
    assert json.loads(block.group(1)) == m


def test_question_fixture_is_valid(q):
    assert bbq.check(q) == []


def _errs(m, **kw):
    return " | ".join(bbmemo.check(m, **kw))


@pytest.mark.parametrize("mutate, expect", [
    (lambda m: m["moves"].extend([m["moves"][0]] * 2), "more than 3 items"),
    (lambda m: m["moves"][0].update(form="vibes_shift"), "is not one of"),
    (lambda m: m["moves"][1].pop("range"), "missing required field 'range'"),
    (lambda m: m["events"][0]["judgment"].update(label="judgment"), "must be '[judgment]'"),
    (lambda m: m["events"][0]["judgment"].update(p=0.0), "must be above 0"),
    (lambda m: m["events"][0]["judgment"].update(p=1), "must be below 1"),
    (lambda m: m.update(round=3), "is not one of"),
    (lambda m: m.update(issued_utc="15 Dec 14:05"), "does not match"),
    (lambda m: m["moves"][0].update(evidence=["ev9"]), "unknown eid"),
    (lambda m: m["moves"][0].update(magnitude=2.5), "outside its own range"),
    (lambda m: m["moves"][0].update(range=[2.0, 1.0]), "low end above high end"),
    (lambda m: m["moves"][0].update(event="E2"), "no_basis"),
    (lambda m: m["events"][1].update(basis_refs=["ens-0007"]), "no basis refs"),
    (lambda m: m["evidence"][2].update(ref="ens-0007"), "judgment evidence has ref null"),
    (lambda m: m["evidence"][0].update(ref=None), "must cite a ref"),
    (lambda m: m["evidence"][1].update(eid="ev1"), "duplicate eid"),
    (lambda m: m["evidence"][0].update(text="{{ref:ens-0007}} of members"), "malformed placeholder"),
    (lambda m: m.update(bottom_line="About {{ 35% }} chance."), "malformed placeholder"),
    (lambda m: m["moves"][0].update(mechanism_code="track weight"), "does not match"),
    (lambda m: m.update(seat="Local Analyst"), "does not match"),
])
def test_broken_memos_are_rejected(m, mutate, expect):
    mutate(m)
    assert expect in _errs(m)


def test_round_two_memo_with_ratings_and_revision_is_valid(m):
    m.update(round=2, revision="Held the track move because the 12Z members kept the inside cluster.")
    m["ratings"] = [{"eid": "ev1", "scenario": "S1", "rating": "consistent"},
                    {"eid": "ev2", "scenario": "S-other", "rating": "neutral"}]
    assert bbmemo.check(m) == []


def test_seat_extra_carries_seat_additions(m):
    m["seat_extra"] = {"night_type": "wedge", "nws_office_view": "BOX key messages ..."}
    assert bbmemo.check(m) == []


def test_question_cross_checks(m, q):
    m2 = copy.deepcopy(m)
    m2["case"] = "2027-01-10-kville"
    assert "question is" in _errs(m2, question=q)
    m3 = copy.deepcopy(m)
    m3["events"].append({"id": "E7", "basis_refs": []})
    assert "not framed" in _errs(m3, question=q)
    q2 = copy.deepcopy(q)
    del q2["seat_questions"]["local-analyst"]
    assert "was not asked" in _errs(m, question=q2)


def test_registered_mechanisms(m):
    assert "not registered" in _errs(m, registered={"CAD_EROSION_LATE"})
    assert bbmemo.check(m, registered={"TRACK_CLUSTER_WEIGHT"}) == []  # NEW_* passes


def test_extract_from_seat_messages(m):
    raw = json.dumps(m)
    assert bbmemo.extract(raw) == m
    assert bbmemo.extract(f"Here is my memo.\n```json\n{json.dumps(m, indent=1)}\n```\nDone.") == m
    assert bbmemo.extract(f"Memo follows: {raw}  -- end") == m
    with pytest.raises(bbmemo.NoMemo):
        bbmemo.extract("I could not finish.")


def test_extract_takes_the_last_object(m):
    first = dict(m, bottom_line="draft")
    assert bbmemo.extract(f"{json.dumps(first)}\nRevised:\n{json.dumps(m)}") == m


@pytest.mark.parametrize("mutate, expect", [
    (lambda q: q["events"].extend(q["events"][:2]), "more than 4 items"),
    (lambda q: q["events"][1].update(id="E1"), "duplicate event id"),
    (lambda q: q["events"][0]["window"].update(end_utc="2026-12-18T00:00Z"), "ends before it starts"),
    (lambda q: q["events"][0]["place"].pop("station"), "names its station"),
    (lambda q: q["events"][1]["place"].pop("waypoints"), "lists its waypoints"),
    (lambda q: q["events"][0]["threshold"].update(units="in"), "is not one of"),
    (lambda q: q.update(tier="briefing"), "is not one of"),
    (lambda q: q.update(seat_questions={}), "asks at least one seat"),
    (lambda q: q["seat_questions"].update({"Red Team": "?"}), "not a seat name"),
    (lambda q: q["events"][0].pop("verifying_source"), "verifying_source"),
])
def test_broken_questions_are_rejected(q, mutate, expect):
    mutate(q)
    assert expect in " | ".join(bbq.check(q))


def test_quick_tier_may_ask_no_seat(q):
    q.update(tier="quick", seat_questions={}, events=q["events"][:1])
    assert bbq.check(q) == []


def test_schemalite_refuses_unknown_keywords():
    with pytest.raises(schemalite.SchemaError):
        schemalite.check({}, {"type": "object", "oneOf": []})


def _subschemas(s):
    yield s
    for key in ("properties", "$defs"):
        for sub in s.get(key, {}).values():
            yield from _subschemas(sub)
    for key in ("items", "additionalProperties"):
        if isinstance(s.get(key), dict):
            yield from _subschemas(s[key])


def test_schemas_use_only_supported_keywords():
    for name in ("memo.v1.json", "question.json"):
        for sub in _subschemas(schemalite.load(name)):
            assert set(sub) <= schemalite.KNOWN, (name, set(sub) - schemalite.KNOWN)


def test_cli_exit_codes(tmp_path, m):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(m))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(dict(m, round=5)))
    run = lambda *a: subprocess.run([sys.executable, "-m", "bb.memo", "check", *a],
                                    cwd=ROOT, capture_output=True, text=True)
    assert run(str(good), "--question", str(FIX / "question-boston.json")).returncode == 0
    r = run(str(bad))
    assert r.returncode == 1 and json.loads(r.stdout)["ok"] is False
    assert run(str(tmp_path / "missing.json")).returncode == 2
    r = subprocess.run([sys.executable, "-m", "bb.question", "check", str(FIX / "question-boston.json")],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0


def test_bb_output_hex_refs_are_accepted(m):
    # bb.output names records by a 12-hex content hash; placeholders may add a path.
    m["events"][0]["basis_refs"] = ["3fa2c19e07bd"]
    m["evidence"][0].update(ref="3fa2c19e07bd", text="{{ref:3fa2c19e07bd.rows.3|pct}} of members stay above freezing.")
    assert bbmemo.check(m) == []


def test_question_check_refuses_a_case_with_nothing_to_number():
    """JC-93: a case whose events the code can't number is refused at intake (the team used to
    convene and fail); one numbered event is enough, the rest are 'words_only'."""
    import copy
    from pathlib import Path as _P
    from bb import question as bbq
    q = json.loads((_P(__file__).parent / "fixtures" / "memo" / "question-boston.json").read_text())
    assert bbq.check(q) == [] and len(bbq.unnumbered(q)) == 1          # E2 precip type on a route
    only = copy.deepcopy(q)
    only["events"] = [e for e in q["events"] if e["id"] == "E2"]
    assert any("no event has a code number" in e for e in bbq.check(only))


# ---- strict only where code consumes it (desk reliability segment 4) ----------------------------

def _repairs(m):
    return m.get("seat_extra", {}).get("checker_repairs", [])


def test_rain_a_ratings_label_slip_is_repaired_not_nulled(m):
    """"""
    m.update(round=2, revision="Held.")
    m["ratings"] = [{"eid": "ev1", "scenario": "E1", "rating": "consistent"},
                    {"eid": "ev2", "scenario": "S1", "rating": "neutral"}]
    moves = json.dumps(m["moves"])
    assert bbmemo.check(m) == []
    assert m["ratings"] == [{"eid": "ev2", "scenario": "S1", "rating": "neutral"}]
    assert json.dumps(m["moves"]) == moves and "dropped 1 invalid item(s) from ratings" in _repairs(m)


@pytest.mark.parametrize("mutate, says", [
    (lambda m: m.update(confidence="high"), "unexpected field 'confidence'"),
    (lambda m: m["ratings"].append({"eid": "ev1", "scenario": "S1", "rating": "consistent"}), "round two only"),
    (lambda m: m.update(round=2), "placeholder revision"),
    (lambda m: m.update(bottom_line="x" * 700), "cut bottom_line"),
    (lambda m: m["gaps"].extend(["g"] * 12), "cut gaps"),
    (lambda m: m["lessons"].append({"nope": 1}), "from lessons"),
    (lambda m: m["evidence"].extend([dict(m["evidence"][2], eid=f"ev{i}") for i in range(4, 10)]),
     "uncited evidence"),
])
def test_lenient_fields_are_repaired_with_a_note(m, mutate, says):
    mutate(m)
    assert bbmemo.check(m) == [], says
    assert any(says in r for r in _repairs(m)), _repairs(m)


def test_cited_evidence_and_moves_stay_strict(m):
    m["evidence"][0]["kind"] = "rumour"
    assert "is not one of" in _errs(m)


def test_repaired_memo_is_valid_on_a_second_check(m):
    m.update(round=2, confidence="x")
    assert bbmemo.check(m) == []
    assert bbmemo.check(copy.deepcopy(m)) == []
