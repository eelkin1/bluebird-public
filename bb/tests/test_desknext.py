"""The desk driver, part 1 (desk reliability segment 7): code runs lock, pre-flight, the pull hand-off,
baseline, staffing and briefs, then asks for exactly one thing: spawn these seats."""

import json
import re
import os
import shutil
import subprocess
from datetime import timedelta

import pytest

from bb import case as bbcase, config, desknext, rehearse

CASE = "rdu-freeze-20261211-2"
SRC_RUN = "d20261208T165031Z"
RUN = "d20261209T170000Z"
NOW = desknext.datetime(2026, 12, 8, 16, 49, tzinfo=desknext.timezone.utc)


@pytest.fixture
def stage(monkeypatch):
    root = rehearse._stage()
    src = rehearse.REPO / "cases" / CASE
    dst = root / "cases" / CASE
    dst.mkdir(parents=True)
    shutil.copy(src / "question.json", dst / "question.json")
    shutil.copytree(src / "data", dst / "data")
    (dst / "phase.json").write_text(json.dumps({"case": CASE, "phase": "framed", "tier": "full",
                                                 "run_id": "i20261208T164920Z", "history": []}))
    monkeypatch.setattr(config, "ROOT", root)
    monkeypatch.setenv("BLUEBIRD_CASES_DIR", str(root / "cases"))
    # Level 5.3: the Standards Editor reads full briefings after render. These tests are about the
    # Chief's path; the editor's own tests (bottom of the file) switch it back on. (.claude is a
    # symlink to the repo's folder in the stage, so the agent file itself is never touched.)
    monkeypatch.setattr(desknext, "editor_staffed", lambda st: None)
    monkeypatch.setattr(desknext, "design_row", lambda st: None)           # the designed page has its own tests: test_design_run.py
    return root


def inputs(root):
    rdir = root / "cases" / CASE / "runs" / RUN
    rdir.mkdir(parents=True, exist_ok=True)
    shutil.copy(rehearse.REPO / "cases" / CASE / "runs" / SRC_RUN / "baseline_inputs.json", rdir)


def nxt(**kw):
    return desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, **kw)


def test_first_call_hands_off_the_pull(stage):
    ins = nxt()
    assert ins["do"] == "run_background" and f"bb pull --full --case {CASE} --run {RUN}" in ins["command"]
    st = desknext.load(CASE, RUN)
    assert st["step"] == "pull" and bbcase.holds_lock(CASE, RUN)
    assert bbcase.read_phase(CASE)["phase"] == "baseline"


def test_the_pull_command_runs_in_a_fresh_clone_with_no_out_folder(stage):
    shutil.rmtree(stage / "out", ignore_errors=True)
    ins = nxt()
    log = ins["command"].split(" > ")[1].split()[0]
    assert subprocess.run(["bash", "-c", f"echo started > {log}"], cwd=stage).returncode == 0


def test_a_pull_that_never_started_is_started_again_once(stage):
    nxt()
    assert nxt()["do"] == "wait"
    assert nxt()["do"] == "run_background"           # waited, still no log file: start it again
    assert nxt()["do"] == "wait" and nxt()["do"] == "wait"
    assert any("started again" in n for n in desknext.load(CASE, RUN)["notes"])


def test_wait_until_the_log_says_done_then_spawn(stage):
    nxt()
    ins = nxt()
    assert ins["do"] == "wait" and "bb.waitlog" in ins["command"]
    inputs(stage)
    (stage / "out" / f"pull-{RUN}.log").write_text(
        "PARTIAL: ecmwf late; label the briefing partial\n"
        f"next: bb baseline --case {CASE} --run {RUN}\n")
    ins = nxt()
    assert ins["do"] == "spawn" and ins["round"] == "r1"
    seats = {s["seat"] for s in ins["seats"]}
    assert seats and all(s["brief"].endswith(f"briefs/{s['seat']}.md") for s in ins["seats"])
    st = desknext.load(CASE, RUN)
    assert st["partial"] is True and bbcase.read_phase(CASE)["phase"] == "r1_open"
    # repeating the call is safe: same instruction, no second spawn of anything new
    again = nxt()
    assert again["do"] != "run_background"


def test_agent_ids_are_recorded(stage):
    inputs(stage)
    desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, inputs_ready=True)
    nxt(agents={"local-analyst": "a1", "ensemble-analyst": "a2"})
    assert desknext.load(CASE, RUN)["agents"] == {"local-analyst": "a1", "ensemble-analyst": "a2"}


def test_a_failed_pull_is_tried_again_then_the_team_meets_without_it(stage):
    nxt()
    log = stage / "out" / f"pull-{RUN}.log"
    log.write_text("bb pull --full: every ensemble failed\n")
    ins = nxt()
    assert ins["do"] == "run_background" and "bb pull --full" in ins["command"]
    log.write_text("bb pull --full: every ensemble failed\n")
    ins = nxt()
    assert ins["do"] == "spawn" and ins["round"] == "r1" and ins["seats"]
    st = desknext.load(CASE, RUN)
    assert st["status"] == "ok" and st["words_only"] and any("models" in g for g in st["gaps"])


def test_locked_case_stops_quietly(stage):
    (stage / "cases" / CASE / "lock.json").write_text(json.dumps(
        {"run_id": "d20261209T160000Z", "expires_utc": "2099-01-01T00:00:00Z"}))
    ins = nxt()
    assert ins["do"] == "done" and "another run" in ins["closing"]
    assert not list((stage / "alerts").glob("*.json")) if (stage / "alerts").is_dir() else True


def test_an_unreadable_case_state_is_written_over(stage):
    (stage / "cases" / CASE / "phase.json").write_text("{")
    assert nxt()["do"] == "run_background"
    assert bbcase.read_phase(CASE)["phase"] == "baseline" and desknext.load(CASE, RUN)["carried"]


def test_a_question_nobody_can_read_still_tells_him(stage):
    (stage / "cases" / CASE / "question.json").write_text("{")
    ins = nxt()
    assert ins["do"] == "push" and "ask Bluebird your last question again" in ins["message"]


def test_no_number_is_words_only_not_failure(stage):
    rdir = stage / "cases" / CASE / "runs" / RUN
    rdir.mkdir(parents=True)
    (rdir / "baseline_inputs.json").write_text("{}")
    ins = desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, inputs_ready=True)
    st = desknext.load(CASE, RUN)
    assert st["words_only"] is True and st["status"] == "ok" and ins["do"] == "spawn"


def test_cli_via_bb_desk(stage, capsys):
    from bb import desk
    assert desk.main(["next", "--case", CASE, "--run", RUN, "--no-commit", "--offline",
                      "--now", "2026-12-08T16:49:00Z"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["do"] in ("run_background", "push")


# ---- part 2: challenge, round two, the accept decision, assembly (segment 8) -----------------------

def _route(sub, seats):
    hook = rehearse._hook()
    src = rehearse.REPO / "cases" / CASE / "runs" / SRC_RUN / sub
    for seat in seats:
        f = src / f"{seat}.txt"
        if f.is_file():
            assert hook.route(seat, f.read_text(), "test") is None


def _to_decide(stage):
    inputs(stage)
    ins = desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, inputs_ready=True)
    assert ins["do"] == "spawn" and ins["round"] == "r1"
    r1 = [s["seat"] for s in ins["seats"]]
    _route("memos/r1", r1)
    ins = nxt(agents={s: f"agent-{s}" for s in r1})
    assert ins["do"] == "spawn" and ins["round"] == "challenge" and ins["seats"][0]["seat"] == "red-team"
    _route("challenge", ["red-team"])
    ins = nxt(agents={"red-team": "agent-rt"})
    # the Scout hands back evidence once, in round one: no round-two resume (level 4.4b)
    assert ins["do"] == "resume" and {s["agent_id"] for s in ins["seats"]} == {f"agent-{s}" for s in r1 if s != "scout"}
    assert all("challenge/for-seats.md" in s["message"] for s in ins["seats"])
    assert bbcase.read_phase(CASE)["phase"] == "r2"
    _route("memos/r2", r1)
    return nxt(), r1


def test_full_round_trip_to_assembly(stage):
    ins, r1 = _to_decide(stage)
    assert ins["do"] == "decide" and ins["moves"]
    assert all({"seat", "code", "default", "red_team"} <= set(m) for m in ins["moves"])
    fin = nxt()
    rdir = stage / "cases" / CASE / "runs" / RUN
    assert (rdir / "accept.json").is_file() and (rdir / "assembled.json").is_file()
    assert bbcase.read_phase(CASE)["phase"] == "assembled"
    assert fin["do"] == "write" and fin["path"].endswith(f"runs/{RUN}/draft.md")
    draft = (stage / fin["path"]).read_text()           # BQ: code wrote the starter
    assert "<<WRITE:" in draft and "{{ref:asm-E1.p_team|pctword}} as the headline" in draft
    assert (rdir / "factsheet.md").is_file() and "factsheet.md" in " ".join(fin["read"])
    assert (rdir / "skeleton.md").read_text() == draft


def test_unfilled_skeleton_is_sent_back_to_fix(stage):
    _to_write(stage)
    ins = nxt()
    assert ins["do"] == "fix" and any("slot" in e for e in ins["errors"])


def test_an_edited_code_line_is_sent_back_with_the_text_to_restore(stage):
    draft = _to_write(stage)
    draft.write_text(good(draft).replace("## Details", "Details"))
    ins = nxt()
    assert ins["do"] == "fix" and any("## Details" in e for e in ins["errors"])
    draft.write_text(good(draft))
    assert nxt()["do"] == "review"


def test_reject_is_recorded_and_a_bad_answer_is_asked_again(stage):
    ins, _ = _to_decide(stage)
    mv = ins["moves"][0]
    again = nxt(rejects=["nobody"])
    assert again["do"] == "decide" and "error" in again
    nxt(rejects=[f"{mv['seat']}:{mv['code']}=not convinced by the evidence"])
    acc = json.loads((stage / "cases" / CASE / "runs" / RUN / "accept.json").read_text())
    hit = [m for m in acc["moves"] if (m["seat"], m["mechanism_code"]) == (mv["seat"], mv["code"])]
    assert hit and not hit[0]["accepted"] and hit[0]["reason"] == "not convinced by the evidence"


def test_no_seats_walks_the_phases_to_assembly(stage, monkeypatch):
    from bb import desk
    real = desk.main
    monkeypatch.setattr(desk, "main", lambda argv: 1 if argv[:1] == ["briefs"] else real(argv))
    inputs(stage)
    fin = desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, inputs_ready=True)
    assert fin["do"] == "write" and bbcase.read_phase(CASE)["phase"] == "assembled"
    a = json.loads((stage / "cases" / CASE / "runs" / RUN / "assembled.json").read_text())
    assert all(e["p_team"] == e["p_base"] for e in a["events"])



# ---- part 3: write, lint, render, card, publish, push, records (segment 9) ------------------------

def good(draft):
    """The model's part since segment 10: fill the code-written skeleton's slots."""
    from bb import skeleton
    return skeleton.stand_in_fill((draft.parent / "skeleton.md").read_text(), "The team reads it in plain words.")


def _to_write(stage):
    _to_decide(stage)
    ins = nxt()
    assert ins["do"] == "write"
    return stage / ins["path"]


def test_write_to_done_with_push(stage):
    draft = _to_write(stage)
    draft.write_text("The team number is 31 percent.\n")
    ins = nxt()
    assert ins["do"] == "fix" and any("31" in e for e in ins["errors"])
    draft.write_text(good(draft))
    ins = nxt()
    assert ins["do"] == "review" and (stage / ins["path"]).is_file()
    ins = nxt()
    assert ins["do"] == "write_cards" and (stage / "out" / "briefing_batch.json").is_file()
    ins = nxt(cards="written")
    assert ins["do"] == "push" and "Raleigh-Durham airport: a low below 32°F" in ins["message"]
    assert bbcase.read_phase(CASE)["phase"] == "published"
    fin = nxt(pushed="sent")
    assert fin["do"] == "done" and fin["closing"].startswith(f"{CASE} ok")
    assert "card: written" in fin["closing"] and "push: sent" in fin["closing"]
    assert not bbcase.holds_lock(CASE, RUN)
    assert list((stage / "ledger").rglob("*.jsonl"))


def test_redraft_after_review(stage):
    draft = _to_write(stage)
    draft.write_text(good(draft))
    assert nxt()["do"] == "review"
    draft.write_text(good(draft).replace("plain words", "plainer words"))
    assert nxt(redraft=True)["do"] == "review"
    assert "plainer words" in (stage / "cases" / CASE / "runs" / RUN / "briefing.md").read_text()
    assert nxt()["do"] == "write_cards"


def test_after_three_tries_the_bad_sentence_goes_and_the_briefing_stays(stage):
    draft = _to_write(stage)
    text = good(draft).replace("The team reads it in plain words.", "Clouds arrive early and stop the cooling. It was 31 percent.", 1)
    draft.write_text(text)
    assert nxt()["do"] == "fix"
    assert nxt()["do"] == "fix"
    assert nxt()["do"] == "review"
    md = (draft.parent / "briefing.md").read_text()
    assert "Clouds arrive early" in md and "31 percent" not in md and "%" in md
    nxt()
    assert "didn't finish" not in nxt(cards="written")["message"]


def test_an_empty_draft_is_written_by_code(stage):
    draft = _to_write(stage)
    draft.unlink()
    nxt(), nxt(), nxt()
    md = (draft.parent / "briefing.md").read_text()
    assert "What each forecaster concluded" in md and "%" in md


def test_a_card_the_app_refuses_still_leaves_the_answer_in_the_push(stage):
    from bb import sweep
    draft = _to_write(stage)
    draft.write_text(good(draft))
    nxt()
    nxt()
    ins = nxt(cards="failed")
    assert ins["do"] == "write_cards" and "--only briefings" in ins["say"]       # once more, its own card alone
    ins = nxt(cards="failed")
    assert ins["do"] == "push" and "Raleigh-Durham" in ins["message"] and "didn't finish" not in ins["message"]
    fin = nxt(pushed="sent")
    assert "card: failed" in fin["closing"] and "push: sent" in fin["closing"]
    at = desknext.datetime(2026, 12, 9, 18, tzinfo=desknext.timezone.utc)             # the hourly run puts it on screen
    assert [c["card_id"] for c in sweep.unsent_briefings(at, stage)] == [f"briefings/{CASE}/latest"]
    assert sweep.unsent_briefings(at + timedelta(hours=9), stage) == []


def test_jargon_is_a_review_warning_not_a_refusal(stage):
    """Level BQ (JC-116)"""
    draft = _to_write(stage)
    draft.write_text(good(draft).replace("plain words", "plain words; graupel is possible"))
    ins = nxt()
    assert ins["do"] == "review", ins
    assert any("graupel" in w for w in ins["warnings"])
    assert "graupel" in ins["say"]


def test_empty_stop_between_reask_and_fix_does_not_use_up_the_reask(stage):
    """"""
    inputs(stage)
    ins = desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, inputs_ready=True)
    seat = ins["seats"][0]["seat"]
    hook = rehearse._hook()
    good = (rehearse.REPO / "cases" / CASE / "runs" / SRC_RUN / "memos" / "r1" / f"{seat}.txt").read_text()
    bad = re.sub(r'"bottom_line":\s*"', '"bottom_line":"Wind near 10 kt tonight. ', good, count=1)
    assert bad != good
    assert hook.route(seat, bad, "handback")                      # typed number: re-ask
    assert hook.route(seat, "", "subagent_stop") is None           # empty stop: ignored
    out = stage / "cases" / CASE / "runs" / RUN / "memos" / "r1"
    chk = json.loads((out / f"{seat}.check.json").read_text())
    assert chk["attempts"] == 1 and not chk["null"]
    assert hook.route(seat, good, "handback") is None               # the corrected memo is filed
    chk = json.loads((out / f"{seat}.check.json").read_text())
    assert chk["ok"] and (out / f"{seat}.txt").read_text() == good


def test_decide_shows_unverified_figures(stage):
    inputs(stage)
    desknext.next_instruction(CASE, RUN, now=NOW, no_commit=True, offline=True, inputs_ready=True)
    rdir = bbcase.run_dir(CASE, RUN)
    (rdir / "memos" / "r2").mkdir(parents=True, exist_ok=True)
    (rdir / "memos" / "r2" / "local-analyst.check.json").write_text(
        json.dumps({"ok": True, "unverified_figures": ["28", "10"]}))
    (rdir / "memos" / "r2" / "ensemble-analyst.check.json").write_text(json.dumps({"ok": False, "unverified_figures": ["5"]}))
    assert desknext.unverified_figures(CASE, RUN) == {"local-analyst": ["28", "10"]}



# ---- level 5.3 segment 10 (JC-189): the Standards Editor reads full briefings once --------------

_REAL_EDITOR_STAFFED = desknext.editor_staffed


def _editor_on(stage):
    desknext.editor_staffed = _REAL_EDITOR_STAFFED     # monkeypatch restores the stand-in after the test


def _reply(stage, agent, obj):
    d = stage / "ops" / "runs" / "memos" / "sess"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"standards-editor-{agent}.handback.txt").write_text("Read it.\n" + json.dumps(obj))


def _to_editor(stage):
    _editor_on(stage)
    draft = _to_write(stage)
    draft.write_text(good(draft))
    ins = nxt()
    assert ins["do"] == "spawn" and ins["round"] == "edit"
    seat = ins["seats"][0]
    assert seat["seat"] == "standards-editor" and seat["model"] == "sonnet"
    assert seat["brief"] == f"cases/{CASE}/runs/{RUN}/briefs/standards-editor.md"
    assert "good-briefing.md" in (stage / seat["brief"]).read_text()
    assert bbcase.read_phase(CASE)["phase"] == "edited"
    return draft


def test_editor_approves_and_the_card_follows(stage):
    _to_editor(stage)
    _reply(stage, "ed1", {"seat": "standards-editor", "verdict": "approve", "fixes": []})
    ins = nxt(agents={"standards-editor": "ed1"})
    assert ins["do"] == "write_cards"
    rec = json.loads((stage / "cases" / CASE / "runs" / RUN / "editor.json").read_text())
    assert rec["reply"]["verdict"] == "approve"
    assert nxt(cards="written")["do"] == "push" and bbcase.read_phase(CASE)["phase"] == "published"


def test_editor_sends_back_once_and_the_chief_fixes(stage):
    draft = _to_editor(stage)
    _reply(stage, "ed2", {"verdict": "send_back", "fixes": [
        {"problem": "answer not first", "fix": "move the bottom line to the top"}, "say it once"]})
    ins = nxt(agents={"standards-editor": "ed2"})
    assert ins["do"] == "fix" and ins["errors"] == ["answer not first: move the bottom line to the top", "say it once"]
    draft.write_text(good(draft).replace("plain words", "plainer words"))
    ins = nxt()
    assert ins["do"] == "write_cards"
    assert "plainer words" in (stage / "cases" / CASE / "runs" / RUN / "briefing.md").read_text()


def test_editor_fix_that_breaks_lint_goes_back_to_fix(stage):
    draft = _to_editor(stage)
    _reply(stage, "ed3", {"verdict": "send_back", "fixes": ["shorter"]})
    nxt(agents={"standards-editor": "ed3"})
    draft.write_text("It is 31 percent.\n")
    assert nxt()["do"] == "fix"
    draft.write_text(good(draft))
    assert nxt()["do"] == "write_cards"


def test_no_editor_reply_falls_back_to_the_chiefs_review(stage):
    _to_editor(stage)
    ins = nxt(agents={"standards-editor": "missing"})
    assert ins["do"] == "review"
    assert nxt()["do"] == "write_cards"


def test_unreadable_editor_reply_is_resumed_once(stage):
    _to_editor(stage)
    bad = (rehearse.REPO / "bb" / "tests" / "fixtures" / "editor" / "malformed-after.txt").read_text()
    d = stage / "ops" / "runs" / "memos" / "sess"
    d.mkdir(parents=True, exist_ok=True)
    (d / "standards-editor-ed5.handback.txt").write_text(bad)
    ins = nxt(agents={"standards-editor": "ed5"})
    assert ins["do"] == "resume" and "doesn't parse" in ins["seats"][0]["message"]
    _reply(stage, "ed5", {"verdict": "approve", "fixes": []})
    assert nxt()["do"] == "write_cards"


def test_published_briefing_settles_his_request_and_pushes_in_quiet_hours(stage):
    """"""
    req = stage / "requests" / "2026-12" / "q-test1.json"
    req.parent.mkdir(parents=True)
    req.write_text(json.dumps({"schema": "request.v1", "id": "q-test1", "action": "ask", "mode": "full",
                               "case": CASE, "status": "working", "door": "app", "text": "Snow odds?",
                               "answer_md": "The full briefing is on it.", "done_utc": None, "links": [],
                               "run": "r1", "received_utc": "2026-12-08T04:00:00Z"}))
    draft = _to_write(stage)
    draft.write_text(good(draft))
    assert nxt()["do"] == "review"
    assert nxt()["do"] == "write_cards"
    sp = stage / "cases" / CASE / "runs" / RUN / "desk_state.json"
    st = json.loads(sp.read_text())
    st["offline"] = False                      # past the pull: from here only the app writes differ
    st["now"] = "2026-12-08T08:48:00Z"         # 3:48 am ET: quiet hours
    sp.write_text(json.dumps(st))
    go = lambda **kw: desknext.next_instruction(CASE, RUN, no_commit=True, **kw)  # noqa: E731
    ins = go(cards="written")
    assert ins["do"] == "write_cards" and ins["batch"] == desknext.REQ_BATCH
    rec = json.loads(req.read_text())
    assert rec["status"] == "done" and rec["answer_md"].startswith("The full briefing is ready.")
    batch = json.loads((stage / desknext.REQ_BATCH).read_text())
    assert any(w["doc_id"].startswith("replies~") for w in batch["writes"])
    sched = next(w["data"] for w in batch["writes"] if w["doc_id"] == "ops~schedule~next")
    assert CASE not in {x["case"] for x in sched["payload"]["in_progress"]}
    assert any(w["doc_id"] == "ops~reliability~week" for w in batch["writes"])
    # the hourly sweep afterwards finds nothing to settle and never reopens it
    from bb import requests as bbreq
    assert bbreq.settle("w1", root=stage)["settled"] == []
    assert json.loads(req.read_text())["status"] == "done"
    ins = go(cards="written")
    assert ins["do"] == "push" and "Raleigh-Durham airport: a low below 32°F" in ins["message"]   # quiet hours don't apply
    fin = go(pushed="sent")
    assert fin["do"] == "done" and "push: sent" in fin["closing"]


def test_briefing_nobody_asked_for_stays_quiet_at_night(stage):
    draft = _to_write(stage)
    draft.write_text(good(draft))
    nxt(), nxt()
    sp = stage / "cases" / CASE / "runs" / RUN / "desk_state.json"
    st = json.loads(sp.read_text())
    st["offline"], st["now"] = False, "2026-12-08T05:30:00Z"
    sp.write_text(json.dumps(st))
    ins = desknext.next_instruction(CASE, RUN, no_commit=True, cards="written")
    assert ins["do"] == "write_cards"           # the schedule card still goes out, with this case off the list
    fin = desknext.next_instruction(CASE, RUN, no_commit=True, cards="written")
    assert fin["do"] == "done" and "push: none" in fin["closing"]


def test_request_committed_after_the_briefing_started_is_fetched(tmp_path, monkeypatch):
    """"""
    import subprocess
    g = lambda cwd, *a: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=cwd,  # noqa: E731
                                       check=True, capture_output=True)
    remote, a, b = tmp_path / "remote.git", tmp_path / "a", tmp_path / "b"
    g(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    g(tmp_path, "clone", "-q", str(remote), str(a))
    (a / "README").write_text("x\n")
    g(a, "add", "README"), g(a, "commit", "-q", "-m", "init"), g(a, "push", "-q", "origin", "HEAD:main")
    g(tmp_path, "clone", "-q", str(remote), str(b))          # the briefing's clone
    (a / "requests" / "2026-12").mkdir(parents=True)
    (a / "requests" / "2026-12" / "q-late.json").write_text("{}\n")
    g(a, "add", "requests"), g(a, "commit", "-q", "-m", "request"), g(a, "push", "-q", "origin", "HEAD:main")
    monkeypatch.setattr(config, "ROOT", b)
    st = {"log": [], "notes": []}
    desknext.fetch_requests(st)
    assert (b / "requests" / "2026-12" / "q-late.json").is_file() and not st["notes"]


def test_a_run_longer_than_the_lock_keeps_its_case(stage, monkeypatch):
    bbcase.acquire(CASE, RUN, now=desknext.datetime.now(desknext.timezone.utc) - timedelta(minutes=50))
    ph = json.loads((stage / "cases" / CASE / "phase.json").read_text())
    ph.update(phase="challenge", run_id=RUN)
    (stage / "cases" / CASE / "phase.json").write_text(json.dumps(ph))
    st = desknext.load(CASE, RUN)
    st["step"] = "rt_spawned"
    desknext.save(st)

    def challenge_done(st):
        assert desknext.phase(st, "r2")
        st["step"] = "done"
    monkeypatch.setattr(desknext, "step_challenge_done", challenge_done)
    nxt()
    assert bbcase.read_phase(CASE)["phase"] == "r2"
    assert bbcase.holds_lock(CASE, RUN)


def test_every_step_and_call_has_a_wall_clock_time(stage):
    """"""
    nxt()
    nxt()
    st = desknext.load(CASE, RUN)
    labels = [t[0] for t in st["timing"]]
    assert labels[0] == "call at start" and "call at pull" in labels
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", t[1]) for t in st["timing"])
    assert {ln.split(":")[0] for ln in st["log"]} <= set(labels)        # every logged step is timed


def test_a_stopped_run_never_tells_him_the_briefing_failed(tmp_path, monkeypatch):
    """"""
    monkeypatch.setattr(desknext.config, "ROOT", tmp_path)
    (tmp_path / "cases" / "c-1").mkdir(parents=True)
    (tmp_path / "cases" / "c-1" / "question.json").write_text('{"events": [{"id": "E1"}]}')
    st = {"case": "c-1", "status": "failed", "reason": "preflight", "notes": ["x"], "partial": False, "card": "none",
          "push": "none", "records": "pushed"}
    first = desknext.closing(st).splitlines()[0]
    assert first == "Bluebird is still on your briefing: the hourly run finishes it or answers from the models."
    (tmp_path / "cases" / "c-1" / "phase.json").write_text('{"phase": "published"}')
    assert desknext.closing(st).splitlines()[0] == "Your briefing is in the app."
