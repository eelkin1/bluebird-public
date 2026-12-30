"""The live run calls this until it prints DONE and does exactly the one thing each call asks:

    python -m bb.desk next --case CASE --run RUN [--agent SEAT=AGENT_ID ...] [--pushed sent|failed]
                           [--reject SEAT:CODE=reason ...] [--accept-novel SEAT:CODE=reason ...]
                           [--no-commit] [--offline]

Each call does every mechanical step it can (lock, pre-flight, phases, baseline, staffing, briefs,
assembly, render, card, push decision, ledger, unlock, records) and stops at the first thing only
the model can do, printing one JSON instruction with `do`:"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402
from bb import case as bbcase  # noqa: E402
from bb import cards  # noqa: E402

PY = "uv run --frozen python -m"
CRASHED = 99


# ---- state --------------------------------------------------------------------------------------

def _state_path(case: str, run: str) -> Path:
    return bbcase.run_dir(case, run) / "desk_state.json"


def load(case: str, run: str) -> dict:
    p = _state_path(case, run)
    if p.is_file():
        try:
            return json.loads(p.read_text())
        except ValueError:                 # cut off mid-write: start this run's steps again, its files are kept
            pass
    return {"schema": "desk_state.v1", "case": case, "run": run, "step": "start", "status": "ok",
            "reason": None, "partial": False, "words_only": False, "notes": [], "gaps": [],
            "agents": {}, "seats": {}, "push": "none", "card": "none", "records": "none", "log": []}


def save(st: dict) -> None:
    p = _state_path(st["case"], st["run"])
    p.parent.mkdir(parents=True, exist_ok=True)
    from bb.output import atomic_write
    atomic_write(p, (json.dumps(st, indent=1) + "\n").encode())


def _call(main, argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            code = main(argv)
        except SystemExit as e:
            code = int(e.code) if isinstance(e.code, int) else int(bool(e.code))
        except Exception as e:  # noqa: BLE001 - a crash inside a step is that step failing, never the run ending
            buf = io.StringIO(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}))
            return CRASHED, buf.getvalue()
    return int(code or 0), buf.getvalue()


def _json(text: str) -> dict:
    for chunk in (text, text[text.find("{"):] if "{" in text else ""):
        try:
            out = json.loads(chunk)
            if isinstance(out, dict):
                return out
        except ValueError:
            continue
    return {}


def _clock(st: dict, label: str) -> None:
    """"""
    st.setdefault("timing", []).append([label, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")])


def _log(st: dict, name: str, code: int) -> None:
    st["log"].append(f"{name}: exit {code}")
    _clock(st, name)


def fail(st: dict, reason: str, why: str) -> None:
    """The run stops here"""
    if st["status"] != "failed":
        st.update(status="failed", reason=reason)
        st["notes"].append(f"failed at {st['step']}: {why[:300]}")
    st["step"] = "fail_push"


# Where a run goes on from when a step can't finish. Each target finds what it needs already in place (carry_on sees to it).
ONWARD = {"start": "pull_again", "pull_again": "baseline", "pull": "baseline", "baseline": "r1_done", "early_written": "r1_open",
          "r1_open": "r1_done", "r1_spawned": "r1_done", "r1_done": "r2_done", "rt_spawned": "r2_done", "challenge_done": "r2_done",
          "r2_resumed": "r2_done", "r2_done": "decided", "decided": "write", "write": "written", "written": "reviewed",
          "editor_spawned": "reviewed", "reviewed": "publish", "cards_written": "publish", "held": "publish", "publish": "push_now",
          "requests_written": "push_now", "taps": "push_now", "push_now": "finish", "pushed_brief": "finish",
          "fail_push": "finish", "pushed_fail": "finish", "finish": "done"}


def carry_on(st: dict, reason: str, why: str) -> None:
    """A step failed: put the next best thing in its place and go on, so the briefing still arrives."""
    from bb import carryon
    case, run, at = st["case"], st["run"], st["step"]
    if _night_desk(case) or not carryon.question(case).get("events"):
        return fail(st, reason, why)
    why = " ".join(str(why).split())
    st.setdefault("carried", []).append({"step": at, "reason": reason, "why": why[:300]})
    st["notes"].append(f"carried on past {at} ({reason}): {why[:200]}")
    to = ONWARD.get(at, "finish")
    if to == "pull_again" and st.get("inputs_ready"):
        to = "baseline"
    order = list(ONWARD)
    n = order.index(to) if to in order else len(order)
    if n >= order.index("r1_done"):
        carryon.baseline(case, run, "the models' numbers didn't come through")
    if order.index("write") <= n < order.index("fail_push") and not carryon._read(bbcase.run_dir(case, run) / "assembled.json").get("events"):
        carryon.assembled(case, run, why)
        carryon.fill(case, run)
    if to == "written":
        carryon.draft(case, run)
    if order.index("reviewed") <= n < order.index("fail_push") and not (bbcase.run_dir(case, run) / "briefing.md").is_file():
        carryon.briefing(case, run)
    st["step"] = to


def phase(st: dict, to: str) -> bool:
    """Move the case's phase."""
    code, out = _call(bbcase.main, ["phase", st["case"], "--to", to, "--run", st["run"]])
    _log(st, f"phase {to}", code)
    if not code:
        return True
    why = _json(out).get("error", out)
    if _night_desk(st["case"]):
        fail(st, "case_state", why)
        return False
    if not bbcase.holds_lock(st["case"], st["run"]):
        try:
            bbcase.acquire(st["case"], st["run"])
        except bbcase.CaseError as e:
            st.update(status="locked", step="done")
            st["notes"].append(str(e))
            return False
    st.setdefault("carried", []).append({"step": st["step"], "reason": "case_state", "why": str(why)[:300]})
    st["notes"].append(f"phase set to {to} past a refusal: {str(why)[:160]}")
    bbcase.force_phase(st["case"], to, st["run"])
    return True


def advance_to(st: dict, target: str) -> bool:
    """Walk the case's phase forward one legal step at a time to `target`."""
    try:
        cur = bbcase.read_phase(st["case"])["phase"]
    except bbcase.CaseError:
        return phase(st, target)
    order = bbcase.PHASES
    if order.index(cur) >= order.index(target):
        return True
    for ph in order[order.index(cur) + 1: order.index(target) + 1]:
        if ph == "edited":
            continue
        if not phase(st, ph):
            return False
    return True


def _place_key(case: str) -> str:
    """The case's own place"""
    from bb import casewindow
    return casewindow.default_place(case) or "krdu"


# ---- steps --------------------------------------------------------------------------------------

def step_start(st: dict, now: datetime | None) -> dict | None:
    from bb import preflight
    case, run = st["case"], st["run"]
    if (config.ROOT / "ops" / "PAUSE").exists():   # level 5.1: paused = baseline only, no seats (section 25)
        fail(st, "paused", "ops/PAUSE exists: the team doesn't meet; the quick take stands")
        return None
    from bb import lockstate                         # the lock (step 2 L1): agent or K-ville files differ from
    lk = lockstate.state(config.ROOT)
    if lk["blocked"]:
        fail(st, "locked", f"{lk['say']}: the team doesn't meet; the quick take stands")
        return None
    code, out = _call(bbcase.main, ["lock", case, "--run", run])
    _log(st, "lock", code)
    if code:
        try:
            bbcase.acquire(case, run)
            code = 0
        except bbcase.CaseError:
            pass
    if code:   # another run is on the case: stop quietly, that run will answer
        st.update(status="locked", step="done")
        st["notes"].append(_json(out).get("error", "case is locked by another run"))
        return None
    argv = ["--case", case, "--run", run] + (["--now", now.strftime("%Y-%m-%dT%H:%M:%SZ")] if now else []) \
        + ([] if st.get("offline") else ["--sources"])
    code, out = _call(preflight.main, argv)
    _log(st, "preflight", code)
    pf = _json(out)
    st["gaps"] += pf.get("gaps", [])
    st["notes"] += pf.get("notes", [])
    if code in (preflight.STOP, CRASHED):
        from bb import carryon
        if _night_desk(case) or not carryon.question(case).get("events"):
            fail(st, "preflight", pf.get("say", "pre-flight stopped the run"))
            return None
        st["notes"].append("pre-flight objected, went ahead: " + str(pf.get("say") or pf.get("error"))[:200])
    if not phase(st, "baseline"):
        return None
    if st.get("inputs_ready"):            # rehearsal: recorded inputs already in the run folder
        st["step"] = "baseline"
        return None
    st["step"] = "pull"
    return start_pull(st)


def start_pull(st: dict) -> dict:
    """The folder first"""
    st["step"] = "pull"
    st["pull_log"] = f"out/pull-{st['run']}.log"
    case, run, log = st["case"], st["run"], st["pull_log"]
    (config.ROOT / log).parent.mkdir(parents=True, exist_ok=True)
    st["pull_starts"] = st.get("pull_starts", 0) + 1
    return {"do": "run_background", "command": f"{PY} bb pull --full --case {case} --run {run} > {log} 2>&1",
            "say": "Start the full model pull in the background (run_in_background on), then call next."}


PULL_WAITS = 4            # each wait is up to ten minutes; the pull's own deadline is far shorter


def step_pull(st: dict) -> dict | None:
    from bb import waitlog
    log = config.ROOT / st["pull_log"]
    done, tail = waitlog.found(log, ["next: bb baseline", "bb pull --full:"])
    if not done and st.get("pull_waited") and not log.exists() and st.get("pull_starts", 1) < 2:
        st["notes"].append("the pull never started; started again")
        return start_pull(st)
    st["pull_waits"] = st.get("pull_waits", 0) + (not done)
    if not done and st["pull_waits"] > PULL_WAITS:
        carry_on(st, "pull_failed", "the model pull never finished")
        return None
    if not done:
        st["pull_waited"] = True
        return {"do": "wait", "command": f'{PY} bb.waitlog {st["pull_log"]} --until "next: bb baseline" '
                                         f'--until "bb pull --full:"',
                "say": "Wait for the pull (Bash timeout 600000), then call next."}
    lines = log.read_text(errors="replace").splitlines()
    if any(ln.startswith("PARTIAL:") for ln in lines):
        st["partial"] = True
        st["partial_gaps"] = [ln[len("PARTIAL: "):] for ln in lines if ln.startswith("PARTIAL:")]
        st["gaps"] += st["partial_gaps"]
    err = [ln for ln in lines if ln.startswith("bb pull --full:")]
    if err and not any(ln.startswith("next: bb baseline") for ln in lines):
        if st.get("pull_starts", 1) < 2 and not _night_desk(st["case"]):     # most refusals are a busy server: ask once more
            st["notes"].append(f"the pull failed, started again: {err[-1][:160]}")
            return start_pull(st)
        carry_on(st, "pull_failed", err[-1])
        return None
    st["step"] = "baseline"
    if design_row(st):
        from bb import designer
        with contextlib.suppress(Exception):
            designer.gather_ahead(st["case"], st["run"])
    return None


def step_baseline(st: dict) -> dict | None:
    from bb import baseline, desk, staff
    case, run = st["case"], st["run"]
    wn3ref = None
    if not st.get("offline"):
        code, out = _call(desk.main, ["wn3", "--case", case, "--run", run])
        _log(st, "wn3", code)
        w = _json(out)
        if code == 0 and w.get("ok") and (w.get("events") or w.get("reach")):
            wn3ref = w.get("ref")
        st["gaps"] += [f"WeatherNext: {g}" for g in w.get("gaps", [])]
    st["wn3_ref"] = wn3ref
    code, out = _call(baseline.main, ["--case", case, "--run", run] + (["--wn3", wn3ref] if wn3ref else []))
    _log(st, "baseline", code)
    b = _json(out)
    if code == baseline.NO_NUMBER:
        st["words_only"] = True
    elif code:
        from bb import carryon
        b = carryon._read(bbcase.run_dir(case, run) / "baseline.json")       # written by an earlier try of this step
        if not b.get("events"):
            if _night_desk(case):
                fail(st, "other", _json(out).get("error", out))
                return None
            why = str(_json(out).get("error", out))
            st.setdefault("carried", []).append({"step": "baseline", "reason": "no_baseline", "why": why[:300]})
            st["gaps"].append("the computer models' numbers didn't come through; the forecasters' own odds stand in")
            carryon.baseline(case, run, why)
            st["words_only"] = True
    bases = {e.get("basis") or "" for e in b.get("events", [])}
    if not st.get("offline"):
        from bb import official
        place = _place_key(case)
        if st["words_only"] or any(x.endswith("history") or x.startswith(("snow_members", "precip_members")) for x in bases):
            flags = ["--forecast", "--afd"] if st["words_only"] else []
            if any(x.endswith("history") or x.startswith(("snow_members", "precip_members")) for x in bases):
                flags.append("--cpc")
            code, out = _call(official.main, ["--place", place, *flags, "--case", case])
            _log(st, "official", code)
            st["official_ref"] = _json(out).get("ref")
        from bb import guidance
        code, _ = _call(guidance.main, ["record", "--case", case, "--run", run])
        _log(st, "guidance", code)
        from bb import officiallog   # combined plan step 0: the official forecast and the Blend, logged beside the call
        try:                         # logging only: never stops or changes the call
            code, _ = _call(officiallog.main, ["call", "--case", case, "--run", run])
        except Exception:  # noqa: BLE001
            code = 3
        _log(st, "officiallog", code)
    code, out = _call(staff.main, ["--case", case, "--run", run])
    _log(st, "staff", code)
    if code and _night_desk(case):
        fail(st, "other", _json(out).get("error", out))
        return None
    if code:
        st.setdefault("carried", []).append({"step": "baseline", "reason": "staffing", "why": str(_json(out).get("error", out))[:300]})
        staff.usual_team(case, run)
    if not st.get("offline"):
        from bb import ground                     # closed roads, river crests, warnings: every forecaster reads them
        try:
            ground.write(case, run)
        except Exception as x:  # noqa: BLE001 - the briefing goes on without it, and says so
            st["gaps"].append(f"road and river reports: {type(x).__name__}")
    code, out = _call(desk.main, ["briefs", "--case", case, "--run", run])
    _log(st, "briefs", code)
    br = _json(out)
    st["seats"] = {"round_one": br.get("round_one", []) if code == 0 else [],
                   "challenge": br.get("challenge", []) if code == 0 else []}
    if code:
        st["notes"].append("no seat briefs; the team number is the baseline")
    if not st["seats"]["round_one"]:
        st["step"] = "r1_done"           # nothing to spawn: segment 8 carries on to assembly
        return None
    st["step"] = "r1_open"
    return early_edition(st)


# ---- the early edition (step 4 Q1, JC-S4-2) -------------------------------------------------------

EARLY_BATCH = "out/early_batch.json"


def _question(case: str) -> dict:
    try:
        return json.loads((bbcase.case_path(case) / "question.json").read_text())
    except (OSError, ValueError):
        return {}


def early_edition(st: dict) -> dict | None:
    """The morning briefing only: before the forecasters start (the Chief is blocked while they work), code's own
    answer goes to the app with a show-from time just before 7:00, marked "team still meeting". The finished
    briefing overwrites it, so a run that is late or dies still leaves an answer on screen. Never stops the run."""
    from bb import briefing
    from bb.morningbrief import cfg
    case, run = st["case"], st["run"]
    e = cfg().get("early") or {}
    if st.get("smoke") or st.get("offline") or not case.startswith("morning-") or e.get("minutes_before") is None:
        return None
    now = datetime.now(timezone.utc)
    try:
        rel = _question(case).get("release_utc")
        release = datetime.fromisoformat(rel.replace("Z", "+00:00")) if rel else now
        c = briefing.early_card(case, run, cards.utc_text(release - timedelta(minutes=float(e["minutes_before"]))),
                                cards.utc_text(max(release, now) + timedelta(minutes=float(e["late_minutes"]))), now,
                                partial=st["partial"])
        if c is None:                    # words only: code has no answer to show early
            return None
        batch = config.ROOT / EARLY_BATCH
        batch.unlink(missing_ok=True)
        cards.add_to_batch(batch, c)
    except Exception as x:  # noqa: BLE001 - the briefing matters more than its early edition
        st["notes"].append(f"no early edition: {type(x).__name__}: {str(x)[:120]}")
        _log(st, "early edition", 1)
        return None
    _log(st, "early edition", 0)
    st["step"] = "early_written"
    return {"do": "write_cards", "batch": EARLY_BATCH,
            "say": "The early edition: write it to the app as the run step's 'Writing cards to the app' says, then "
                   "call next --cards written (or --cards failed). The page shows it only from just before 7:00."}


def step_early_written(st: dict, result: str | None) -> dict | None:
    st["early"] = "written" if result == "written" else "failed"
    if st["early"] == "failed":
        st["notes"].append("the early edition was not written to the app")
    st["step"] = "r1_open"
    return None


def time_round(st: dict, name: str) -> None:
    """Give this round a latest finish on a morning with a 7:00 release (JC-S4-3; bb/deadline.py)."""
    from bb import deadline
    from bb.morningbrief import cfg
    try:
        deadline.close_stage()
        rel = _question(st["case"]).get("release_utc")
        r = (cfg().get("rounds") or {}).get(name)
        if not rel or not r or st.get("smoke") or st.get("offline"):
            return
        now = datetime.now(timezone.utc)
        until = max(datetime.fromisoformat(rel.replace("Z", "+00:00")) - timedelta(minutes=float(r["before_release_min"])),
                    now + timedelta(minutes=float(r["at_least_min"])))
        deadline.open_stage(name, until)
        st.setdefault("round_until", {})[name] = cards.utc_text(until)
    except Exception as x:  # noqa: BLE001 - an untimed round is today's behaviour
        st["notes"].append(f"{name} not timed: {type(x).__name__}: {str(x)[:120]}")


def end_round(st: dict, name: str) -> None:
    from bb import deadline
    stopped = deadline.close_stage()
    if stopped:
        what = f"{'round one' if name == 'r1' else 'the Red Team'} ran out of time; stopped: " + ", ".join(sorted(set(stopped)))
        st["notes"].append(what)
        st["gaps"].append(what)


def step_r1_open(st: dict) -> dict | None:
    if not phase(st, "r1_open"):
        return None
    st["step"] = "r1_spawned"
    time_round(st, "r1")
    return {"do": "spawn", "round": "r1", "seats": st["seats"]["round_one"],
            "say": "Spawn every seat in one message, in parallel: prompt = its brief path only; model as "
                   "printed (leave it out when null). A seat marked inline (the Scout, which cannot read files) "
                   "gets the full text of its brief file as its prompt instead, exactly as written (Read it "
                   "first). Wait for all, then call next with --agent SEAT=AGENT_ID for each seat."}


def step_r1_spawned(st: dict, agents: dict[str, str]) -> dict | None:
    st["agents"].update(agents)
    end_round(st, "r1")
    st["step"] = "r1_done"
    return None


def step_r1_done(st: dict) -> dict | None:
    from bb import desk
    case, run = st["case"], st["run"]
    if not advance_to(st, "r1_closed"):
        return None
    if (bbcase.run_dir(case, run) / "scout" / "reply.txt").is_file():
        from bb import scoutingest
        code, out = _call(scoutingest.main, ["--case", case, "--run", run])
        _log(st, "scout-ingest", code)
        if code:
            st["notes"].append("the Scout's reply was not one YAML list; no outside evidence this run")
    code, out = _call(desk.main, ["provisional", "--case", case, "--run", run])
    _log(st, "provisional", code)
    if code:
        st["notes"].append("provisional assembly refused; the Red Team sees round-one memos only")
    if not advance_to(st, "challenge"):
        return None
    if st["seats"].get("challenge"):
        st["step"] = "rt_spawned"
        time_round(st, "challenge")
        return {"do": "spawn", "round": "challenge", "seats": st["seats"]["challenge"],
                "say": "Spawn the Red Team now: prompt = its brief path only; model as printed (leave it out "
                       "when null). Wait for it, then call next with --agent SEAT=AGENT_ID."}
    st["step"] = "challenge_done"
    return None


def step_challenge_done(st: dict) -> dict | None:
    from bb import desk
    case, run = st["case"], st["run"]
    code, _ = _call(desk.main, ["challenge", "--case", case, "--run", run])
    _log(st, "challenge", code)
    if not advance_to(st, "r2"):
        return None
    msg = f"Round two: read cases/{case}/runs/{run}/challenge/for-seats.md and hand back your round 2 memo."
    resume = [{"seat": s["seat"], "agent_id": st["agents"][s["seat"]], "message": msg}
              for s in st["seats"].get("round_one", []) if st["agents"].get(s["seat"]) and not s.get("inline")]
    if not resume:
        st["step"] = "r2_done"
        return None
    st["step"] = "r2_resumed"
    return {"do": "resume", "round": "r2", "seats": resume,
            "say": "Resume each seat by its agent id (SendMessage to that agent) with exactly its message, all "
                   "in parallel, and wait. Never spawn a fresh seat: if a resume fails, its round-one memo "
                   "stands. Then call next."}


def proposed_moves(case: str, run: str) -> list[dict]:
    from bb import desk
    acc = desk.build_accept(bbcase.run_dir(case, run), {}, {}, final=True)
    out = []
    for m in acc["moves"]:
        if m.get("closed"):              # a number no forecaster may change: nothing for the Chief to decide
            continue
        out.append({"seat": m["seat"], "code": m["mechanism_code"], "event": m["event"], "form": m["form"],
                    "magnitude": m["magnitude"], "target": m["target"],
                    "default": "accepted" if m["accepted"] else f"not accepted: {m['reason']}",
                    "red_team": m.get("red_team")})
    return out


def unverified_figures(case: str, run: str) -> dict[str, list[str]]:
    """Numbers a seat typed into an accepted memo (the hook lists them in check.json)"""
    rdir = bbcase.run_dir(case, run)
    out: dict[str, list[str]] = {}
    for sub in ("memos/r1", "memos/r2", "challenge"):
        d = rdir / sub
        for p in sorted(d.glob("*.check.json")) if d.is_dir() else []:
            try:
                c = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if c.get("ok") and c.get("unverified_figures"):
                seat = p.name[: -len(".check.json")]
                out[seat] = list(dict.fromkeys(out.get(seat, []) + list(c["unverified_figures"])))
    return out


def step_r2_done(st: dict) -> dict | None:
    moves = proposed_moves(st["case"], st["run"])
    if not moves:
        st["step"] = "decided"
        return None
    st["step"] = "decided"
    st["awaiting_decision"] = True
    out = {"do": "decide", "moves": moves,
           "verdicts": f"cases/{st['case']}/runs/{st['run']}/challenge/red-team.json",
           "say": "Read each seat's latest memo and the Red Team's verdicts. Registered moves stand unless you "
                  "reject one; a novel move the Red Team rebutted enters only if you accept it. Then call next "
                  "with --reject SEAT:CODE=\"reason\" for each move you reject and --accept-novel "
                  "SEAT:CODE=\"reason\" for each rebutted novel move you accept (or neither)."}
    figs = unverified_figures(st["case"], st["run"])
    if figs:
        out["unverified_figures"] = figs
        out["say"] += (" Some memos still type figures no code stands behind (unverified_figures): weigh the "
                       "argument, not those numbers.")
    return out


def step_decided(st: dict, rejects: list[str], novel: list[str]) -> dict | None:
    from bb import assemble as bbasm
    from bb import carryon, desk
    case, run = st["case"], st["run"]
    code, out = _call(desk.main, ["accept", "--case", case, "--run", run]
                      + [f"--reject={r}" for r in rejects] + [f"--accept-novel={n}" for n in novel])
    _log(st, "accept", code)
    if code:
        if not st.pop("decision_retry", False) and (rejects or novel):
            st["decision_retry"] = True
            return {"do": "decide", "moves": proposed_moves(case, run), "error": str(_json(out).get("error", out))[:300],
                    "say": "Code refused that answer (see error). Call next again with corrected --reject / "
                           "--accept-novel (SEAT:CODE=\"reason\")."}
        if _night_desk(case):
            fail(st, "assemble_failed", _json(out).get("error", out))
            return None
        st.setdefault("carried", []).append({"step": "decided", "reason": "decision", "why": str(_json(out).get("error", out))[:300]})
        code, out = _call(desk.main, ["accept", "--case", case, "--run", run])      # the defaults the moves came with
        if code:
            carryon._write(bbcase.run_dir(case, run) / "accept.json", {"moves": [], "notes": []})
    st.pop("awaiting_decision", None)
    st["accept"] = _json(out)
    code, out = _call(bbasm.main, ["--case", case, "--run", run])
    _log(st, "assemble", code)
    if code and _night_desk(case):
        fail(st, "assemble_failed", _json(out).get("error", out))
        return None
    if code and not carryon._read(bbcase.run_dir(case, run) / "assembled.json").get("events"):
        why = str(_json(out).get("error", out))
        st.setdefault("carried", []).append({"step": "decided", "reason": "assemble_failed", "why": why[:300]})
        st["gaps"].append("the forecasters' changes couldn't be combined, so the number is the computer models' own")
        carryon._write(bbcase.run_dir(case, run) / "accept.json", {"moves": [], "notes": []})
        code, out = _call(bbasm.main, ["--case", case, "--run", run])               # the models' numbers, no moves
        if code:
            carryon.assembled(case, run, why)
    filled = carryon.fill(case, run)             # an event code can't count gets the forecasters' own odds
    if filled:
        st["filled"], st["words_only"] = filled, False
    if not advance_to(st, "assembled"):
        return None
    st["step"] = "write"
    night = _night_desk(case)
    if night:                        # K-ville night desk (4.4b, JC-148): the number goes on the ladder card,
        from bb import nightdesk     # not a briefing; no card or push of its own in v1.1
        now = datetime.fromisoformat(st["now"].replace("Z", "+00:00")) if st.get("now") else datetime.now(timezone.utc)
        st["step"] = "why"
        st["night"] = night.isoformat()
    return None


def step_why(st: dict) -> dict:
    """"""
    rd = f"cases/{st['case']}/runs/{st['run']}"
    st["step"] = "why_written"
    st["why_tries"] = st.get("why_tries", 0) + 1
    return {"do": "write_why", "path": f"{rd}/why.txt",
            "read": [f"{rd}/accept.json", f"{rd}/assembled.json", f"{rd}/memos/", f"{rd}/challenge/"],
            "say": ("Write ONE line (Write tool) to `path`: why tonight's cold odds are what they are, in physical "
                    "terms (clouds, wind, dew point, timing), from the accepted moves and the memos. No digits, no "
                    "odds words, nothing about grace being called or leaving the tent; under 160 characters. "
                    "Code checks it, then shows it on the K-ville card. Then call next.")
                   + (f" Your last line was refused: {st['why_error']}" if st.get("why_error") else "")}


def step_why_written(st: dict) -> dict | None:
    from bb import nightdesk
    case, run = st["case"], st["run"]
    wf = bbcase.run_dir(case, run) / "why.txt"
    _, err = nightdesk.check_why(wf.read_text(errors="replace")) if wf.is_file() else (None, "no why.txt written")
    if err and st.get("why_tries", 0) < 2:
        st["why_error"] = err
        st["step"] = "why"
        return None
    if err:
        st["notes"].append(f"no why line tonight: {err}")
        wf.unlink(missing_ok=True)
    now = datetime.fromisoformat(st["now"].replace("Z", "+00:00")) if st.get("now") else datetime.now(timezone.utc)
    argv = ["record", "--night", st["night"], "--now", now.strftime("%Y-%m-%dT%H:%M:%SZ"), "--case", case]
    code, out = _call(nightdesk.main, argv + ([] if st.get("no_commit") else ["--run", run]))
    _log(st, "nightdesk record", code)
    if code:
        st["notes"].append("night desk number not recorded: " + (_json(out).get("note") or out)[:200])
    st["step"] = "finish"
    return None


def _night_desk(case: str):
    """The night a night-desk case is about, or None for any other case."""
    from bb import nightdesk
    try:
        return nightdesk.night_of_question(json.loads((bbcase.case_path(case) / "question.json").read_text()))
    except (OSError, ValueError, KeyError):
        return None


WRITE_RULES = ("replace the two <<WRITE: ...>> slots in draft.md with your briefing, written as "
               "knowledge/good-briefing.md describes, citing numbers from factsheet.md; keep code's other "
               "lines exactly as written")
LINT_TRIES = 3
WRITE_TRAPS = ("Type no digits in your prose except clock times such as '9 pm': a figure appears only by "
               "{{ref:...}}. Never write the odds words almost no chance, very "
               "unlikely, unlikely, even odds, likely, very likely or almost certain, not even in ordinary "
               "prose ('the wind likely eases'): say 'probably', 'should' or 'may' instead; code adds the "
               "odds words with their numbers. ")


def desk_jobs(case: str, run: str) -> dict | None:
    from bb import desk
    return desk._jobs(bbcase.run_dir(case, run))


def step_write(st: dict) -> dict:
    """Code writes the skeleton (bb.skeleton, segments 10-11); the model fills only its slots."""
    from bb import skeleton
    case, run = st["case"], st["run"]
    rd = f"cases/{case}/runs/{run}"
    st["step"] = "written"
    st["lint_tries"] = 0
    partial = (st.get("partial_gaps") or ["see the sources list"]) if st["partial"] else []
    now = datetime.fromisoformat(st["now"].replace("Z", "+00:00")) if st.get("now") else None
    if (jobs := desk_jobs(case, run)):
        try:                             # how it could fail, ready for the draft (bb.failsigns)
            from bb import failsigns
            failsigns.collect(bbcase.run_dir(case, run), _question(case), jobs)
        except Exception as x:  # noqa: BLE001 - the briefing goes out without that line
            st["notes"].append(f"how it could fail: {type(x).__name__}: {str(x)[:120]}")
    try:
        skeleton.write(case, run, wn3_ref=st.get("wn3_ref"), partial_gaps=partial, words_only=st["words_only"],
                       official_ref=st.get("official_ref"), now=now)
    except Exception as x:  # noqa: BLE001 - a plain draft does; the forecasters' work is what matters
        from bb import carryon
        st.setdefault("carried", []).append({"step": "write", "reason": "skeleton", "why": f"{type(x).__name__}: {str(x)[:200]}"})
        carryon.draft(case, run)
    reads = ["knowledge/good-briefing.md", f"{rd}/factsheet.md", f"cases/{case}/question.json", f"{rd}/memos/",
             f"{rd}/challenge/red-team.json"]
    if (bbcase.run_dir(case, run) / "ground.md").is_file():
        reads.append(f"{rd}/ground.md")
    return {"do": "write", "path": f"{rd}/draft.md", "read": reads, "rules": WRITE_RULES,
            "words_only": st["words_only"], "partial": st["partial"], "official_ref": st.get("official_ref"),
            "gaps": st["gaps"][-10:],
            "say": ("Code has written draft.md and factsheet.md. Read knowledge/good-briefing.md (what a good "
                    "briefing is), the fact sheet and the memos, then replace the two <<WRITE: ...>> slots with "
                    "your briefing (Edit tool): the answer first, above the fold; details below it. Cite numbers "
                    "only by pasting placeholders from the fact sheet. Keep code's other lines as they are. "
                    + WRITE_TRAPS
                    + ("No event has a number: words only; code adds the label. " if st["words_only"] else "")
                    + "If something he asked is still open (a road, a river, a ferry, a closing time), go and find it: ground.md "
                      "first, then the web. Say where it came from and when. Then call next.")}


def step_written(st: dict) -> dict | None:
    from bb import lint, render
    case, run = st["case"], st["run"]
    rd = f"cases/{case}/runs/{run}"
    code, out = _call(lint.main, ["--case", case, "--run", run])
    _log(st, "lint", code)
    if code:
        st["lint_tries"] = st.get("lint_tries", 0) + 1
        errs = _json(out).get("errors", [])
        if st["lint_tries"] < LINT_TRIES and code != CRASHED:
            return {"do": "fix", "path": f"{rd}/draft.md",
                    "errors": [f"{e.get('text')!r}: {e.get('why')}" for e in errs][:12],
                    "say": "Rewrite draft.md to fix these (Write tool), then call next."}
        from bb import carryon
        did = carryon.repair(case, run)          # the good sentences go out; the ones code can't stand behind don't
        st.setdefault("carried", []).append({"step": "written", "reason": "lint_failed", "why": "; ".join(did)[:300]})
        st["notes"].append("code repaired the draft after three tries: " + "; ".join(did)[:200])
        if (st.get("editor") or {}).get("state") != "fixing":
            st["editor"] = {"state": "skipped"}
    code, out = _call(render.main, ["--case", case, "--run", run])
    _log(st, "render", code)
    if code:
        from bb import carryon
        st.setdefault("carried", []).append({"step": "written", "reason": "render_failed", "why": str(_json(out).get("error", out))[:300]})
        carryon.briefing(case, run)
    ed = editor_step(st)
    if ed is not False:
        return ed
    st["step"] = "reviewed"
    ins = {"do": "review", "path": f"{rd}/briefing.md",
           "say": "Read the rendered briefing once against knowledge/good-briefing.md. If it doesn't answer his "
                  "question first, says a thing twice, or a sentence reads wrong, fix draft.md and call next "
                  "--redraft; otherwise call next."}
    warns = _lint_warnings(case, run)
    if warns:
        ins["warnings"] = warns
        ins["say"] += " Plain-word warnings to consider: " + "; ".join(warns)
    return ins


# ---- the Standards Editor (level 5.3 segment 10, JC-189) -------------------------------------------

EDITOR = "standards-editor"


def editor_staffed(st: dict) -> dict | None:
    """The editor's staff row on a full briefing, or None (other tiers, the night desk, no agent file)."""
    try:
        staff = json.loads((bbcase.run_dir(st["case"], st["run"]) / "staff.json").read_text())
    except (OSError, ValueError):
        return None
    if staff.get("night_desk"):
        return None
    return next((s for s in staff.get("seats", []) if s.get("seat") == EDITOR), None)


def write_editor_brief(case: str, run: str) -> Path:
    rd = f"cases/{case}/runs/{run}"
    lint_line = ""
    p = bbcase.run_dir(case, run) / "lint.jsonl"
    try:
        rows = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
        rows = [r for r in rows if not r.get("quick")]
        warns = [f"{w.get('text')!r}: {w.get('why')}" for w in (rows[-1].get("warnings") or [])][:8] if rows else []
        lint_line = "passed" + (" with plain-word warnings: " + "; ".join(warns) if warns else "")
    except (OSError, ValueError):
        lint_line = "passed"
    body = "\n".join([
        f"# Brief: standards-editor ({case}, run {run})", "",
        "The full briefing below is about to go to Owner. Code has already checked every number (lint "
        f"{lint_line}). Read it once as Owner would, on his phone, and judge it against "
        "`knowledge/good-briefing.md`.", "",
        "Read, in this order:",
        f"1. `{rd}/briefing.md`: what Owner will read.",
        "2. `knowledge/good-briefing.md`: what a good briefing is.",
        f"3. `cases/{case}/question.json`: what he actually asked.",
    ] + ([f"4. `{rd}/factsheet.md` and `{rd}/draft.md` (the placeholders behind each number), only if you need them."]
         if (bbcase.run_dir(case, run) / "factsheet.md").is_file() else [])
        + ["", "Who Owner is, so you can read it as he would (context only):", "", _seat_card(), "",
           "Hand back the JSON object your seat file describes.", ""])
    path = bbcase.run_dir(case, run) / "briefs" / f"{EDITOR}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def _seat_card() -> str:
    from bb import pack   # level R1 seg 6
    try:
        return pack.seat_card()
    except Exception as exc:
        return f"(not available: {type(exc).__name__})"


def editor_step(st: dict):
    """After lint and render: spawn the Standards Editor once on a full briefing (False = not this run)."""
    ed = st.get("editor") or {}
    if ed.get("state") == "fixing":            # the Chief applied the editor's fixes; lint and render passed again
        ed["state"] = "done"
        st["editor"] = ed
        st["step"] = "reviewed"
        return None
    if ed or st.get("redrafted"):
        return False
    row = editor_staffed(st)
    if row is None:
        return False
    case, run = st["case"], st["run"]
    path = write_editor_brief(case, run)
    if not phase(st, "edited"):
        return None
    st["editor"] = {"state": "spawned"}
    st["step"] = "editor_spawned"
    from bb import desk
    return {"do": "spawn", "round": "edit",
            "seats": [{"seat": EDITOR, "brief": str(path.relative_to(config.ROOT)),
                       **desk.spawn_model(EDITOR, row.get("model"))}],
            "say": "Spawn the Standards Editor: prompt = its brief path only; model as printed. Wait for it, then "
                   "call next with --agent standards-editor=AGENT_ID."}


def _fix_text(f) -> str | None:
    if isinstance(f, str):
        return f.strip()[:400] or None
    if isinstance(f, dict):
        what, fix = str(f.get("problem") or f.get("what") or "").strip(), str(f.get("fix") or "").strip()
        t = f"{what}: {fix}" if what and fix else (what or fix)
        return t[:400] or None
    return None


def step_editor(st: dict, agents: dict[str, str]) -> dict | None:
    from bb import handback
    case, run = st["case"], st["run"]
    rd = f"cases/{case}/runs/{run}"
    ed = st.setdefault("editor", {})
    aid = agents.get(EDITOR) or ed.get("agent_id")
    rep, why = handback.reply_with(EDITOR, aid, "verdict") if aid else (None, "not spawned")
    ed["agent_id"] = aid
    if rep is None and aid and why != "no reply was saved" and not ed.get("resumed"):
        ed["resumed"] = True
        return {"do": "resume", "round": "edit",
                "seats": [{"seat": EDITOR, "agent_id": aid,
                           "message": f"Code couldn't read your reply: {why}. Hand back the same verdict and fixes "
                                      "as one valid JSON object only (escape any quote inside a string as \\\")."}],
                "say": "SendMessage the Standards Editor its message, wait for the reply, then call next."}
    record = {"seat": EDITOR, "agent_id": aid, "reply": rep, "unreadable": why}
    p = bbcase.run_dir(case, run) / "editor.json"
    p.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    if not isinstance(rep, dict) or rep.get("verdict") not in ("approve", "send_back"):
        ed["state"] = "no_reply"
        st["notes"].append("the Standards Editor gave no verdict; the Chief's own review stands")
        st["step"] = "reviewed"
        return {"do": "review", "path": f"{rd}/briefing.md",
                "say": "Read the rendered briefing once against knowledge/good-briefing.md. If it doesn't answer "
                       "his question first, says a thing twice, or a sentence reads wrong, fix draft.md and call "
                       "next --redraft; otherwise call next."}
    fixes = [t for t in (_fix_text(f) for f in rep.get("fixes") or []) if t][:10]
    ed["verdict"] = rep["verdict"]
    ed["fixes"] = len(fixes)
    if rep["verdict"] == "approve" and not fixes:
        ed["state"] = "done"
        st["step"] = "reviewed"
        return None
    ed["state"] = "fixing"
    st["step"] = "written"
    st["lint_tries"] = 0
    return {"do": "fix", "path": f"{rd}/draft.md", "errors": fixes,
            "say": ("The Standards Editor read the briefing as Owner will and "
                    + ("sent it back" if rep["verdict"] == "send_back" else "approved it with small fixes")
                    + ". Apply each fix you agree with in draft.md (Edit tool): wording and order only; numbers stay "
                      "{{ref:...}} placeholders and the team's number doesn't change. Skip a fix that would make the "
                      "briefing wrong. Then call next.")}


def _lint_warnings(case: str, run: str) -> list[str]:
    """The last full lint's warnings (BQ: plain-word slips no longer refuse a draft)."""
    p = bbcase.run_dir(case, run) / "lint.jsonl"
    try:
        rows = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        return []
    rows = [r for r in rows if not r.get("quick")]
    return [f"{w.get('text')!r}: {w.get('why')}" for w in (rows[-1].get("warnings") or [])][:8] if rows else []


HOLD_MAX_S = 590          # one wait fits the run step's 10-minute Bash timeout; the next call waits again


def release_wait(st: dict, now: datetime | None = None) -> dict | None:
    """"""
    if st.get("smoke") or st.get("offline"):
        return None
    try:
        q = json.loads((bbcase.case_path(st["case"]) / "question.json").read_text())
    except (OSError, ValueError):
        return None
    rel = q.get("release_utc")
    if not rel:
        return None
    now = now or datetime.now(timezone.utc)
    left = (datetime.fromisoformat(rel.replace("Z", "+00:00")) - now).total_seconds()
    if left <= 0:
        return None
    secs = int(min(HOLD_MAX_S, left + 1))
    return {"do": "wait", "command": f"{PY} bb.hold --until {rel} --max {secs}",
            "say": f"The briefing is ready early; it goes out at {rel}. Run the command (Bash timeout 600000), "
                   "then call next."}


def build_card(st: dict) -> None:
    """The briefing's card, in its batch file. Done before 7:00: written now, on screen (and pushed) at 7:00 (JC-S4-2)."""
    from bb import briefing
    case, run = st["case"], st["run"]
    held = release_wait(st) is not None
    code, out = _call(briefing.main, ["card", "--case", case, "--run", run, "--batch", "out/briefing_batch.json"]
                      + (["--partial"] if st["partial"] else [])
                      + (["--show-from", _question(case)["release_utc"]] if held else []))
    _log(st, "card", code)
    if code:
        why = str(_json(out).get("error", out))
        st.setdefault("carried", []).append({"step": "reviewed", "reason": "card_failed", "why": why[:300]})
        cards.add_to_batch(config.ROOT / "out/briefing_batch.json", briefing.simple_card(case, run))
    if st.get("page_only"):
        p = config.ROOT / "out/briefing_batch.json"
        batch = json.loads(p.read_text())
        for w in batch["writes"]:
            if w["data"]["card_id"] == f"briefings/{case}/latest":
                w["data"].update(st["page_only"])
        p.write_text(json.dumps(batch, indent=1))


def step_reviewed(st: dict, redraft: bool) -> dict | None:
    if redraft and not st.get("redrafted"):
        st["redrafted"] = True
        st["step"] = "written"
        return None
    build_card(st)
    st["step"] = "cards_written"
    if st.get("smoke"):                      # smoke: the card is built, never written to the app
        st["card"] = "skipped (smoke)"
        return None
    if st.get("offline"):                    # rehearsal: no app to write to
        return {"do": "write_cards", "batch": "out/briefing_batch.json", "rehearsal": True,
                "say": "Rehearsal: call next --cards written."}
    return {"do": "write_cards", "batch": "out/briefing_batch.json",
            "say": "Write the card to the app as the run step's 'Writing cards to the app' says. "
                   "Then call next --cards written (or --cards failed)."}


def step_cards_written(st: dict, cards: str | None, now: datetime | None) -> dict | None:
    from bb import briefing
    case, run = st["case"], st["run"]
    if st.get("smoke"):
        st["step"] = "finish" if phase(st, "published") else st["step"]
        return None
    hold = release_wait(st)
    if hold and (cards == "written" or not st.get("card_retry")):   # not written yet: try again at 7:00
        st["card"] = "written" if cards == "written" else "failed"
        st["card_retry"] = cards != "written"
        st["step"] = "held"
        return design_start(st, "held") or hold
    if cards != "written" and not st.get("card_again"):   # a clash with another run: a finished briefing gets one more go,
        st["card_again"] = True                            # its own card alone (the shared ones come hourly)
        return {"do": "write_cards", "batch": "out/briefing_batch.json",
                "say": "Write the briefing's own card once more: do the run step's 'Writing cards to the app' again, adding "
                       "`--only briefings` to its bb.cards pin command. Then call next --cards written (or --cards failed)."}
    if cards != "written":
        st["card"] = "failed"              # the push carries the answer now; the hourly run sends the card (bb.sweep)
        st["gaps"].append("the briefing's card didn't reach the app; the hourly run sends it")
    else:
        st["card"] = "written"
        ins = design_start(st, "publish")
        if ins:
            return ins
    return publish(st, now)



def design_row(st: dict) -> dict | None:
    from bb import designer
    if st.get("smoke") or st.get("offline"):
        return None
    try:
        return designer.row(st["case"])
    except Exception as x:  # noqa: BLE001
        st["notes"].append(f"no designed page: {type(x).__name__}: {str(x)[:120]}")
        return None


def design_over(st: dict, how: str) -> None:
    from bb import deadline
    deadline.close_stage()
    d = st["design"]
    d["state"] = how
    if how != "in the app":
        st["notes"].append(f"no designed page: {how}")
    st["step"] = d["back"]


def design_start(st: dict, back: str) -> dict | None:
    """Spawn the Briefing Designer once, when there is time for it: before the push, or after it on a late morning."""
    from bb import deadline, desk, designer
    staffed = None if st.get("design") or st["status"] != "ok" else design_row(st)
    if staffed is None:
        return None
    now = datetime.now(timezone.utc)
    end = designer.until(_question(st["case"]).get("release_utc") if back != "finish" else None, now)
    late = back == "publish" and _question(st["case"]).get("release_utc")
    if end is None or late:                       # a 7:00 briefing that is due goes out first; its page follows
        return None
    st["design"] = {"state": "started", "back": back}
    try:
        path = designer.prepare(st["case"], st["run"])
        if back != "finish" and bbcase.read_phase(st["case"])["phase"] != "edited" and not phase(st, "edited"):
            raise RuntimeError("the case could not be moved to edited")
        deadline.open_stage("design", end)
        st["design"]["until_utc"] = cards.utc_text(end)
    except Exception as x:  # noqa: BLE001 - the written briefing stands
        design_over(st, f"{type(x).__name__}: {str(x)[:160]}")
        return None
    st["step"] = "design_spawned"
    return {"do": "spawn", "round": "design",
            "seats": [{"seat": designer.SEAT, "brief": str(path.relative_to(config.ROOT)), **desk.spawn_model(designer.SEAT, staffed["model"])}],
            "say": "The written briefing is in the app. Spawn the Briefing Designer, who makes its page: prompt = its brief path only; "
                   "model as printed. Wait for it, then call next with --agent briefing-designer=AGENT_ID."}


def design_step(st: dict, agents: dict[str, str], written: str | None) -> dict | None:
    """The page is made -> its parts go to the app -> the briefing's card goes again, naming it."""
    from bb import designer
    case, run, at = st["case"], st["run"], st["step"]
    try:
        if at == "design_spawned":
            st["design"]["agent_id"] = agents.get(designer.SEAT)
            docs = designer.pack(case, run)
            if not docs:
                design_over(st, "none passed its check in time")
                return None
            (config.ROOT / "out" / "scenes.json").write_text(json.dumps(docs, indent=1) + "\n")
            st["step"] = "design_parts"
            return {"do": "write_scenes", "docs": docs,
                    "say": "Write each file to the app: 'Writing files the driver lists' in ops/run-steps/app-tools.md with DOCS = "
                           "out/scenes.json and --collection scenes (never open or paste a file's content). Then call next "
                           "--cards written (or --cards failed if any write failed)."}
        if written != "written" and not st["design"].get("again"):
            st["design"]["again"] = True
            return {**({"do": "write_cards", "batch": "out/briefing_batch.json"} if at == "design_card" else {"do": "write_scenes"}),
                    "say": "Do that write once more: read the collection again first and pass its versions file with --versions. Then call next --cards written "
                           "(or --cards failed)."}
        if written != "written":
            design_over(st, "the app refused it")
            return None
        if at == "design_parts":
            designer.landed(case, run)
            build_card(st)
            st["step"] = "design_card"
            return {"do": "write_cards", "batch": "out/briefing_batch.json",
                    "say": "Write the card, now with its page, as the run step's 'Writing cards to the app' says, adding "
                           "`--only briefings` to its bb.sendcards command. Then call next --cards written (or --cards failed)."}
        st["card"] = "written"
        design_over(st, "in the app")
    except Exception as x:  # noqa: BLE001 - the written briefing stands
        design_over(st, f"{type(x).__name__}: {str(x)[:160]}")
    return None


def step_held(st: dict, now: datetime | None) -> dict | None:
    """The finished card is in the app, off screen until 7:00; the push and the published mark wait for it."""
    hold = release_wait(st)
    if hold:
        return hold
    if st["card"] != "written":
        st["step"] = "reviewed"
        return None
    return publish(st, now)


def publish(st: dict, now: datetime | None) -> dict | None:
    if not phase(st, "published"):
        return None
    ins = settle_requests(st, now)
    if ins:
        return ins
    return push_ready(st, now)


REQ_BATCH = "out/requests_batch.json"


def settle_requests(st: dict, now: datetime | None) -> dict | None:
    """"""
    if st.get("offline"):                # rehearsal and smoke: no app, no real requests
        return None
    from bb import requests as bbreq
    if not st.get("no_commit"):
        fetch_requests(st)
    batch = config.ROOT / REQ_BATCH
    batch.unlink(missing_ok=True)
    try:
        got = bbreq.settle(st["run"], now, root=config.ROOT, batch=batch)["settled"]
    except Exception as e:  # noqa: BLE001 - the hourly sweep settles it anyway
        st["notes"].append(f"requests not settled: {type(e).__name__}: {str(e)[:120]}")
        return None
    st["requested"] = any(g["case"] == st["case"] for g in got)
    st["settled"] = [g["id"] for g in got]
    from bb import sweep
    at = now or datetime.now(timezone.utc)
    try:
        for card in (sweep.schedule_card(at, config.ROOT, writer=st["run"]),
                     sweep.reliability_card(at, config.ROOT, writer=st["run"])):
            cards.add_to_batch(batch, card)
    except Exception as e:  # noqa: BLE001 - the hourly sweep rewrites them anyway
        st["notes"].append(f"schedule card not rebuilt: {type(e).__name__}: {str(e)[:120]}")
    if not batch.is_file():
        return None
    st["step"] = "requests_written"
    return {"do": "write_cards", "batch": REQ_BATCH,
            "say": "The briefing is published: this batch marks it done on the app (his request, the In progress "
                   "list). Write it to the app as the run step's 'Writing cards to the app' says, then call next "
                   "--cards written (or --cards failed)."}


def fetch_requests(st: dict) -> None:
    """Bring requests/ (and alerts/, so the day's pushes from other runs count) up to date with main."""
    import subprocess
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=config.ROOT, check=True, timeout=120,
                       capture_output=True)
        for folder in ("requests", "alerts"):
            have = subprocess.run(["git", "ls-tree", "--name-only", "FETCH_HEAD", folder], cwd=config.ROOT, check=True,
                                  timeout=60, capture_output=True).stdout.strip()
            if have:
                subprocess.run(["git", "checkout", "FETCH_HEAD", "--", folder], cwd=config.ROOT, check=True,
                               timeout=60, capture_output=True)
        _log(st, "fetch requests", 0)
    except (OSError, subprocess.SubprocessError) as e:
        _log(st, "fetch requests", 1)
        st["notes"].append(f"requests not fetched from main: {type(e).__name__}")


def step_requests_written(st: dict, cards: str | None, now: datetime | None) -> dict | None:
    st["requests_card"] = "written" if cards == "written" else "failed"
    if cards != "written":
        st["notes"].append("request reply card not written; the hourly sweep rewrites it")
    return push_ready(st, now)


def ask_taps(st: dict, after: str) -> dict | None:
    """Once per run, before a push"""
    from bb import pushtaps
    if st.get("taps") or st.get("offline") or st.get("no_commit") or st.get("smoke"):
        return None
    st["step"], st["after_taps"] = "taps", after
    return dict(pushtaps.LIST)


def step_taps(st: dict, taps: str | None, now: datetime | None) -> dict | None:
    from bb import pushtaps
    st["taps"] = "listed" if taps == "listed" else "failed"
    if pushtaps.load(st["taps"], config.ROOT) is None:
        st["taps"] = "failed"
        st["notes"].append("the app's pause and daily limit could not be read; the push went by config")
    if st.pop("after_taps", None) == "fail_push":
        st["step"] = "fail_push"
        return None
    return push_ready(st, now)


def push_ready(st: dict, now: datetime | None) -> dict | None:
    from bb import alert, briefing
    ins = ask_taps(st, "push_ready")
    if ins:
        return ins
    case, run = st["case"], st["run"]
    argv = ["alert", "--case", case, "--run", run]
    if now:
        argv += ["--at", now.strftime("%Y-%m-%dT%H:%M:%SZ")]
    if st.get("no_commit"):
        argv.append("--no-commit")
    if st.get("requested"):
        argv.append("--requested")
    code, out = _call(briefing.main, argv)
    _log(st, "alert", code)
    lines = alert.told(out)
    st["step"] = "finish"
    if code == 0 and lines and lines[0].startswith("PUSH: "):
        st["pending_alert"] = lines[1].removeprefix("ALERT: ") if len(lines) > 1 else None
        st["step"] = "pushed_brief"
        return {"do": "push", "message": f"<routine_summary>{lines[0][len('PUSH: '):]}</routine_summary>",
                "status": "proactive",
                "say": "Call PushNotification once with this message and status, then call next with "
                       "--pushed sent (or --pushed failed)."}
    if code not in (0, 10):
        st["notes"].append("push not sent: " + (lines[0] if lines else "alert refused"))
    return None


def step_fail_push(st: dict, now: datetime | None) -> dict | None:
    from bb import alert, briefing
    if st.get("early") == "written" and st["card"] == "none":   # the app must not go on saying the team is meeting
        st["early"] = "replaced"
        ins = failed_edition(st, now)
        if ins:
            return ins
    if st.get("push") == "sent" or st.get("smoke"):
        st["step"] = "finish"
        return None
    ins = ask_taps(st, "fail_push")
    if ins:
        return ins
    st["step"] = "finish"
    argv = ["fail-alert", "--case", st["case"], "--run", st["run"], "--reason", st["reason"] or "other"]
    if now:
        argv += ["--at", now.strftime("%Y-%m-%dT%H:%M:%SZ")]
    if st.get("no_commit"):
        argv.append("--no-commit")
    code, out = _call(briefing.main, argv)
    _log(st, "fail-alert", code)
    lines = alert.told(out)
    if code == 0 and lines and lines[0].startswith("PUSH: "):
        st["pending_alert"] = lines[1].removeprefix("ALERT: ") if len(lines) > 1 else None
        st["step"] = "pushed_fail"
        return {"do": "push", "message": f"<routine_summary>{lines[0][len('PUSH: '):]}</routine_summary>",
                "status": "proactive",
                "say": "Call PushNotification once with this message and status, then call next with "
                       "--pushed sent (or --pushed failed)."}
    return None


def failed_edition(st: dict, now: datetime | None) -> dict | None:
    """The team stopped after the early edition went out: the same card now says so, with the same code numbers."""
    from bb import briefing, sweep
    batch = config.ROOT / EARLY_BATCH
    batch.unlink(missing_ok=True)
    try:
        c, _ = sweep.fallback_card(st["case"], now or datetime.now(timezone.utc), bbcase.case_path(st["case"]).parent.parent,
                                   writer=briefing.WRITER)
        cards.add_to_batch(batch, c)
    except Exception as x:  # noqa: BLE001 - the page itself stops saying "meeting" after a while
        st["notes"].append(f"early edition not corrected: {type(x).__name__}: {str(x)[:120]}")
        return None
    return {"do": "write_cards", "batch": EARLY_BATCH,
            "say": "The team didn't finish: this batch says so on the app. Write it as the run step's 'Writing cards "
                   "to the app' says, then call next --cards written (or --cards failed)."}


def step_pushed(st: dict, result: str | None, kind: str) -> None:
    from bb import alert
    res = result if result in ("sent", "failed") else "failed"
    if st.get("pending_alert"):
        code, _ = alert.done(st["run"], st["pending_alert"], res, datetime.now(timezone.utc), config.ROOT,
                             do_commit=not st.get("no_commit"))
        _log(st, "alert done", code if isinstance(code, int) else 0)
    st["push"] = ("failure sent" if kind == "fail" else "sent") if res == "sent" else "failed"
    st["step"] = "finish"


def step_finish(st: dict) -> dict:
    from bb import briefing
    case, run = st["case"], st["run"]
    if st.get("smoke"):
        return finish_smoke(st)
    ins = design_start(st, "finish")
    if ins:
        return ins
    if st.get("page_only"):
        return finish_page(st)
    if (bbcase.run_dir(case, run) / "briefing.md").is_file():
        code, _ = _call(briefing.main, ["ledger", "--case", case, "--run", run])
        _log(st, "ledger", code)
        from bb import answers          # step 3 3.1: a trip's briefing writes the trip's answer (full depth, team)
        try:
            st["answers"] = answers.write_briefing(case, run)
        except Exception as x:  # noqa: BLE001 - the briefing is out; the card keeps the hourly record
            _log(st, f"answers: {type(x).__name__}", 1)
    if bbcase.holds_lock(case, run):
        code, _ = _call(bbcase.main, ["unlock", case, "--run", run])
        _log(st, "unlock", code)
    if not st.get("no_commit"):
        from bb import commit, usage
        _call(usage.main, ["snapshot"])
        label = "Night desk" if _night_desk(case) else "Desk briefing"
        code, _ = _call(commit.main, ["-m", f"{label} {run} ({case})", "--branch", "main", "--run", run,
                                      "--slot", run, f"cases/{case}", "ledger/", "alerts/", "answers/", "ops/runs"]
                                     + (["requests", "memory"] if st.get("settled") else []))
        _log(st, "commit", code)
        st["records"] = "pushed" if code == 0 else "failed"
    else:
        st["records"] = "not committed (rehearsal)"
    st["step"] = "done"
    return done(st)


def finish_page(st: dict) -> dict:
    """`python -m bb.designer again`: only the page was made, so only the case's own folder is saved."""
    from bb import commit
    case, run = st["case"], st["run"]
    if bbcase.holds_lock(case, run):
        _log(st, "unlock", _call(bbcase.main, ["unlock", case, "--run", run])[0])
    st["step"] = "done"
    if not st.get("no_commit"):
        save(st)
        code, _ = _call(commit.main, ["-m", f"Briefing page {run} ({case})", "--branch", "main", "--run", run, "--slot", run, f"cases/{case}", "ops/runs"])
        st["records"] = "pushed" if code == 0 else "failed"
    return {"do": "done", "closing": f"{case} page: {(st.get('design') or {}).get('state', 'not made')} · records: {st['records']}",
            "say": "The run is over. Reply with `closing` exactly."}


def finish_smoke(st: dict) -> dict:
    """Smoke: unlock, write ops/smoke/<run>.json, commit only that (and run records)."""
    from bb import smoke as bbsmoke
    from bb.output import atomic_write
    case, run = st["case"], st["run"]
    if bbcase.holds_lock(case, run):
        code, _ = _call(bbcase.main, ["unlock", case, "--run", run])
        _log(st, "unlock", code)
    summ = bbsmoke.summary(st)
    st["smoke_pass"], st["smoke_problems"] = summ["pass"], summ["problems"]
    out = config.ROOT / "ops" / "smoke" / f"{run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out, json.dumps(summ, indent=1).encode())
    if st.get("no_commit"):
        st["records"] = "not committed (test)"
    else:
        from bb import commit
        code, _ = _call(commit.main, ["-m", f"Smoke check {run}", "--branch", "main", "--run", run, "--slot", run,
                                      f"ops/smoke/{run}.json", "ops/runs"])
        _log(st, "commit", code)
        st["records"] = "pushed" if code == 0 else "failed"
    st["step"] = "done"
    return done(st)


def alert_words() -> dict:
    return config.load("alerts")["briefing_failed"]


def closing(st: dict) -> str:
    if st.get("smoke") and "smoke_pass" in st:
        verdict = "PASS" if st["smoke_pass"] else "FAIL: " + "; ".join(st["smoke_problems"])
        return f"Smoke check {st['case']} {verdict} · records: {st['records']}"
    status = {"ok": "ok", "failed": "failed", "locked": "not run (another run holds the case)"}[st["status"]]
    line = (f"{st['case']} {status} · partial: {'yes' if st['partial'] else 'no'} · card: {st['card']} · "
            f"push: {st['push']} · records: {st['records']}")
    if st.get("carried"):
        line += " · carried on past: " + ", ".join(dict.fromkeys(c["reason"] for c in st["carried"]))
    if st["status"] == "failed":
        out = (config.ROOT / "cases" / st["case"] / "phase.json")
        arrived = out.is_file() and _json(out.read_text()).get("phase") == "published"
        from bb import carryon
        line = ("Your briefing is in the app.\n" if arrived else
                alert_words()["ask_again"] + "\n" if not carryon.question(st["case"]).get("events") else
                "Bluebird is still on your briefing: the hourly run finishes it or answers from the models.\n") \
            + f"For the record: {st['reason']}: {st['notes'][-1] if st['notes'] else ''}\n" + line
    return line


def done(st: dict) -> dict:
    return {"do": "done", "closing": closing(st), "say": "The run is over. Reply with `closing` exactly."}


# ---- the loop -----------------------------------------------------------------------------------

def next_instruction(case: str, run: str, agents: dict[str, str] | None = None, pushed: str | None = None,
                     now: datetime | None = None, no_commit: bool = False, offline: bool = False,
                     inputs_ready: bool = False, rejects: list[str] | None = None,
                     novel: list[str] | None = None, cards: str | None = None,
                     redraft: bool = False, smoke: bool = False, taps: str | None = None) -> dict:
    st = load(case, run)
    if smoke or st.get("smoke"):           # daily smoke check (segment 13): recorded inputs and clock,
        from bb import smoke as bbsmoke    # real seats and hooks; no card, push or ledger
        if not bbsmoke.is_smoke(case):
            raise ValueError(f"{case} is not a smoke case (python -m bb.smoke start makes one)")
        st.update(smoke=True, offline=True, inputs_ready=True)
        if now is None and not st.get("now"):
            now = bbsmoke.recorded_now(case)
    if now is None and st.get("now"):
        now = datetime.fromisoformat(st["now"].replace("Z", "+00:00"))
    elif now is not None:
        st["now"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    st["no_commit"] = st.get("no_commit") or no_commit
    st["offline"] = st.get("offline") or offline
    st["inputs_ready"] = st.get("inputs_ready") or inputs_ready
    _clock(st, f"call at {st['step']}")
    if st["step"] not in ("start", "done"):   # keep the case lock fresh for a run longer than lock_minutes
        bbcase.renew(case, run)
    said = {"agents": agents or {}, "pushed": pushed, "rejects": rejects or [], "novel": novel or [], "cards": cards,
            "redraft": redraft, "taps": taps}
    for _ in range(60):                    # each pass advances one step; an instruction ends the call
        at = st["step"]
        try:
            ins = one_step(st, now, **said)
        except Exception as e:  # noqa: BLE001
            ins = None
            _log(st, f"{at} crashed: {type(e).__name__}", 1)
            crash = f"{type(e).__name__}: {str(e)[:240]}"
            st["step"] = at
            try:
                carry_on(st, "crash", crash)
            except Exception as x:  # noqa: BLE001 - even the stand-in broke: skip ahead with what there is
                st["notes"].append(f"stand-in for {at} broke: {type(x).__name__}: {str(x)[:120]}")
                st["step"] = ONWARD.get(at, "finish")
            if at == "finish":
                return last_words(st)
        if at == "reviewed":
            said["redraft"] = False
        if ins is not None:
            st["last"] = ins.get("do")
            save(st)
            return ins
    return last_words(st)


def last_words(st: dict) -> dict:
    """The run can't even tidy up: end it cleanly, so the session answers and the hourly run finishes the rest."""
    st["step"] = "done"
    with contextlib.suppress(Exception):
        save(st)
    return done(st)


def one_step(st: dict, now: datetime | None, agents: dict, pushed: str | None, rejects: list[str], novel: list[str],
             cards: str | None, redraft: bool, taps: str | None) -> dict | None:
    """Run the step the state names. -> an instruction for the session, or None to go straight on."""
    s = st["step"]
    if s == "start":
        ins = step_start(st, now)
    elif s == "pull_again":
        ins = start_pull(st)
    elif s == "pull":
        ins = step_pull(st)
    elif s == "baseline":
        ins = step_baseline(st)
    elif s == "early_written":
        ins = step_early_written(st, cards)
    elif s == "r1_open":
        ins = step_r1_open(st)
    elif s == "r1_spawned":
        ins = step_r1_spawned(st, agents or {})
    elif s == "r1_done":
        ins = step_r1_done(st)
    elif s == "rt_spawned":
        st["agents"].update(agents or {})
        end_round(st, "challenge")
        st["step"] = "challenge_done"
        ins = None
    elif s == "challenge_done":
        ins = step_challenge_done(st)
    elif s == "r2_resumed":
        st["step"] = "r2_done"
        ins = None
    elif s == "r2_done":
        ins = step_r2_done(st)
    elif s == "decided":
        ins = step_decided(st, rejects or [], novel or [])
    elif s == "why":
        ins = step_why(st)
    elif s == "why_written":
        ins = step_why_written(st)
    elif s == "write":
        ins = step_write(st)
    elif s == "written":
        ins = step_written(st)
    elif s == "editor_spawned":
        ins = step_editor(st, agents or {})
    elif s == "reviewed":
        ins = step_reviewed(st, redraft)
    elif s == "cards_written":
        ins = step_cards_written(st, cards, now)
    elif s in ("design_spawned", "design_parts", "design_card"):
        ins = design_step(st, agents or {}, cards)
    elif s == "held":
        ins = step_held(st, now)
    elif s == "publish":
        ins = publish(st, now)
    elif s == "push_now":
        ins = push_ready(st, now)
    elif s == "requests_written":
        ins = step_requests_written(st, cards, now)
    elif s == "taps":
        ins = step_taps(st, taps, now)
    elif s == "pushed_brief":
        step_pushed(st, pushed, "brief")
        ins = None
    elif s == "fail_push":
        ins = step_fail_push(st, now)
    elif s == "pushed_fail":
        step_pushed(st, pushed, "fail")
        ins = None
    elif s == "finish":
        ins = step_finish(st)
    elif s == "done":
        ins = done(st)
    else:
        raise RuntimeError(f"unknown step {s}")
    return ins


def _pairs(items: list[str]) -> dict[str, str]:
    out = {}
    for it in items:
        k, sep, v = it.partition("=")
        if sep and k and v:
            out[k.strip()] = v.strip()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.desk next")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--agent", action="append", default=[])
    ap.add_argument("--pushed", choices=["sent", "failed"])
    ap.add_argument("--taps", choices=["listed", "failed"])
    ap.add_argument("--reject", action="append", default=[])
    ap.add_argument("--accept-novel", action="append", default=[])
    ap.add_argument("--cards", choices=["written", "failed"])
    ap.add_argument("--redraft", action="store_true")
    ap.add_argument("--now", default=None)
    ap.add_argument("--no-commit", action="store_true")
    ap.add_argument("--offline", action="store_true", help="rehearsal: no source checks, WN3, NWS or guidance")
    ap.add_argument("--smoke", action="store_true", help="daily smoke check on a bb.smoke case")
    a = ap.parse_args(argv)
    try:
        bbcase.run_dir(a.case, a.run)
    except bbcase.CaseError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None
    ins = next_instruction(a.case, a.run, _pairs(a.agent), a.pushed, now, a.no_commit, a.offline,
                           rejects=a.reject, novel=a.accept_novel, cards=a.cards, redraft=a.redraft,
                           smoke=a.smoke, taps=a.taps)
    print(json.dumps(ins, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
