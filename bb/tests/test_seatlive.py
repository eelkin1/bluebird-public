"""Live "dig deeper" (level R1 segment 15): bb.seatlive frames a re-run of a briefing with the pressed seats."""
import json
import shutil
from datetime import datetime, timezone

import pytest

from bb import config, deskroom, question, requests, seatlive

CASE, RUN = "rdu-freeze-20261211-2", "d20261208T165031Z"
BEFORE = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)      # before Friday night's window


def _root(tmp_path):
    shutil.copytree(config.ROOT / "cases" / CASE, tmp_path / "cases" / CASE)
    return tmp_path


def _rec(kind="chat", seats=("local-analyst",), text="Has the HRRR come in? I still think it freezes."):
    return requests.parse(json.dumps({"v": 1, "id": "q-live01", "text": text, "door": "app", "mode": "live",
                                      "target": {"case": CASE, "run": RUN, "seats": list(seats), "kind": kind}}), BEFORE)


def test_frame_a_new_case_that_presses_the_seat(tmp_path):
    root = _root(tmp_path)
    got = seatlive.frame(_rec(), "r20261209T150000Z", BEFORE, root)
    q, fl = got["question"], got["follows"]
    assert q["case"] == "rdu-freeze-20261211-3" and q["tier"] == "standard" and q["events"][0]["id"] == "E1"
    sq = q["seat_questions"]
    assert "red-team" not in sq                                        # bb.desk writes it for the new run
    la = sq["local-analyst"]
    assert "Has the HRRR come in?" in la and "Radiational decoupling -1.5 °F" in la and "still hold" in la
    assert sq["ensemble-analyst"].startswith("For Friday night at KRDU")   # unpressed seats keep their question
    assert question.check(q) == []
    assert (fl["case"], fl["run"], fl["seats"], fl["kind"]) == (CASE, RUN, ["local-analyst"], "chat")


def test_argue_and_cross_bring_the_other_side(tmp_path):
    root = _root(tmp_path)
    q = seatlive.frame(_rec("argue", ("local-analyst", "ensemble-analyst")), "r1", BEFORE, root)["question"]
    assert "The Ensemble Analyst argued against you" in q["seat_questions"]["local-analyst"]
    q = seatlive.frame(_rec("cross", ("chief", "local-analyst")), "r1", BEFORE, root)["question"]
    assert "the Red Team's verdict" in q["seat_questions"]["local-analyst"]


def test_refuses_what_it_cannot_dig_into(tmp_path):
    root = _root(tmp_path)
    with pytest.raises(ValueError, match="already over"):
        seatlive.frame(_rec(), "r1", datetime(2026, 12, 15, tzinfo=timezone.utc), root)
    bad = dict(_rec(), target={"case": "nope", "run": "", "seats": [], "kind": "chat"})
    with pytest.raises(ValueError, match="no case"):
        seatlive.frame(bad, "r1", BEFORE, root)


def test_live_without_a_case_is_a_full_ask():
    rec = requests.parse(json.dumps({"text": "dig deeper", "mode": "live"}), BEFORE)
    assert rec["mode"] == "full"
    assert _rec()["mode"] == "live"


def test_the_update_names_what_it_follows(tmp_path):
    root = _root(tmp_path)
    (root / "cases" / "rdu-freeze-20261211-3" / "runs").mkdir(parents=True)
    fl = seatlive.frame(_rec(), "r1", BEFORE, root)["follows"]
    seatlive.write_follows("rdu-freeze-20261211-3", fl, root)
    assert seatlive.follows_of("rdu-freeze-20261211-3", root)["run"] == RUN
    assert deskroom.room(CASE, RUN, root)["follows"] is None
