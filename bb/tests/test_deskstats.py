"""bb.deskstats: the level 3.5 scorecard, on a synthetic copy of what a live briefing commits."""

import json
from pathlib import Path

import pytest

from bb import config, deskstats


def _w(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(obj, list):
        path.write_text("".join(json.dumps(o) + "\n" for o in obj))
    else:
        path.write_text(json.dumps(obj))


def make_case(root: Path, cid: str, tier="full", asked="2026-12-10T18:41:05Z", quick_ok="2026-12-10T18:42:07Z",
              sess_in="2026-12-10T18:40:55Z", fire="2026-12-10T18:42:26Z", sess_desk="2026-12-10T18:42:30Z",
              published="2026-12-10T18:58:00Z", sent="2026-12-10T18:58:20Z", first_ok=False, sid="a"):
    c = root / "cases" / cid
    _w(c / "question.json", {"case": cid, "tier": tier, "asked_utc": asked, "question": "q?"})
    _w(c / "phase.json", {"history": [{"phase": "framed", "run_id": f"i{sid}", "at_utc": asked},
                                      {"phase": "published", "run_id": f"d{sid}", "at_utc": published}]})
    _w(c / "runs" / f"i{sid}" / "lint.jsonl", [{"utc": "2026-12-10T18:41:50Z", "quick": True, "ok": False},
                                               {"utc": quick_ok, "quick": True, "ok": True}])
    _w(c / "runs" / f"d{sid}" / "lint.jsonl", [{"utc": published, "quick": False, "ok": first_ok},
                                               {"utc": published, "quick": False, "ok": True}])
    _w(c / "runs" / f"d{sid}" / "baseline_inputs.json", {"partial": False})
    _w(c / "data" / f"{sid}1.json", {"command": "bb wn3 point", "retrieved_utc": "2026-12-10T18:50:00Z"})
    _w(c / "data" / f"{sid}2.json", {"command": "bb ens", "retrieved_utc": "2026-12-10T18:50:10Z"})
    _w(c / "data" / f"{sid}3.json", {"command": "bb ens", "retrieved_utc": "2026-12-09T00:00:00Z"})  # older case work
    _w(root / "ops" / "runs" / "fires" / f"i{sid}.jsonl", [{"ok": True, "utc": fire}])
    _w(root / "alerts" / f"brief-{cid}-d{sid}.json", {"sent_utc": sent})
    for name, ts, tok in ((f"{sid}-in", sess_in, 100), (f"{sid}-desk", sess_desk, 1000)):
        _w(root / "ops" / "runs" / "sessions" / f"{name}.json", {"session_id": name, "ts": ts})
        _w(root / "ops" / "runs" / "usage" / f"{name}.json",
           {"session_id": name, "by_model": {"claude-opus-5-5": {}}, "totals": {"input_tokens": tok, "output_tokens": tok}})
    _w(root / "ops" / "runs" / "audit" / f"{sid}-desk.jsonl",
       [{"decision": "denied", "agent_type": "local-analyst"}, {"decision": "denied", "agent_type": None},
        {"decision": "ran", "agent_type": "red-team"}])


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    return tmp_path


def test_case_stats_reads_every_record(root):
    make_case(root, "bos-snow-20261210")
    c = deskstats.case_stats("bos-snow-20261210")
    assert c["quick_take_s"] == 72                 # 18:40:55 session start -> 18:42:07 clean quick lint
    assert c["push_s"] == 954                      # 18:42:26 hand-off -> 18:58:20 sent
    assert c["lint_first_try"] is False
    assert c["sessions"]["intake"]["session_id"] == "a-in" and c["sessions"]["desk"]["session_id"] == "a-desk"
    assert c["seat_refusals"] == {"local-analyst": 1}
    assert c["tools"] == {"bb ens": 1, "bb wn3 point": 1}
    assert c["notes"] == []


def test_missing_session_falls_back_to_asked_and_says_so(root):
    make_case(root, "c1", sess_in="2026-12-10T17:00:00Z")
    c = deskstats.case_stats("c1")
    assert c["quick_take_s"] == 62 and c["notes"]


def test_tier_tokens_sum_intake_and_desk(root):
    make_case(root, "c1")
    t = deskstats.tier_tokens([deskstats.case_stats("c1")])
    assert t == {"full": [{"case": "c1", "input_tokens": 1100, "output_tokens": 1100}]}


def _cfg(ratings, e16=None):
    base = config.load("deskstats")
    return base | {"ratings": ratings, "e16": e16 or {"case": None, "before_pct": None, "after_pct": None}}


def _stats(root, monkeypatch, ratings, e16=None, quick=("18:42:07", "18:42:07", "18:44:30")):
    tiers = ["full", "standard", "quick"]
    for i, (q, tier) in enumerate(zip(quick, tiers)):
        make_case(root, f"c{i}", tier=tier, quick_ok=f"2026-12-10T{q}Z", sid=f"s{i}",
                  sess_in="2026-12-10T18:40:55Z", first_ok=(i != 0))
    monkeypatch.setattr(deskstats, "_cfg", lambda: _cfg(ratings, e16))
    cases = [deskstats.case_stats(f"c{i}") for i in range(3)]
    return {r["bar"].split(" ")[0]: r["status"] for r in deskstats.bars(cases)}


def test_bars_pending_until_rated(root, monkeypatch):
    st = _stats(root, monkeypatch, [])
    assert st["rating"] == "PENDING" and st["usage"] == "PENDING"
    assert st["quick"] == "PASS"                   # median of 72, 72, 215 s
    assert st["bb"] == "PASS" and st["full"] == "PASS"


def test_rating_needs_both_votes(root, monkeypatch):
    both = [{"case": "c0", "standin": 4, "helpful": True}, {"case": "c1", "standin": 5, "helpful": True},
            {"case": "c2", "standin": 2, "helpful": False}]
    assert _stats(root, monkeypatch, both)["rating"] == "PASS"
    # Each vote is counted on its own (JC-81 wording): 2 of 3 each, not necessarily the same two.
    split = [{"case": "c0", "standin": 4, "helpful": False}, {"case": "c1", "standin": 5, "helpful": True},
             {"case": "c2", "standin": 3, "helpful": True}]
    assert _stats(root, monkeypatch, split)["rating"] == "PASS"
    one_helpful = [{"case": "c0", "standin": 4, "helpful": False}, {"case": "c1", "standin": 5, "helpful": True},
                   {"case": "c2", "standin": 4, "helpful": False}]
    assert _stats(root, monkeypatch, one_helpful)["rating"] == "FAIL"


def test_usage_partial_once_three_tiers_and_e16(root, monkeypatch):
    st = _stats(root, monkeypatch, [], e16={"case": "c0", "before_pct": 41, "after_pct": 44})
    assert st["usage"] == "PARTIAL"


def test_slow_quick_takes_fail(root, monkeypatch):
    assert _stats(root, monkeypatch, [], quick=("18:44:00", "18:43:30", "18:42:00"))["quick"] == "FAIL"


def test_desk_session_right_after_asked_is_never_the_intake(root):
    make_case(root, "c9", asked="2026-12-10T16:49:20Z", sess_in="2026-12-10T16:49:12Z",
              quick_ok="2026-12-10T16:49:54Z", fire="2026-12-10T16:50:15Z", sess_desk="2026-12-10T16:50:20Z")
    c = deskstats.case_stats("c9")
    assert c["sessions"]["intake"]["session_id"] == "a-in" and c["quick_take_s"] == 42
