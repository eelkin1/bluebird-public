"""bb.whatifs and bb.seatmeter (level P2, JC-FR-4). Offline."""

import json
from datetime import datetime, timezone

from bb import seatmeter, skillq, whatifs

GOOD = {"kind": "gust", "at": "E1", "line": 60, "start_utc": "2026-12-24T23:00:00Z", "end_utc": "2026-12-25T06:00:00Z", "p": 0.12, "text": "late burst"}


def test_items_are_read_in_si_and_bad_ones_dropped():
    warn = dict(GOOD, kind="warning", line="flood", p=0.4)
    bad = [dict(GOOD, p=1.5), dict(GOOD, end_utc="2026-12-24T00:00:00Z"), dict(GOOD, kind="fog"), "text", dict(GOOD, line="lots"),
           dict(GOOD, start_utc="2026-12-24T23:00:00"), dict(warn, line="fog")]
    got = whatifs.read({"seat_extra": {"checkable": bad + [GOOD, warn]}})
    assert [(x["kind"], x["line"]) for x in got] == [("gust", 26.8224), ("warning", "flood")]
    assert whatifs.read({"seat_extra": {"checkable": "none"}}) == [] and whatifs.read({}) == []


def _case(root, items):
    c = root / "cases" / "morning-x"
    (c / "runs" / "d1" / "challenge").mkdir(parents=True)
    (c / "question.json").write_text(json.dumps({"asked_utc": "2026-12-23T11:00:00Z", "events": [{"id": "E1", "place": {"name": "A", "lat": 40.0, "lon": -83.0}}]}))
    (c / "runs" / "d1" / "challenge" / "wildcard.json").write_text(json.dumps({"seat": "wildcard", "seat_extra": {"checkable": items}}))


def test_settled_once_when_over_and_retried_when_a_source_is_down(tmp_path):
    _case(tmp_path, [GOOD, dict(GOOD, at="E9")])                 # E9 is not an event of the case
    args = (tmp_path / "cases", tmp_path / "ledger")
    before, after = (datetime(2026, 12, d, 12, tzinfo=timezone.utc) for d in (24, 26))
    yes = lambda x: {"status": "verified", "hit": True, "value": 27.0, "source": "s"}  # noqa: E731

    def down(x):
        raise OSError("down")
    assert whatifs.run(before, "m1", *args, settle=yes) == [] and whatifs.run(after, "m1", *args, settle=down) == []
    got = whatifs.run(after, "m2", *args, settle=yes)
    assert [(r["key"], r["hit"], r["p"]) for r in got] == [("morning-x:d1:W1", True, 0.12)]
    assert whatifs.run(after, "m3", *args, settle=yes) == []


def test_only_the_wildcard_is_asked():
    q = {"case": "morning-20261224", "events": [{"id": "E1"}]}
    assert "seat_extra.checkable" in skillq.own_section(q, "wildcard") and "checkable" not in skillq.own_section(q, "red-team")
    example = skillq.own_section(q, "wildcard").split("Example: `")[1].split("`")[0]
    assert whatifs.read({"seat_extra": {"checkable": [json.loads(example)]}})


def test_seats_used_names_the_exact_model_and_cost(tmp_path):
    t = tmp_path / "s1.jsonl"
    sub = tmp_path / "s1" / "subagents"
    sub.mkdir(parents=True)
    line = {"type": "assistant", "timestamp": "2026-12-23T11:20:00Z",
            "message": {"id": "m1", "model": "claude-opus-5-6", "usage": {"input_tokens": 5, "output_tokens": 7}}}
    (sub / "agent-abc.jsonl").write_text(json.dumps(line) + "\n" + json.dumps(dict(line, timestamp="2026-12-23T11:26:00Z")) + "\n")
    got = seatmeter.measure({"local-analyst": "abc", "red-team": "gone", "scout": "../x"}, t)
    la = got["local-analyst"]
    assert la["models"]["claude-opus-5-6"]["output_tokens"] == 7 and la["models"]["claude-opus-5-6"]["messages"] == 1
    assert la["minutes"] == 6.0 and len(la["instructions"]) == 12
    assert "gap" in got["red-team"] and "gap" in got["scout"]
    assert seatmeter.main(["--case", "no-such-case", "--run", "d1"]) == 1        # a failure is a code, never a crash
