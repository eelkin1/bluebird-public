"""Quick debate (level R1 follow-up F1): the real seats argue on the case as it stands; code runs the turns."""
import json
import shutil
from datetime import datetime, timezone

import pytest

from bb import cards, config, debate, requests

CASE, RUN = "rdu-freeze-20261211-2", "d20261208T165031Z"
NOW = datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc)
DRUN = "r20261216T080000Z"


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(config.ROOT / "cases" / CASE, tmp_path / "cases" / CASE)
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "registry.jsonl").write_text("")
    monkeypatch.setenv("BLUEBIRD_MEMO_DIR", str(tmp_path / "memos"))
    return tmp_path


def _take(root, kind="argue", seats=("local-analyst", "ensemble-analyst"), rounds=None, rid="q-deb001"):
    t = {"case": CASE, "run": RUN, "seats": list(seats), "kind": kind}
    if rounds:
        t["rounds"] = rounds
    line = json.dumps({"v": 1, "id": rid, "text": "Does the dry air really win on Friday?", "door": "app",
                       "mode": "debate", "action": "ask", "target": t})
    out = requests.take(DRUN, line, NOW, root)
    assert out["do"] == "answer" and out["mode"] == "debate"
    return rid


def _say(root, seat, aid, text, refs=("cases/x/briefing.md",)):
    d = root / "memos" / "s1"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{seat}-{aid}.txt").write_text("My turn.\n" + json.dumps({"seat": seat, "text": text,
                                                                    "evidence_refs": list(refs)}))


def _next(root, rid, **kw):
    return debate.next_step(DRUN, rid, NOW, root, **kw)


def test_parse_debate_mode():
    r = requests.parse(json.dumps({"text": "argue it", "mode": "debate",
                                   "target": {"case": "c1", "seats": ["red-team"], "kind": "argue", "rounds": 3}}), NOW)
    assert r["mode"] == "debate" and r["target"]["rounds"] == 3
    assert requests.parse(json.dumps({"text": "argue it", "mode": "debate"}), NOW)["mode"] == "known"


def test_frame_refuses_what_it_cannot_debate(root):
    rec = {"id": "q-x00001", "text": "t", "target": {"case": CASE, "run": RUN, "seats": ["local-analyst"],
                                                      "kind": "argue"}}
    with pytest.raises(ValueError, match="two seats"):
        debate.frame(rec, DRUN, NOW, root)
    rec["target"]["seats"] = ["local-analyst", "mesoscale-analyst"]
    with pytest.raises(ValueError, match="didn't work on that briefing"):
        debate.frame(rec, DRUN, NOW, root)
    rec["target"].update(seats=["local-analyst", "red-team"], kind="cross")
    with pytest.raises(ValueError, match="takes one seat"):
        debate.frame(rec, DRUN, NOW, root)
    rec["target"].update(kind="argue", rounds=9)
    st = debate.frame(rec, DRUN, NOW, root)
    assert st["rounds"] == 3 and len(st["plan"]) == 7 and st["plan"][-1] == {"n": 7, "who": "chief", "role": "close"}
    rec["target"] = {"case": "nope", "seats": [], "kind": "argue"}
    with pytest.raises(ValueError, match="pick a briefing"):
        debate.frame(rec, DRUN, NOW, root)


def test_plans():
    assert [s["who"] for s in debate.plan("cross", ["red-team"], 2)] == ["chief", "red-team", "chief", "red-team", "chief"]
    assert debate.plan("chat", ["local-analyst"], 2) == [{"n": 1, "who": "local-analyst", "role": "turn"}]


def test_a_full_argue_runs_turn_by_turn_and_never_changes_a_number(root):
    rid = _take(root, rounds=1)
    out = _next(root, rid)
    assert out["do"] == "spawn" and out["seat"] == "local-analyst"
    assert out["brief"] == f"cases/{CASE}/debates/{rid}/1-local-analyst.md"
    brief = (root / out["brief"]).read_text()
    assert "Does the dry air really win on Friday?" in brief and "Ensemble Analyst" in brief and "No commands" in brief
    marker = json.loads((root / debate.MARKER).read_text())
    assert marker == {"id": rid, "case": CASE, "started_utc": "2026-12-16T08:00:00Z"}
    _say(root, "local-analyst", "a1", "Dry air wins: the dew points stay low and the sky clears after midnight.")
    out = _next(root, rid, agents={"local-analyst": "a1"})
    assert out["do"] == "write_cards"
    card = json.loads((root / out["batch"]).read_text())["writes"][0]["data"]
    assert card["card_id"] == f"replies/{rid}/reply" and card["payload"]["status"] == "working"
    assert card["payload"]["debate"]["turns"][0]["status"] == "ok"
    out = _next(root, rid)
    assert out["do"] == "spawn" and out["seat"] == "ensemble-analyst"
    assert "Dry air wins" in (root / out["brief"]).read_text()          # the debate so far
    _say(root, "ensemble-analyst", "a2", "Too sure: half the members keep the cloud deck in.")
    assert _next(root, rid, agents={"ensemble-analyst": "a2"})["do"] == "write_cards"
    out = _next(root, rid)
    assert out["do"] == "chief" and out["role"] == "close"
    f = root / out["file"]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"text": "They agree the air is dry; they split on the cloud. Fresh runs would settle it.",
                             "recheck": "yes", "reason": "the cloud deck timing"}))
    out = _next(root, rid, chief_file=f)
    assert out["do"] == "finish" and out["commit_paths"][-1] == f"cases/{CASE}/debates"
    assert out["closing"].startswith("Quick debate: Local Analyst vs Ensemble Analyst. They agree")
    assert len(out["closing"]) <= requests.PUSH_CAP
    rec = json.loads(requests.find(rid, root).read_text())
    assert rec["status"] == "done" and rec["answer_md"].startswith("Quick debate: Local Analyst vs Ensemble Analyst")
    d = rec["debate"]
    assert [t["seat"] for t in d["turns"]] == ["local-analyst", "ensemble-analyst", "chief"]
    assert d["chief_call"]["recheck"] == "yes" and d["followup"]["mode"] == "live"
    assert d["followup"]["target"]["seats"] == ["local-analyst", "ensemble-analyst"]
    assert not (root / debate.MARKER).exists()
    assert _next(root, rid)["already"] is True


def test_a_made_up_number_is_sent_back_once_then_held(root):
    rid = _take(root, kind="chat", seats=("local-analyst",))
    out = _next(root, rid)
    _say(root, "local-analyst", "a1", "It drops to 17 degrees, I'm sure.")
    out = _next(root, rid, agents={"local-analyst": "a1"})
    assert out["do"] == "resume" and "17" in out["message"]
    out = _next(root, rid, agents={"local-analyst": "a1"})        # same bad reply again
    assert out["do"] == "write_cards"
    st = json.loads(debate.state_path(CASE, rid, root).read_text())
    assert st["turns"][0]["status"] == "held" and "17" not in st["turns"][0]["text"]
    out = _next(root, rid)
    assert out["do"] == "finish"                                     # a seat chat has no close


def test_a_bad_target_fails_with_a_reply(root):
    rid = _take(root, seats=("local-analyst",))
    out = _next(root, rid)
    assert out["do"] == "failed" and "two seats" in out["error"]
    assert json.loads(requests.find(rid, root).read_text())["status"] == "failed"


def test_cross_asks_through_the_chief(root):
    rid = _take(root, kind="cross", seats=("red-team",), rounds=1)
    out = _next(root, rid)
    assert out["do"] == "chief" and out["role"] == "question"
    f = root / out["file"]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"text": "What in the data makes you doubt the dry air?"}))
    out = _next(root, rid, chief_file=f)
    assert out["do"] == "spawn" and out["seat"] == "red-team"
    assert "What in the data makes you doubt the dry air?" in (root / out["brief"]).read_text()


def test_card_contract():
    st = {"case": "c", "run": "d", "kind": "argue", "seats": ["a"], "rounds": 1, "status": "working",
          "plan": [{"n": 1, "who": "a", "role": "turn"}, {"n": 2, "who": "chief", "role": "close"}],
          "names": {"a": "A", "chief": "Chief"}, "turns": [], "chief_call": None, "followup": None}
    v = debate.card_view(st)
    assert set(v) == {"case", "run", "kind", "seats", "rounds", "status", "turns_total", "turns", "chief_call",
                      "followup"} and v["turns_total"] == 1
    assert cards  # the reply card carries it under payload.debate (test above)


def test_ask_the_team_skips_seats_with_nothing_to_argue(root):
    """"""
    rec = {"id": "q-x00002", "text": "Is Sunday night the one to watch?",
           "target": {"case": CASE, "run": RUN, "kind": "argue", "rounds": 2,
                      "seats": ["local-analyst", "ensemble-analyst", "scout", "standards-editor"]}}
    st = debate.frame(rec, DRUN, NOW, root)
    assert {p["who"] for p in st["plan"]} == {"local-analyst", "ensemble-analyst", "chief"}
    rec["target"]["seats"] = ["local-analyst", "scout"]
    with pytest.raises(ValueError, match="two seats"):
        debate.frame(rec, DRUN, NOW, root)


def test_a_long_debate_still_fits_the_reply_cap():
    """"""
    seats = ["mesoscale-analyst", "ensemble-analyst", "local-analyst", "red-team"]
    names = {s: s.replace("-", " ").title() for s in seats}
    turns = [{"n": i + 1, "seat": seats[i % 4], "role": "turn", "status": "ok",
              "text": ("The trough is weak and the air is dry, so flurries are likelier than an inch. " * 10).strip()}
             for i in range(8)]
    st = {"kind": "argue", "seats": seats, "names": names, "turns": turns,
          "chief_call": {"text": "Hold at the baseline.", "recheck": "no"}}
    text = debate.answer_md(st)
    assert len(text) <= requests.ANSWER_CAP
    assert text.startswith("Quick debate: Mesoscale Analyst vs") and "**Chief:** Hold at the baseline." in text
    assert text.count("\n- **") == 8 and "…" in text
    short = dict(st, turns=turns[:2])
    assert "…" not in debate.answer_md(short)
