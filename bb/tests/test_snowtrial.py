"""bb.snowtrial: the trial's morning, step by step. Offline."""
import json
from datetime import UTC, date, datetime

import pytest

from bb import canada, snowbranch, snowchance, snowfreeze, snowtrial


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(snowtrial, "HOME", tmp_path)
    monkeypatch.setattr(snowtrial, "today", lambda now=None, real=snowtrial.today: real(now) if now else date(2027, 1, 12))
    return tmp_path


def go(day=date(2027, 1, 12)):
    return snowtrial.advance(snowtrial.Morning(day, "s1"))


def test_the_day_is_new_yorks():
    assert snowtrial.today(datetime(2027, 1, 13, 4, 59, tzinfo=UTC)) == date(2027, 1, 12)
    assert snowtrial.today(datetime(2027, 3, 15, 4, 1, tzinfo=UTC)) == date(2027, 3, 15)


def test_the_canadian_save_goes_on_until_done_and_is_not_made_twice(home, monkeypatch, tmp_path):
    f = tmp_path / "20270112T00Z.npz.xz"
    f.write_bytes(b"x")
    answers, sent = [(None, 0.4), (f, 1.0)], {}
    monkeypatch.setattr(snowtrial, "STEPS", [("canada", snowtrial.save_canada)])
    monkeypatch.setattr(canada, "save", lambda day, limit_s: answers.pop(0))
    monkeypatch.setattr(snowbranch, "names", lambda under="": sorted(sent))
    monkeypatch.setattr(snowbranch, "add", lambda files, msg: sent.update(files))
    assert go()["note"].endswith("40% saved so far")
    assert go()["note"] == "canada done" and sent == {"canada/20270112T00Z.npz.xz": b"x"}
    assert go() == {"do": "done", "closing": "Snow trial 2027-01-12: Canadian ensemble 100% saved."}
    (home / "20270112" / "state.json").unlink()
    assert go()["note"] == "canada done" and not answers


def test_a_step_that_keeps_failing_is_named_and_the_rest_goes_on(home, monkeypatch):
    def bad(m):
        raise OSError("server gone")
    ran = []
    monkeypatch.setattr(snowtrial, "STEPS", [("canada", bad), ("next", lambda m: ran.append(1))])
    says = [go() for _ in range(4)]
    assert [s["do"] for s in says] == ["again", "again", "again", "done"] and ran == [1]
    assert "canada failed (OSError: server gone)" in says[-1]["closing"]


# ----- the freeze and the starting chances ------------------------------------------------------------------------------------
@pytest.fixture()
def branch(monkeypatch):
    sent = {}
    monkeypatch.setattr(snowbranch, "names", lambda under="": sorted(k for k in sent if k.startswith(under)))
    monkeypatch.setattr(snowbranch, "add", lambda files, msg: sent.update(files))
    monkeypatch.setattr(snowbranch, "read", lambda files: {f: sent[f] for f in files if f in sent})
    return sent


def test_a_lost_source_is_tried_twice_named_and_the_rest_are_saved(home, branch, monkeypatch):
    asked = []

    def source(name, day, **kw):
        asked.append(name)
        if name == "center":
            raise snowfreeze.Late("posted 13:45")
        return {"run": "r", "posted": "p", "fields": {}}
    monkeypatch.setattr(snowfreeze, "source", source)
    monkeypatch.setattr(snowtrial, "STEPS", [("freeze", snowtrial.freeze)])
    assert go()["note"] == "to read again: center"
    assert go()["note"] == "freeze done"
    assert sorted(asked) == sorted([*snowfreeze.SOURCES, "center"])
    assert sorted(branch) == [f"raw/20270112/{n}.json.xz" for n in ("blend", "ecmwf", "gefs", "geps")]
    assert "center not read (Late: posted 13:45)" in go()["closing"]


def test_the_starting_chances_are_saved_with_what_they_came_from(home, branch, monkeypatch):
    raw = home / "20270112" / "raw"
    for n in ("gefs", "geps"):
        snowfreeze.keep(raw / f"{n}.json.xz", {"run": "2027-01-12T00Z", "posted": "2027-01-12T06:00:00Z", "fields": {}})
    monkeypatch.setattr(snowtrial, "STEPS", [("start", snowtrial.start)])
    monkeypatch.setattr(snowchance, "chances", lambda day, d: [{"start": 0.4, "doubt": True}, {"start": 0.0, "doubt": False}])
    assert go()["note"] == "start done"
    d = json.loads(branch["mornings/20270112/start.json"])
    assert d["cutoff"] == "2027-01-12T13:20:00Z" and set(d["sources"]) == {"gefs", "geps"}
    assert go()["closing"].startswith("Snow trial 2027-01-12: 1 airport days in doubt")


def test_a_second_run_of_a_morning_uses_what_the_first_one_froze(home, branch, monkeypatch):
    branch["raw/20270112/gefs.json.xz"] = b"first"
    branch["mornings/20270112/start.json"] = json.dumps({"rows": [{"doubt": True}]}).encode()
    monkeypatch.setattr(snowfreeze, "source", lambda *a, **k: pytest.fail("read again"))
    monkeypatch.setattr(snowtrial, "STEPS", [("freeze", snowtrial.freeze), ("start", snowtrial.start)])
    go(), go()
    assert (home / "20270112" / "raw" / "gefs.json.xz").read_bytes() == b"first"
    assert "1 airport days in doubt" in go()["closing"]


def test_a_slow_source_goes_on_in_the_next_call_and_is_not_a_failure(home, branch, monkeypatch):
    said = [snowfreeze.More("to 48 h"), snowfreeze.More("to 72 h"), snowfreeze.More("to 78 h")]

    def source(name, day, **kw):
        if name == "ecmwf" and said:
            raise said.pop(0)
        return {"run": "r", "posted": "p", "fields": {}}
    monkeypatch.setattr(snowfreeze, "source", source)
    monkeypatch.setattr(snowtrial, "STEPS", [("freeze", snowtrial.freeze)])
    assert [go()["note"] for _ in range(4)] == ["to 48 h", "to 72 h", "to 78 h", "freeze done"]
    assert "not read" not in go()["closing"]


# ----- asking and answering ---------------------------------------------------------------------------------------------------
Q = [{"id": "S1", "kind": "snow", "place": "BOS", "date": "2027-01-13", "ahead": 1, "start": 0.4}]
GOOD = {"morning": "2027-01-12", "answers": {"S1": {"chance": 0.7, "why": "cold air holds"}}, "remembered": False}


@pytest.fixture()
def asking(home, branch, monkeypatch, tmp_path):
    d = home / "20270112"
    d.mkdir()
    (d / "start.json").write_text(json.dumps({"rows": [{"place": "BOS", "date": "2027-01-13", "ahead": 1, "start": 0.4, "doubt": True, "ice_doubt": False, "ice_start": 0}]}))
    (d / "questions.json").write_text(json.dumps(Q))
    monkeypatch.setenv("BLUEBIRD_MEMO_DIR", str(tmp_path / "memos"))
    monkeypatch.setattr(snowtrial, "STEPS", [("ask", snowtrial.ask)])
    monkeypatch.setattr(snowtrial, "begins", lambda day: datetime(2100, 1, 1, tzinfo=UTC))

    def hand(seat, text, n=[0]):
        n[0] += 1
        f = tmp_path / "memos" / "sess" / f"{seat}-{n[0]}.handback.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        with open(f.parent / "index.jsonl", "a") as fh:
            fh.write(json.dumps({"ts": datetime.now(UTC).isoformat(), "seat": seat, "file": f.name, "bytes": len(text), "sha256": "x", "source": "handback:message"}) + "\n")
    return hand


W, P = "snow-forecaster-words", "snow-forecaster-pictures"


def test_both_are_asked_at_once_and_their_words_are_saved(asking, branch, home):
    say = go()
    assert say["do"] == "spawn" and say["spawn"] == [{"seat": W, "prompt": "out/snow/20270112/words/page.md"}, {"seat": P, "prompt": "out/snow/20270112/pictures/page.md"}]
    assert json.loads((home / "open.json").read_text()) == {"morning": "20270112"}
    asking(W, "Here it is:\n" + json.dumps(GOOD))
    asking(P, json.dumps(GOOD))
    assert go()["note"] == "ask done"
    d = json.loads(branch["mornings/20270112/answers.json"])
    assert d["words"]["answers"]["S1"]["chance"] == 0.7 and d["pictures"]["tries"] == 1 and "Here it is" in d["words"]["text"]


def test_a_broken_answer_is_asked_for_once_more_and_only_that_one(asking, branch):
    go()
    asking(W, json.dumps(GOOD))
    asking(P, json.dumps({**GOOD, "answers": {}}))
    assert [s["seat"] for s in go()["spawn"]] == [P]
    assert go()["note"] == "ask done"
    d = json.loads(branch["mornings/20270112/answers.json"])
    assert d["pictures"] == {"lost": ["S1: no chance from 0 to 1", "no hand-back"]} and d["words"]["answers"]


def test_without_the_first_forecaster_the_morning_is_lost(asking, branch):
    go(), go()
    assert go()["note"].startswith("ask failed") and not any("answers" in k for k in branch)
    assert "no usable answer" in go()["closing"]


def test_an_answer_after_the_day_began_is_not_saved(asking, branch, monkeypatch):
    go()
    asking(W, json.dumps(GOOD)), asking(P, json.dumps(GOOD))
    monkeypatch.setattr(snowtrial, "begins", lambda day: datetime(2000, 1, 1, tzinfo=UTC))
    go()
    assert not any("answers" in k for k in branch) and "has begun" in go()["closing"]


def test_the_first_day_begins_at_midnight_eastern_standard_time():
    assert snowtrial.begins(date(2027, 1, 12)) == datetime(2027, 1, 13, 5, tzinfo=UTC)


def test_a_day_gone_by_or_before_the_first_morning_is_practice(home):
    assert snowtrial.Morning(date(2027, 1, 12), "s").under == ""
    assert snowtrial.Morning(date(2027, 1, 11), "s").under == "practice/"


@pytest.mark.parametrize("bad", [{**GOOD, "morning": "2027-01-11"}, {**GOOD, "answers": {"S1": {"chance": 70}}}, {**GOOD, "answers": {**GOOD["answers"], "S9": {"chance": 0.1}}}])
def test_an_answer_must_fit_the_questions(bad):
    from bb import snowask
    with pytest.raises(ValueError):
        snowask.parse(json.dumps(bad), "2027-01-12", Q)


def test_each_morning_leaves_one_line_for_the_watcher(home, monkeypatch):
    from bb import triage
    sent = {}
    monkeypatch.setattr(snowbranch, "add", lambda files, msg, which="branch": sent.update({(which, k): v for k, v in files.items()}))
    monkeypatch.setattr(snowtrial, "STEPS", [("log", snowtrial.log)])
    go()
    (where, name), = sent
    r = triage.settings()["runs"]["snow_trial"]
    assert where == "log_branch" and name == "log/20270112-s1.json" and r["ref"] == "origin/" + snowbranch.branch("log_branch")
    assert name.startswith(r["pattern"].format(date=date(2027, 1, 12)).rstrip("*.json"))
