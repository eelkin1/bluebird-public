"""`bb rehearse`: the offline question-matrix rehearsal (desk reliability segments 5-6).

Each scenario copies a recorded case from `cases/` (its question, saved data, the recorded run's
baseline inputs and the seats' real memos) into a scratch folder and plays the model's part
against the desk driver (`bb.desk next`, segment 9), the same code the live run calls: the driver
runs every step; the rehearsal hands back the recorded memos through the real memo hook when told
to spawn or resume, takes the default accept decision, fills the code-written skeleton, and reports the card
written and the push sent. Nothing is committed, no push is sent, no network is used.

A scenario passes when it ends where it says it should: `rendered`, `words_only` (a rendered
briefing with the no-number banner) or `stopped:<reason>` (a clean stop whose failure push was
recorded with that reason), and its own extra checks hold.

    python -m bb rehearse [--only ID ...] [--keep DIR]

prints one line per scenario and a JSON summary; exit 0 when all pass, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "ops" / "hooks" / "memo_capture.py"


@dataclass
class Scenario:
    id: str
    what: str
    case: str                       # recorded case under cases/
    source_run: str                 # recorded desk run whose inputs and memos are replayed
    expect: str                     # rendered | words_only | stopped:<reason>
    asked_utc: str                  # the "now" of the rehearsal (pre-flight, alert time)
    inputs_run: str | None = None   # take baseline_inputs.json from this run instead
    setup: Callable[[Path, "Scenario"], None] | None = None
    inputs_edit: Callable[[dict], None] | None = None   # e.g. drop a source to rehearse PARTIAL
    bad_first: tuple[str, ...] = ()     # seats whose first hand-back is not a memo (re-ask)
    bad_always: tuple[str, ...] = ()    # seats that never hand back a memo (null)
    # Seats added after the case was recorded (level 4.4b): hand back the recorded `from` seat's memo
    # re-labelled as this seat, with no moves, so a new seat is rehearsed end to end ({seat: from}).
    stand_ins: dict[str, str] = field(default_factory=dict)
    carries: bool = False           # a step is meant to break here and be stood in for (bb.desknext.carry_on)
    scout_reply: str | None = None      # a recorded-style Scout reply (bb/tests/fixtures/scout/), level 4.4b
    checks: list[Callable[[Path, "Scenario", str], str | None]] = field(default_factory=list)


# ---- the walk -------------------------------------------------------------------------------------

def _hook():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bluebird_memo_capture_rehearsal", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _relabel(text: str, seat: str) -> str:
    """A recorded memo handed back as another seat: its JSON block's seat changed and moves dropped
    (a move legal for one seat may not be for another). Prose before the block is kept."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            d, end = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(d, dict) and "seat" in d:
            d["seat"] = seat
            if "moves" in d:
                d["moves"] = []
            return text[:i] + json.dumps(d) + text[end:]
    return text


def walk(root: Path, sc: Scenario, run: str, die_after: int | None = None) -> tuple[str, str | None, str | None]:
    """Play the model's part against the driver (bb.desk next), exactly as the live run step does:
    spawn = hand back the recorded memos through the real memo hook; resume = round-two memos;
    decide = take the defaults; write = fill the skeleton's slots; write_cards = written; push = sent.
    `die_after`: the session vanishes after that many instructions, mid-step and without a word.
    Returns (outcome, last step, detail)."""
    from bb import case as bbcase, desknext
    cid = sc.case
    rdir = bbcase.run_dir(cid, run)
    srcd = REPO / "cases" / cid / "runs" / sc.source_run
    rdir.mkdir(parents=True, exist_ok=True)
    inputs = json.loads((REPO / "cases" / cid / "runs" / (sc.inputs_run or sc.source_run)
                         / "baseline_inputs.json").read_text())
    if sc.inputs_edit:
        sc.inputs_edit(inputs)
    (rdir / "baseline_inputs.json").write_text(json.dumps(inputs))
    now = datetime.fromisoformat(sc.asked_utc.replace("Z", "+00:00"))
    hook = _hook()
    log: list[str] = []

    def hand_back(seat: str, sub: str) -> None:
        src = srcd / sub / f"{seat}.txt"
        if seat == "scout" and sc.scout_reply and sub == "memos/r1":
            texts = [(REPO / "bb" / "tests" / "fixtures" / "scout" / sc.scout_reply).read_text()]
            # what the hook would have logged: the Scout fetched every page it cites but the last
            (rdir / "scout").mkdir(parents=True, exist_ok=True)
            urls = re.findall(r"url: (\S+)", texts[0])
            (rdir / "scout" / "fetched.txt").write_text("\n".join(urls[:-1]) + "\n")
        elif seat in sc.bad_always:
            texts = ["I looked at the data and think it will be cold.", "Still no memo, sorry."]
        elif not src.is_file() and seat in sc.stand_ins and (srcd / sub / f"{sc.stand_ins[seat]}.txt").is_file():
            texts = [_relabel((srcd / sub / f"{sc.stand_ins[seat]}.txt").read_text(), seat)] * 2
        elif not src.is_file():
            log.append(f"memo {sub}/{seat}: none recorded (seat null)")
            return
        else:
            # A recorded memo can't change, so on a re-ask (typed numbers refuse the first
            # hand-back, level BQ) the same text is handed back once more, as a seat would.
            texts = [src.read_text()] * 2
        if seat in sc.bad_first:
            texts.insert(0, '{"seat": "' + seat + '", "round": 1}')
        for t in texts:
            ask = hook.route(seat, t, "rehearsal")
            log.append(f"memo {sub}/{seat}: {'re-ask' if ask else 'filed'}")
            if not ask:
                break

    kw: dict = {}
    ins = desknext.next_instruction(cid, run, now=now, no_commit=True, offline=True, inputs_ready=True)
    for n in range(40):
        if die_after is not None and n >= die_after:
            return "died", ins["do"], None
        log.append(f"driver: {ins['do']}")
        kw = {}
        d = ins["do"]
        if d == "done":
            break
        if d == "spawn":
            sub = "challenge" if ins["round"] == "challenge" else "memos/r1"
            for s in ins["seats"]:
                hand_back(s["seat"], sub)
            kw["agents"] = {s["seat"]: f"agent-{s['seat']}" for s in ins["seats"]}
        elif d == "resume":
            for s in ins["seats"]:
                hand_back(s["seat"], "memos/r2")
        elif d == "write":
            # the model's part: fill every slot of the code-written skeleton (segment 10)
            from bb import skeleton
            dp = config.ROOT / ins["path"]
            dp.write_text(skeleton.stand_in_fill(dp.read_text()))
        elif d == "write_why":
            (config.ROOT / ins["path"]).write_text("Clouds thicken after midnight and the wind stays up, so the "
                                                    "fall should slow before the shift starts.\n")
        elif d == "write_cards":
            kw["cards"] = "written"
        elif d == "push":
            kw["pushed"] = "sent"
        elif d in ("decide", "review", "fix", "wait", "run_background"):
            pass
        ins = desknext.next_instruction(cid, run, now=now, no_commit=True, offline=True, **kw)
    (rdir / "rehearsal_log.txt").write_text("\n".join(log) + "\n")
    st = desknext.load(cid, run)
    last = st["log"][-1] if st["log"] else None
    if st["status"] == "locked":
        return "stopped:locked", "lock", st["notes"][-1] if st["notes"] else None
    if st["status"] == "failed":
        return f"stopped:{st['reason']}", last, st["notes"][-1] if st["notes"] else None
    if st["step"] != "done":
        return "stuck", last, f"driver did not finish ({st['step']})"
    if desknext._night_desk(cid):
        return "night_desk", None, ins.get("closing")
    return ("words_only" if st["words_only"] else "rendered"), None, ins.get("closing")


_STAGE: Path | None = None


def _stage() -> Path:
    """One scratch root for the whole rehearsal. Some modules bind paths under config.ROOT when
    they are first imported (bb.staff's seat folder), so the root must not change between
    scenarios; each scenario clears the written state instead."""
    global _STAGE
    if _STAGE is None or not _STAGE.is_dir():
        _STAGE = Path(tempfile.mkdtemp(prefix="bb-rehearse-"))
        # read-only repo folders the code looks up under config.ROOT (seat files, charter,
        # schemas, recorded data); written state (cases, alerts, ledger, out, ops/runs) stays here
        for name in (".claude", "knowledge", "schemas", "data", "docs", "evals", "config", "app", "bb"):
            if (REPO / name).exists():
                (_STAGE / name).symlink_to(REPO / name)
        (_STAGE / "ops").mkdir()
        for name in ("hooks", "policy", "run-steps", "prereg", "env"):
            if (REPO / "ops" / name).exists():
                (_STAGE / "ops" / name).symlink_to(REPO / "ops" / name)
    for name in ("cases", "alerts", "ledger", "out"):
        shutil.rmtree(_STAGE / name, ignore_errors=True)
    (_STAGE / "out").mkdir()
    return _STAGE


def run_one(sc: Scenario, keep: Path | None = None) -> dict:
    import os
    tmp = _stage()
    old_root, old_env = config.ROOT, os.environ.get("BLUEBIRD_CASES_DIR")
    try:
        dst = tmp / "cases" / sc.case
        src = REPO / "cases" / sc.case
        dst.mkdir(parents=True)
        shutil.copy(src / "question.json", dst / "question.json")
        if (src / "data").is_dir():
            shutil.copytree(src / "data", dst / "data")
        q = json.loads((src / "question.json").read_text())
        (dst / "phase.json").write_text(json.dumps({"case": sc.case, "phase": "framed", "tier": q["tier"],
                                                     "run_id": "i" + sc.source_run[1:], "history": []}))
        config.ROOT = tmp
        os.environ["BLUEBIRD_CASES_DIR"] = str(tmp / "cases")
        if sc.setup:
            sc.setup(tmp, sc)
        run = "d" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        outcome, step, detail = walk(tmp, sc, run)
        problems = [] if outcome == sc.expect else [f"ended {outcome}, expected {sc.expect}"]
        from bb import desknext
        carried = desknext.load(sc.case, run).get("carried") or []
        if bool(carried) != sc.carries:
            problems.append("carried on past " + "; ".join(f"{c['step']} ({c['reason']}): {c['why'][:120]}" for c in carried)
                            if carried else "nothing had to be stood in for")
        for chk in sc.checks:
            msg = chk(tmp, sc, run)
            if msg:
                problems.append(msg)
        if keep is not None:
            for name in ("cases", "alerts", "ledger", "out"):
                if (tmp / name).exists():
                    shutil.copytree(tmp / name, keep / sc.id / name, dirs_exist_ok=True)
        return {"id": sc.id, "what": sc.what, "pass": not problems, "outcome": outcome,
                "stopped_at": step, "detail": detail, "problems": problems}
    finally:
        config.ROOT = old_root
        if old_env is None:
            os.environ.pop("BLUEBIRD_CASES_DIR", None)
        else:
            os.environ["BLUEBIRD_CASES_DIR"] = old_env


# ---- scenario helpers ---------------------------------------------------------------------------

def _lock_by_other(root: Path, sc: Scenario) -> None:
    exp = (datetime.now(timezone.utc) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (root / "cases" / sc.case / "lock.json").write_text(json.dumps({"run_id": "d20261209T000000Z",
                                                                    "expires_utc": exp}))


def _left_at_r2(root: Path, sc: Scenario) -> None:
    p = root / "cases" / sc.case / "phase.json"
    ph = json.loads(p.read_text())
    ph.update(phase="r2", run_id="d20261209T142837Z")
    p.write_text(json.dumps(ph))


def _tier(tier: str):
    def setup(root: Path, sc: Scenario) -> None:
        for name in ("question.json", "phase.json"):
            p = root / "cases" / sc.case / name
            d = json.loads(p.read_text())
            d["tier"] = tier
            p.write_text(json.dumps(d))
    return setup


def _boston(root: Path, sc: Scenario) -> None:
    p = root / "cases" / sc.case / "question.json"
    q = json.loads(p.read_text())
    for e in q["events"]:
        e["place"] = {"kind": "station", "name": "Boston Logan airport (KBOS)", "station": "KBOS"}
        e["verifying_source"] = "KBOS ASOS"
    p.write_text(json.dumps(q))


def _asked_at_scenario_time(root: Path, sc: Scenario) -> None:
    """The case asked at the scenario's clock (staffing reads the lead from question.json)."""
    p = root / "cases" / sc.case / "question.json"
    q = json.loads(p.read_text())
    q["asked_utc"] = sc.asked_utc
    p.write_text(json.dumps(q))


def _night_desk_case(root: Path, sc: Scenario) -> None:
    """The recorded Friday-night freeze case turned into a K-ville night-desk case (level 4.4b): the
    question carries `night_desk`, and tonight's 9:34 ladder refresh is on record."""
    p = root / "cases" / sc.case / "question.json"
    q = json.loads(p.read_text())
    q.update(night_desk=True, tier="standard", asked_utc=sc.asked_utc)
    p.write_text(json.dumps(q))
    sd = root / "ops" / "runs" / "ladder" / "2026-12-11"
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "ld-2134.json").write_text(json.dumps({"slot": "ld-2134", "p_raw": 0.5, "night": "2026-12-11",
                                                 "paths": {"cold": 0.5, "ice": 0.0, "snow": 0.0, "nws": 0.0,
                                                           "other": 0.0}}))


def _desk_number_recorded(root: Path, sc: Scenario, run: str) -> str | None:
    p = root / "ops" / "runs" / "ladder" / "2026-12-11" / "desk.json"
    if not p.is_file():
        return "no desk.json: the team's number was not recorded"
    d = json.loads(p.read_text())
    if abs(d["delta_logodds"]) > 0.4 + 1e-9:
        return f"desk change {d['delta_logodds']} beyond the 0.4 backstop"
    if (root / "cases" / sc.case / "runs" / run / "briefing.md").is_file():
        return "the night desk wrote a briefing"
    if not d.get("why"):
        return "no checked why line recorded"
    return None


def _scout_ingested(root: Path, sc: Scenario, run: str) -> str | None:
    rdir = root / "cases" / sc.case / "runs" / run
    p = rdir / "scout.json"
    if not p.is_file():
        return "no scout.json"
    rec = json.loads(p.read_text())
    if not rec["items"] or not rec["suspect"]:
        return f"expected kept and suspect items, got {len(rec['items'])} kept, {len(rec['suspect'])} suspect"
    if "previous instructions" in p.read_text():
        return "suspect text copied into scout.json"
    fs = (rdir / "factsheet.md").read_text() if (rdir / "factsheet.md").is_file() else ""
    if "the Scout, unofficial" not in fs:
        return "the fact sheet has no Scout section"
    return None


def _published_before(root: Path, sc: Scenario) -> None:
    p = root / "cases" / sc.case / "phase.json"
    ph = json.loads(p.read_text())
    ph.update(phase="published", run_id="d20261208T120000Z")
    p.write_text(json.dumps(ph))


def _drop_ecmwf(inputs: dict) -> None:
    inputs["members"] = [m for m in inputs.get("members", []) if m.get("source") != "ecmwf"]
    inputs["partial"] = True
    inputs.setdefault("partial_reasons", []).append("rehearsal: ECMWF ensemble missing")


def _card_status(want: str):
    def chk(root: Path, sc: Scenario, run: str) -> str | None:
        b = root / "out" / "briefing_batch.json"
        if not b.is_file():
            return "no card batch written"
        txt = b.read_text()
        return None if f'"status": "{want}"' in txt else f"card status is not {want}"
    return chk


def _nulled(*seats: str):
    def chk(root: Path, sc: Scenario, run: str) -> str | None:
        rdir = root / "cases" / sc.case / "runs" / run
        for seat in seats:
            c = rdir / "memos" / "r1" / f"{seat}.check.json"
            if not c.is_file() or not json.loads(c.read_text()).get("null"):
                return f"{seat} should be null in round one"
        return None
    return chk


def _reasked_then_filed(seat: str):
    def chk(root: Path, sc: Scenario, run: str) -> str | None:
        c = root / "cases" / sc.case / "runs" / run / "memos" / "r1" / f"{seat}.check.json"
        d = json.loads(c.read_text()) if c.is_file() else {}
        return None if d.get("ok") and d.get("attempts") == 2 else f"{seat}: expected filed on attempt 2, got {d}"
    return chk


def _challenge_filed(seat: str):
    def chk(root: Path, sc: Scenario, run: str) -> str | None:
        c = root / "cases" / sc.case / "runs" / run / "challenge" / f"{seat}.check.json"
        d = json.loads(c.read_text()) if c.is_file() else {}
        return None if d.get("ok") else f"{seat}: challenge memo not filed ({d})"
    return chk


def _team_equals_baseline(root: Path, sc: Scenario, run: str) -> str | None:
    a = json.loads((root / "cases" / sc.case / "runs" / run / "assembled.json").read_text())
    off = [e["event"] for e in a["events"] if e.get("p_team") != e.get("p_base")]
    return f"team number moved with no seats: {off}" if off else None


def _confidence_measured(root: Path, sc: Scenario, run: str) -> str | None:
    """"""
    a = json.loads((root / "cases" / sc.case / "runs" / run / "assembled.json").read_text())
    bad = [e["event"] for e in a["events"] if e.get("p_team") is not None
           and (e.get("confidence") or {}).get("points") is None]
    return f"confidence has no measured points: {bad}" if bad else None


def _broken_phase(root: Path, sc: Scenario) -> None:
    (root / "cases" / sc.case / "phase.json").write_text("{not json")


def _no_push(root: Path, sc: Scenario, run: str) -> str | None:
    names = [p.name for p in (root / "alerts").glob("*.json")] if (root / "alerts").is_dir() else []
    return f"unexpected push record(s) {names}" if names else None


def _has_banner(root: Path, sc: Scenario, run: str) -> str | None:
    from bb import render
    md = root / "cases" / sc.case / "runs" / run / "briefing.md"
    if md.is_file() and render.words_only(sc.case, run) != md.read_text().startswith(render.words_only_banner()):
        return "the in-words label is on a briefing with a number, or missing from one without"
    return None


def _push_recorded(kind: str):
    def chk(root: Path, sc: Scenario, run: str) -> str | None:
        names = [p.name for p in (root / "alerts").glob("*.json")] if (root / "alerts").is_dir() else []
        want = f"brief-fail-{sc.case}-{run}.json" if kind == "fail" else f"brief-{sc.case}-{run}.json"
        return None if want in names else f"no {kind} push record ({want})"
    return chk


def _all_seats_filed(root: Path, sc: Scenario, run: str) -> str | None:
    """Every seat the recorded run had a memo from was staffed here and its memo filed (not null)."""
    rdir = root / "cases" / sc.case / "runs" / run
    src = REPO / "cases" / sc.case / "runs" / sc.source_run
    want = sorted(str(p.relative_to(src).with_suffix("")) for p in
                  list(src.glob("memos/*/*.txt")) + list(src.glob("challenge/*.txt")))
    bad = []
    for w in want:
        chk = rdir / f"{w}.check.json"
        if not chk.is_file() or not json.loads(chk.read_text()).get("ok"):
            bad.append(w)
    return f"memos not filed: {bad}" if bad else None


SCENARIOS = [
    Scenario("freeze-friday", "Freeze Friday night (temperature, moves, Red Team)",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             checks=[_push_recorded("briefing"), _all_seats_filed]),
    Scenario("snow-december", "Snow in December (members to day ten, past years after)",
             "rdu-snow-20261231-2", "d20261209T130708Z", "rendered", "2026-12-09T13:05:00Z",
             checks=[_push_recorded("briefing"), _all_seats_filed]),
    Scenario("rain-week", "How much rain this week (rain totals, one memo with label slips)",
             "rdu-rain-20261213", "d20261209T142837Z", "rendered", "2026-12-09T14:27:00Z",
             inputs_run="d20261209T150124Z", checks=[_push_recorded("briefing"), _all_seats_filed]),
    Scenario("rain-no-number", "The models' rain totals never came: the quick take's number stands in",
             "rdu-rain-20261213", "d20261209T142837Z", "rendered", "2026-12-09T14:27:00Z",
             checks=[_has_banner, _push_recorded("briefing")]),
    Scenario("locked-by-other", "Another run holds the case: stop quietly, that run will answer",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "stopped:locked", "2026-12-08T16:49:00Z",
             setup=_lock_by_other, checks=[_no_push]),
    Scenario("broken-state", "Case state unreadable: written over, the briefing still arrives",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             setup=_broken_phase, carries=True, checks=[_push_recorded("briefing")]),
    Scenario("retry-after-r2", "Retry after a run died at r2 (the 9 Dec lock-out)",
             "rdu-rain-20261213", "d20261209T142837Z", "rendered", "2026-12-09T15:01:00Z",
             inputs_run="d20261209T150124Z", setup=_left_at_r2, checks=[_push_recorded("briefing")]),
    Scenario("standard-tier", "A standard (not full) briefing",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             setup=_tier("standard"), checks=[_push_recorded("briefing")]),
    Scenario("boston", "The same question asked for Boston",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             setup=_boston, checks=[_push_recorded("briefing")]),
    Scenario("update-published", "A new briefing on a case already published",
             "rdu-snow-20261231-2", "d20261209T130708Z", "rendered", "2026-12-09T13:05:00Z",
             setup=_published_before, checks=[_push_recorded("briefing")]),
    Scenario("bad-memo-reask", "A seat's first hand-back is broken; the re-ask fixes it",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             bad_first=("local-analyst",), checks=[_reasked_then_filed("local-analyst"), _all_seats_filed]),
    Scenario("new-seat-mesoscale", "The Mesoscale seat (level 4.4b) hands back a broken memo, then files",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-09T14:00:00Z",  # 2-3 days out
             setup=_asked_at_scenario_time,
             bad_first=("mesoscale-analyst",), stand_ins={"mesoscale-analyst": "local-analyst"},
             checks=[_reasked_then_filed("mesoscale-analyst"), _all_seats_filed, _push_recorded("briefing")]),
    Scenario("new-seat-wildcard", "The Wildcard (level 4.4b) joins the challenge round beside the Red Team",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             bad_first=("wildcard",), stand_ins={"wildcard": "red-team"},
             checks=[_challenge_filed("wildcard"), _push_recorded("briefing")]),
    Scenario("night-desk", "The K-ville night desk (level 4.4b): four seats, the team's number on the ladder, no push",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "night_desk", "2026-12-12T02:40:00Z",
             setup=_night_desk_case,
             stand_ins={"wildcard": "red-team", "observations-analyst": "local-analyst"},
             checks=[_challenge_filed("wildcard"), _desk_number_recorded, _no_push]),
    Scenario("scout", "The Scout (level 4.4b) on a full briefing: its YAML checked by code, suspect items dropped",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             scout_reply="reply_mixed.txt", checks=[_scout_ingested, _push_recorded("briefing")]),
    Scenario("bad-memo-null", "A seat never hands back a memo; the run carries on without it",
             "rdu-rain-20261213", "d20261209T142837Z", "rendered", "2026-12-09T14:27:00Z",
             inputs_run="d20261209T150124Z", bad_always=("ensemble-analyst",),
             checks=[_nulled("ensemble-analyst"), _push_recorded("briefing")]),
    Scenario("source-down", "The European ensemble is missing: a partial briefing, not a failure",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             inputs_edit=_drop_ecmwf, checks=[_card_status("partial"), _push_recorded("briefing")]),
    Scenario("late-night", "Finishes in quiet hours: briefing published, no push",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-09T05:30:00Z",
             checks=[_no_push, _card_status("partial")]),
    Scenario("snow-three-families", "Trip snow from the three-ensemble blend: confidence measured",
             "sampleton-snow-20300304-3", "d20300301T110812Z", "rendered", "2030-03-01T11:08:00Z",
             checks=[_confidence_measured]),
    Scenario("no-seats", "Every seat fails: the team number is the baseline, said plainly",
             "rdu-freeze-20261211-2", "d20261208T165031Z", "rendered", "2026-12-08T16:49:00Z",
             bad_always=("ensemble-analyst", "local-analyst", "observations-analyst", "red-team"),
             checks=[_team_equals_baseline, _push_recorded("briefing")]),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb rehearse")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--keep", default=None, help="copy each scenario's scratch folder here")
    a = ap.parse_args(argv)
    keep = Path(a.keep) if a.keep else None
    results = [run_one(sc, keep) for sc in SCENARIOS if not a.only or sc.id in a.only]
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<18} {r['outcome']:<22} "
              f"{'; '.join(r['problems']) or ''}")
    print(json.dumps({"passed": sum(r["pass"] for r in results), "total": len(results), "results": results},
                     indent=1))
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
