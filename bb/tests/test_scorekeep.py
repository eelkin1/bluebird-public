"""The Scorekeeper's morning job (level 5.3 segments 9 and 11, JC-188): brief, reply by agent id, lines filed."""

import pytest
from pathlib import Path
import json
from datetime import datetime, timezone

from bb import config, handback, misses, scorekeep
from bb.tests.test_misses import NOW, setup


@pytest.fixture(autouse=True)
def _offline_asos(monkeypatch):
    """The brief's hourly reports come from a recorded IEM file, never the network."""
    csv = (Path(__file__).parent / "fixtures/outcomes/asos_rdu_20261212.csv").read_bytes()
    monkeypatch.setattr("bb.grib.http_get", lambda url, rng=None: csv)


RUN = "m20261214T121200Z"


def reply(memo_root, obj, agent="a1", suffix=".handback.txt"):
    d = memo_root / "sess1"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"scorekeeper-{agent}{suffix}").write_text("Here is my work.\n```json\n" + json.dumps(obj) + "\n```\n")


def found(tmp_path):
    root = setup(tmp_path)
    misses.save(misses.find(NOW, root), root)
    return root


def test_brief_lists_each_unexplained_miss_with_every_issuer(tmp_path, monkeypatch):
    root = found(tmp_path)
    p = scorekeep.write_brief(RUN, NOW, root)
    t = p.read_text()
    assert p == root / "reports/misses/briefs" / f"{RUN}.md"
    assert "rdu-freeze-x:E1" in t and "4%" in t and "it happened" in t and "desk_team: 4%" in t
    assert "cases/rdu-freeze-x/question.json" in t and '"seat": "scorekeeper"' in t


def test_no_brief_when_nothing_to_explain(tmp_path):
    root = setup(tmp_path)
    assert scorekeep.write_brief(RUN, NOW, root) is None


def test_lines_are_filed_and_bad_ones_refused(tmp_path):
    root = found(tmp_path)
    mem = tmp_path / "memos"
    line = "Skies cleared after midnight and the wind dropped, so the airport cooled faster than the models."
    reply(mem, {"seat": "scorekeeper", "explanations": [{"event": "rdu-freeze-x:E1", "line": line,
                                                         "cause": "local effect"}], "unexplained": []})
    res = scorekeep.apply(RUN, "a1", root, mem)
    assert res == {"filed": ["rdu-freeze-x:E1"], "refused": [], "unexplained": []}
    m = json.loads((root / "reports/misses/rdu-freeze-x-e1.json").read_text())
    assert m["explanation"] == line and m["cause"] == "local effect" and m["explained_by"]["agent_id"] == "a1"
    assert scorekeep.write_brief(RUN, NOW, root) is None                     # explained: nothing left to brief
    card = misses.card(m, "dm-20261214", NOW)
    assert card["payload"]["why"] == "Why: " + line

    reply(mem, {"explanations": [{"event": "rdu-freeze-x:E1", "line": "It fell to 30 F."}]}, agent="a2")
    res = scorekeep.apply(RUN, "a2", root, mem)
    assert res["filed"] == [] and "no digits" in res["refused"][0]["why"]


def test_missing_reply_is_reported(tmp_path):
    root = found(tmp_path)
    res = scorekeep.apply(RUN, "nope", root, tmp_path / "memos")
    assert res["filed"] == [] and "no JSON reply" in res["refused"][0]["why"]


def test_handback_prefers_the_handback_text(tmp_path):
    reply(tmp_path, {"seat": "x", "n": 1}, suffix=".txt")
    reply(tmp_path, {"seat": "x", "n": 2})
    assert handback.reply("scorekeeper", "a1", tmp_path)["n"] == 2
    assert handback.reply("scorekeeper", "../etc", tmp_path) is None


def test_morning_run_spawns_resumes_once_and_files(tmp_path, monkeypatch):
    from bb import morningnext as mn
    root = found(tmp_path)
    monkeypatch.setattr(config, "ROOT", root)
    (root / ".claude/agents").mkdir(parents=True)
    (root / ".claude/agents/scorekeeper.md").write_text("---\nname: scorekeeper\n---\n")
    mem = tmp_path / "memos"
    monkeypatch.setenv("BLUEBIRD_MEMO_DIR", str(mem))
    st = {"run": RUN, "now": "2026-12-13T21:00:00Z", "partial": [], "notes": []}
    ins = mn.step_scorekeeper(st, {})
    assert ins["do"] == "spawn" and ins["seats"][0]["brief"] == f"reports/misses/briefs/{RUN}.md"
    reply(mem, {"explanations": [{"event": "rdu-freeze-x:E1", "line": "It reached 30 F."}]})
    ins = mn.step_scorekeeper(st, {"scorekeeper": "a1"})
    assert ins["do"] == "resume" and "no digits" in ins["seats"][0]["message"]
    reply(mem, {"explanations": [{"event": "rdu-freeze-x:E1", "line": "Clear calm skies let it cool fast."}]})
    assert mn.step_scorekeeper(st, {"scorekeeper": "a1"}) is None
    assert st["scorekeeper"]["state"] == "done" and st["scorekeeper"]["filed"] == ["rdu-freeze-x:E1"]
    assert st["partial"] == []


def test_morning_rehearsal_and_unspawned_seat(tmp_path, monkeypatch):
    from bb import morningnext as mn
    root = found(tmp_path)
    monkeypatch.setattr(config, "ROOT", root)
    st = {"run": RUN, "now": "2026-12-13T21:00:00Z", "partial": [], "notes": [], "no_commit": True}
    assert mn.step_scorekeeper(st, {}) is None and st["scorekeeper"]["state"] == "skipped"
    (root / ".claude/agents").mkdir(parents=True)
    (root / ".claude/agents/scorekeeper.md").write_text("x")
    st = {"run": RUN, "now": "2026-12-13T21:00:00Z", "partial": [], "notes": []}
    assert mn.step_scorekeeper(st, {})["do"] == "spawn"
    assert mn.step_scorekeeper(st, {}) is None and "not explained yet" in st["partial"][0]


def test_said_when_wording():
    from bb import misses
    m = {"made_utc": "2026-12-08T17:15:03Z", "lead_h": 78.7}
    assert misses.said_when(m) == "on Tue 8 Dec, 3 days ahead"
    assert misses.said_when({**m, "lead_h": 30}) == "on Tue 8 Dec, a day ahead"
    assert misses.said_when({**m, "lead_h": 5}) == "on Tue 8 Dec, hours ahead"
    assert misses.said_when({**m, "lead_h": -2}) == "on Tue 8 Dec, after it began"
    assert misses.said_when({}) == ""


def test_unclear_is_stored_shown_and_not_asked_again(tmp_path):
    root = found(tmp_path)
    mem = tmp_path / "memos"
    reply(mem, {"seat": "scorekeeper", "explanations": [],
                "unexplained": [{"event": "rdu-freeze-x:E1", "why": "no hourly readings for the night were saved"}]})
    scorekeep.apply(RUN, "a1", root, mem)
    m = json.loads((root / "reports/misses/rdu-freeze-x-e1.json").read_text())
    assert m["unclear"] == "no hourly readings for the night were saved"
    assert misses.card(m, "dm", NOW)["payload"]["why"] == "Why: unclear so far: no hourly readings for the night were saved"
    assert scorekeep.write_brief(RUN, NOW, root) is None


def test_brief_and_card_say_when_the_number_was_given(tmp_path):
    root = found(tmp_path)
    m = json.loads((root / "reports/misses/rdu-freeze-x-e1.json").read_text())
    assert m["made_utc"] and m["lead_h"] is not None
    t = scorekeep.write_brief(RUN, NOW, root).read_text()
    assert "Every desk issue for this event:" in t and "h before the window" in t
    assert "Desk settings then and now" in t
    assert "The window's reports" in t or "no reporting station" in t or "hourly reports unavailable" in t
    assert misses.card(m, "dm", NOW)["payload"]["title"].startswith("Missed: on ")
