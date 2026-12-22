"""Level 3.1 segment 4: bb brief and memo routing into the case (with one re-ask)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bb import brief, case

ROOT = Path(__file__).resolve().parents[2]
FIX = Path(__file__).parent / "fixtures" / "memo" / "question-boston.json"
MEMO_HOOK = ROOT / "ops" / "hooks" / "memo_capture.py"
CID = "2026-12-18-boston-noreaster"
RUN = "d20261215T140000Z"


def now():
    return datetime.now(timezone.utc)


@pytest.fixture
def q():
    return json.loads(FIX.read_text())


@pytest.fixture
def staffed(tmp_path, q):
    """A case at baseline with the lock held by RUN."""
    t = now()
    case.new_case(q, RUN, root=tmp_path, now=t)
    case.acquire(CID, RUN, root=tmp_path, now=t)
    case.set_phase(CID, "baseline", RUN, root=tmp_path, now=t)
    return tmp_path


def manual_memo():
    text = (ROOT / "knowledge" / "desk-standards.md").read_text()
    return json.loads(re.search(r"```json\n(.*?)\n```", text[text.index("## The memo contract"):], re.S).group(1))


# ---- bb brief ---------------------------------------------------------------------------

def test_brief_has_events_and_only_this_seats_question(staffed, q):
    p = brief.write_brief(CID, "local-analyst", RUN, root=staffed)
    assert p == staffed / CID / "runs" / RUN / "briefs" / "local-analyst.md"
    text = p.read_text()
    assert q["seat_questions"]["local-analyst"] in text
    assert q["seat_questions"]["ensemble-analyst"] not in text
    for ev in q["events"]:
        assert ev["wording"] in text and ev["verifying_source"] in text
    assert "Fri 18 Dec 19:00 EST" in text  # window in the place's local time
    assert q["question"] not in text


def test_brief_never_reads_the_case_data_or_other_files(staffed, q):
    d = staffed / CID
    (d / "data").mkdir()
    (d / "data" / "baseline.json").write_text(json.dumps({"p_base": 0.35, "verdict": "unlikely"}))
    (d / "quicktake.md").write_text("Heavy snow is unlikely: 35%")
    text = brief.write_brief(CID, "ensemble-analyst", RUN, root=staffed).read_text()
    for leak in ("35", "unlikely", "p_base", "quick take"):
        assert leak not in text.lower()


def test_brief_has_no_digits_beyond_ids_times_and_dates(staffed):
    text = brief.write_brief(CID, "ensemble-analyst", RUN, root=staffed).read_text()
    text = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?Z|\d{2}:\d{2}|\b\d{1,2} [A-Z][a-z]{2}\b|"
                  r"memo\.v1|E\d|round 1|\d{4}-\d{2}-\d{2}-boston|d\d{8}T\d{6}Z", "", text)
    # the remaining digits come only from the event wordings ("6 inches", "45 mph")
    assert set(re.findall(r"\d+", text)) <= {"6", "45"}


@pytest.mark.parametrize("seat, why", [("chief", "not a roster seat"), ("pattern-analyst", "asks pattern-analyst nothing")])
def test_brief_refuses_seats(staffed, seat, why):
    with pytest.raises(case.CaseError, match=why):
        brief.write_brief(CID, seat, RUN, root=staffed)


def test_brief_needs_lock_and_baseline(staffed):
    with pytest.raises(case.CaseError, match="must hold the lock"):
        brief.write_brief(CID, "local-analyst", "d20261215T150000Z", root=staffed)
    case.set_phase(CID, "r1_open", RUN, root=staffed, now=now())
    with pytest.raises(case.CaseError, match="written at baseline"):
        brief.write_brief(CID, "local-analyst", RUN, root=staffed)


def test_brief_is_never_overwritten(staffed):
    brief.write_brief(CID, "local-analyst", RUN, root=staffed)
    with pytest.raises(case.CaseError, match="already written"):
        brief.write_brief(CID, "local-analyst", RUN, root=staffed)


def test_bb_brief_is_a_bb_command():
    r = subprocess.run([sys.executable, "-m", "bb", "brief", "no-such-case", "local-analyst", "--run", RUN],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 1 and json.loads(r.stdout)["ok"] is False


# ---- memo routing -----------------------------------------------------------------------

@pytest.fixture
def round_one(staffed):
    for seat in ("local-analyst", "ensemble-analyst"):
        brief.write_brief(CID, seat, RUN, root=staffed)
    case.set_phase(CID, "r1_open", RUN, root=staffed, now=now())
    return staffed


def hook(cases_dir, memo_dir, payload):
    p = subprocess.run([sys.executable, "-S", str(MEMO_HOOK)], input=json.dumps(payload), capture_output=True,
                       text=True, env={"PATH": "/usr/bin:/bin", "BLUEBIRD_HOOK_ERROR_DIR": "/tmp/bb-test-hook-errors", "BLUEBIRD_CASES_DIR": str(cases_dir),
                                       "BLUEBIRD_MEMO_DIR": str(memo_dir)})
    return p.returncode, p.stderr


def handback(text, seat="local-analyst", agent="a1"):
    return {"session_id": "s1", "agent_type": seat, "agent_id": agent, "tool_name": "SubagentHandback",
            "tool_input": {"report": text}}


def stop(text, seat="local-analyst", agent="a1"):
    return {"session_id": "s1", "agent_type": seat, "agent_id": agent, "last_assistant_message": text}


def out_dir(root, sub="memos/r1"):
    return root / CID / "runs" / RUN / sub


def test_valid_memo_saved_verbatim_and_as_json(round_one, tmp_path):
    text = "Here is my memo.\n" + json.dumps(manual_memo(), indent=2) + "\n"
    assert hook(round_one, tmp_path / "m", handback(text)) == (0, "")
    d = out_dir(round_one)
    assert (d / "local-analyst.txt").read_bytes() == text.encode()
    assert json.loads((d / "local-analyst.json").read_text()) == manual_memo()
    chk = json.loads((d / "local-analyst.check.json").read_text())
    assert chk["ok"] and chk["attempts"] == 1 and not chk["null"]
    # the session copy (level 1.4) is still written
    assert (tmp_path / "m" / "s1" / "local-analyst-a1.handback.txt").read_bytes() == text.encode()


def test_accepted_memo_is_never_rewritten(round_one, tmp_path):
    good = json.dumps(manual_memo())
    hook(round_one, tmp_path / "m", handback(good))
    assert hook(round_one, tmp_path / "m", stop("something else entirely")) == (0, "")
    assert (out_dir(round_one) / "local-analyst.txt").read_text() == good


def test_invalid_memo_gets_one_reask_then_null(round_one, tmp_path):
    bad = dict(manual_memo(), round=1)
    bad["moves"] = bad["moves"] * 2  # 4 moves
    code, err = hook(round_one, tmp_path / "m", handback(json.dumps(bad)))
    assert code == 2 and "one re-ask" in err and "more than 3 items" in err
    chk = json.loads((out_dir(round_one) / "local-analyst.check.json").read_text())
    assert not chk["ok"] and chk["attempts"] == 1 and not chk["null"]
    assert not (out_dir(round_one) / "local-analyst.json").exists()
    code, err = hook(round_one, tmp_path / "m", handback("still no memo, sorry"))
    assert code == 0
    chk = json.loads((out_dir(round_one) / "local-analyst.check.json").read_text())
    assert chk["null"] and chk["attempts"] == 2
    # nulled: a third try changes nothing
    assert hook(round_one, tmp_path / "m", handback(json.dumps(manual_memo()))) == (0, "")
    assert json.loads((out_dir(round_one) / "local-analyst.check.json").read_text())["null"]


def test_reask_then_fixed_memo_is_accepted(round_one, tmp_path):
    assert hook(round_one, tmp_path / "m", stop("no json here"))[0] == 2  # SubagentStop blocked once
    assert hook(round_one, tmp_path / "m", stop(json.dumps(manual_memo())))[0] == 0
    chk = json.loads((out_dir(round_one) / "local-analyst.check.json").read_text())
    assert chk["ok"] and chk["attempts"] == 2


def test_memo_checked_against_the_case_question(round_one, tmp_path):
    m = manual_memo()
    m["events"].append({"id": "E7", "basis_refs": []})
    code, err = hook(round_one, tmp_path / "m", handback(json.dumps(m)))
    assert code == 2 and "not framed" in err


def test_wrong_seat_or_round_is_refused(round_one, tmp_path):
    m = dict(manual_memo(), seat="ensemble-analyst")
    code, err = hook(round_one, tmp_path / "m", handback(json.dumps(m)))
    assert code == 2 and "you are local-analyst" in err
    m = dict(manual_memo(), round=2, revision="Held.")
    assert hook(round_one, tmp_path / "m", handback(json.dumps(m)))[0] == 0  # second try: null, no re-ask
    chk = json.loads((out_dir(round_one) / "local-analyst.check.json").read_text())
    assert chk["null"] and "expects round 1" in chk["errors"][0]


def test_no_route_without_a_brief_or_open_round(round_one, tmp_path):
    # red-team has no brief in this case: nothing is routed, the seat isn't blocked
    assert hook(round_one, tmp_path / "m", handback("{}", seat="red-team")) == (0, "")
    assert not (out_dir(round_one) / "red-team.txt").exists()


def test_no_route_when_lock_expired(round_one, tmp_path):
    lock = json.loads((round_one / CID / "lock.json").read_text())
    lock["expires_utc"] = (now() - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (round_one / CID / "lock.json").write_text(json.dumps(lock))
    assert hook(round_one, tmp_path / "m", handback("not json")) == (0, "")
    assert not out_dir(round_one).exists()


def test_challenge_phase_routes_to_challenge_folder(staffed, tmp_path, q):
    brief.write_brief(CID, "local-analyst", RUN, root=staffed)
    for ph in ("r1_open", "r1_closed", "scenarios", "challenge"):
        case.set_phase(CID, ph, RUN, root=staffed, now=now())
    assert hook(staffed, tmp_path / "m", handback(json.dumps(manual_memo())))[0] == 0
    assert (out_dir(staffed, "challenge") / "local-analyst.json").exists()


def test_round_two_routes_to_r2(staffed, tmp_path):
    brief.write_brief(CID, "local-analyst", RUN, root=staffed)
    for ph in ("r1_open", "r1_closed", "scenarios", "challenge", "r2"):
        case.set_phase(CID, ph, RUN, root=staffed, now=now())
    m = dict(manual_memo(), round=2, revision="Held the track move because the members did not change.")
    assert hook(staffed, tmp_path / "m", handback(json.dumps(m)))[0] == 0
    assert (out_dir(staffed, "memos/r2") / "local-analyst.json").exists()


def test_hook_crash_never_traps_a_seat(tmp_path):
    p = subprocess.run([sys.executable, "-S", str(MEMO_HOOK)], input="{not json", capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "BLUEBIRD_HOOK_ERROR_DIR": "/tmp/bb-test-hook-errors", "BLUEBIRD_CASES_DIR": str(tmp_path), "BLUEBIRD_MEMO_DIR": str(tmp_path)})
    assert p.returncode == 0


def test_hook_crash_is_written_down(tmp_path):
    errs = tmp_path / "errs"
    p = subprocess.run([sys.executable, "-S", str(MEMO_HOOK)], input="{not json", capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "BLUEBIRD_HOOK_ERROR_DIR": str(errs),
                            "BLUEBIRD_CASES_DIR": str(tmp_path), "BLUEBIRD_MEMO_DIR": str(tmp_path)})
    assert p.returncode == 0
    files = list(errs.glob("h*Z-*.txt"))
    assert len(files) == 1 and re.fullmatch(r"h\d{8}T\d{6}Z-\d+\.txt", files[0].name)
    body = files[0].read_text()
    assert "memo_capture" in body and "Traceback" in body and "JSONDecodeError" in body


def test_no_error_file_on_a_normal_run(tmp_path):
    errs = tmp_path / "errs"
    p = subprocess.run([sys.executable, "-S", str(MEMO_HOOK)], input=json.dumps({"agent_type": None}),
                       capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "BLUEBIRD_HOOK_ERROR_DIR": str(errs),
                            "BLUEBIRD_CASES_DIR": str(tmp_path), "BLUEBIRD_MEMO_DIR": str(tmp_path)})
    assert p.returncode == 0 and not errs.exists()


def test_leftover_typed_numbers_recorded_as_unverified(round_one, tmp_path):
    m = manual_memo()
    m["bottom_line"] = "Lows near 28 with a 10 kt breeze."
    code, err = hook(round_one, tmp_path / "m", handback(json.dumps(m)))
    assert code == 2 and "typed numbers" in err
    assert hook(round_one, tmp_path / "m", handback(json.dumps(m)))[0] == 0
    chk = json.loads((out_dir(round_one) / "local-analyst.check.json").read_text())
    assert chk["ok"] and chk["attempts"] == 2 and chk["unverified_figures"] == ["28", "10"]
