"""Spike probes for level 1.7 (phone spikes S2, S10, S11; S12 is recorded by hand).

    python -m bb.phonespikes <probe> --run <run_id> [options]

Push lines are code templates: at most 120 characters, no places, dates, names or flight
numbers (Product Document section 22). Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_ID_RE = re.compile(r"[A-Za-z0-9_-]{4,60}")
CASE_ID_RE = re.compile(r"test-[A-Za-z0-9_-]{4,60}")
PUSH_MAX_CHARS = 120
PUSH_BAR = {"arrived": 10, "minutes_max": 3.0}
FABLE_PIN = "claude-fable-5-2"


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def runs_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_RUNS_DIR", ROOT / "ops" / "runs"))


def cases_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_CASES_DIR", ROOT / "cases"))


def spike_dir(run_id: str) -> Path:
    return runs_dir() / "spikes" / run_id


def write(run_id: str, probe: str, result: dict) -> Path:
    folder = spike_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{probe}.json"
    path.write_text(json.dumps({"probe": probe, "run_id": run_id, **result}, indent=1, sort_keys=True) + "\n")
    return path


# ---- S2 pushes --------------------------------------------------------------------------

def run_code(run_id: str) -> str:
    """Four characters tying a phone notification to its run without naming anything."""
    return hashlib.sha256(run_id.encode()).hexdigest()[:4].upper()


def push_lines(run_id: str, n: int = 10) -> dict:
    code = run_code(run_id)
    lines = [f"Bluebird test {i:02d}/{n:02d} · {code}" for i in range(1, n + 1)]
    quiet = f"QUIET {code}"
    for line in lines + [quiet]:
        if len(line) > PUSH_MAX_CHARS or "\n" in line:
            raise ValueError(f"push line breaks the template: {line!r}")
    return {"code": code, "lines": lines, "quiet": quiet}


def alert_text_regex() -> str:
    """The fire-text rule for bluebird-alert in ops/policy/triggers.json."""
    return r"Bluebird test [0-9]{2}/[0-9]{2} · [0-9A-F]{4}|QUIET [0-9A-F]{4}"


def probe_s2_plan(run_id: str, n: int) -> dict:
    plan = push_lines(run_id, n)
    return {"spike": "S2", "created_utc": now_utc(), **plan, "passed": True}


def log_fire(run_id: str, line: str, status: str, detail: str = "") -> dict:
    row = {"utc": now_utc(), "line": line, "status": status, "detail": detail[:500]}
    folder = spike_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "s2-fires.jsonl", "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")
    return row


def fire_all(run_id: str, n: int = 10, gap_s: float = 10.0, fire=None, sleep=None) -> dict:
    """    Ten numbered lines, then the QUIET line, `gap_s` apart, each logged to s2-fires.jsonl.
    """
    import time

    from bb import fire as firemod

    fire = fire or firemod.fire
    sleep = sleep or time.sleep
    plan = push_lines(run_id, n)
    write(run_id, "s2-plan", {"spike": "S2", "created_utc": now_utc(), **plan, "passed": True})
    counts = {"fired": 0, "error": 0}
    for i, line in enumerate(plan["lines"] + [plan["quiet"]]):
        if i:
            sleep(gap_s)
        try:
            res = fire("bluebird-alert", line)
            status = "fired" if res.get("ok") else "error"
            detail = res.get("session_url") or f"HTTP {res.get('status')} {res.get('error')}"
        except firemod.FireError as e:
            status, detail = "error", str(e)
        counts[status] += 1
        log_fire(run_id, line, status, str(detail))
    return {"code": plan["code"], **counts}


def score_s2(arrived: int, expected: int, first_line_ok: bool, quiet_silent: bool,
             minutes_max: float | None) -> dict:
    on_time = minutes_max is not None and minutes_max <= PUSH_BAR["minutes_max"]
    checks = {
        "all_arrived": arrived == expected == PUSH_BAR["arrived"],
        "first_line_verbatim": first_line_ok,
        "quiet_run_silent": quiet_silent,
        "within_3_minutes": on_time,
    }
    return {"spike": "S2", "arrived": arrived, "expected": expected, "minutes_max": minutes_max,
            "checks": checks, "passed": all(checks.values())}


# ---- S11 Fable pin and fallback ---------------------------------------------------------

def transcript_models(path: Path) -> list[str]:
    models: list[str] = []
    for raw in path.read_text(errors="replace").splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        msg = row.get("message") if isinstance(row, dict) else None
        model = msg.get("model") if isinstance(msg, dict) else None
        if isinstance(model, str) and model not in models and not model.startswith("<"):
            models.append(model)
    return models


def find_subagent_file(agent_id: str, roots: list[Path]) -> Path | None:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", agent_id)
    if not safe:
        return None
    for root in roots:
        if root.is_dir():
            for path in root.glob(f"**/subagents/agent-{safe}*.jsonl"):
                return path
    return None


def probe_s11(run_id: str, roots: list[Path]) -> dict:
    """Join the session's spawn notes (agent-s11.json) with the subagent transcripts.

    Checks: the pinned spawn ran on claude-fable-5-2 (or, if Fable was refused, say so);
    the per-invocation `opus` override ran on an Opus model; Fable on a non-Red-Team seat
    was denied by the hook.
    """
    notes_path = spike_dir(run_id) / "agent-s11.json"
    notes = json.loads(notes_path.read_text()) if notes_path.is_file() else {}
    rows = []
    for spawn in notes.get("spawns") or []:
        label, agent_id = spawn.get("label"), str(spawn.get("agent_id") or "")
        path = find_subagent_file(agent_id, roots) if agent_id else None
        rows.append({"label": label, "agent_id": agent_id, "blocked": bool(spawn.get("blocked")),
                     "message": str(spawn.get("message") or "")[:300],
                     "transcript": bool(path), "models": transcript_models(path) if path else []})
    by = {r["label"]: r for r in rows}
    pinned, override, denied = by.get("pinned"), by.get("override"), by.get("fable-other-seat")
    checks = {
        "pin_ran_fable_5_2": bool(pinned) and pinned["models"] == [FABLE_PIN],
        "override_ran_opus": bool(override) and bool(override["models"])
        and all("opus" in m for m in override["models"]),
        "fable_denied_for_other_seat": bool(denied) and denied["blocked"],
    }
    return {"spike": "S11", "spawns": rows, "checks": checks, "passed": all(checks.values()),
            "notes_found": notes_path.is_file()}


def default_transcript_roots() -> list[Path]:
    return [Path.home() / ".claude" / "projects"]


# ---- S10 intake to desk-briefing handoff ------------------------------------------------

def open_case(run_id: str, question: str) -> dict:
    case_id = f"test-{run_id}"
    folder = cases_dir() / case_id
    folder.mkdir(parents=True, exist_ok=True)
    record = {"case_id": case_id, "kind": "spike-s10", "question": question.strip()[:500],
              "received_utc": now_utc(), "source": "phone intake session"}
    (folder / "question.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return {"case_id": case_id, "fire_text": f"case:{case_id};tier:test", **record}


def desk_text_regex() -> str:
    """The fire-text rule for the stand-in desk-briefing task in ops/policy/triggers.json."""
    return r"case:test-[A-Za-z0-9_-]{4,60};tier:test"


def fetch_question(case_id: str, branch: str, git=None) -> bool:
    """Copy cases/<id>/question.json from the intake's results branch (the desk task checks
    out main, where the spike intake does not write)."""
    import subprocess

    if not re.fullmatch(r"claude/[A-Za-z0-9._/-]{1,80}", branch):
        raise ValueError(f"not a claude/ results branch: {branch!r}")
    git = git or (lambda args: subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=120))
    if git(["fetch", "origin", branch]).returncode != 0:
        return False
    shown = git(["show", f"FETCH_HEAD:cases/{case_id}/question.json"])
    if shown.returncode != 0:
        return False
    folder = cases_dir() / case_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "question.json").write_text(shown.stdout)
    return True


def record_handoff(case_id: str, branch: str | None = None, git=None) -> dict:
    if not CASE_ID_RE.fullmatch(case_id):
        raise ValueError(f"not a spike case id: {case_id!r}")
    folder = cases_dir() / case_id
    qpath = folder / "question.json"
    if branch and not qpath.is_file():
        fetch_question(case_id, branch, git)
    arrived = now_utc()
    question = json.loads(qpath.read_text()) if qpath.is_file() else None
    lag = None
    if question and question.get("received_utc"):
        lag = (parse_utc(arrived) - parse_utc(question["received_utc"])).total_seconds()
    record = {"case_id": case_id, "handoff_utc": arrived, "question_found": question is not None,
              "seconds_after_intake": lag, "passed": question is not None}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "handoff.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return record


# ---- CLI --------------------------------------------------------------------------------

def yes(value: str) -> bool:
    if value not in ("yes", "no"):
        raise argparse.ArgumentTypeError("yes or no")
    return value == "yes"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.phonespikes")
    ap.add_argument("probe", choices=["s2-plan", "s2-fire", "s2-fire-all", "s2-result", "s11", "s10-case", "s10-handoff"])
    ap.add_argument("--run", help="run id shared by all probes of one spike run")
    ap.add_argument("--n", type=int, default=10, help="s2-plan: number of test pushes")
    ap.add_argument("--line", help="s2-fire: the push line fired")
    ap.add_argument("--status", choices=["fired", "blocked", "error"], help="s2-fire: outcome")
    ap.add_argument("--detail", default="", help="s2-fire: session URL or the exact block message")
    ap.add_argument("--arrived", type=int, help="s2-result: notifications seen on the phone")
    ap.add_argument("--first-line-ok", type=yes, help="s2-result: yes/no")
    ap.add_argument("--quiet-silent", type=yes, help="s2-result: yes/no")
    ap.add_argument("--minutes-max", type=float, help="s2-result: slowest arrival in minutes")
    ap.add_argument("--question", help="s10-case: Owner's test question")
    ap.add_argument("--case", help="s10-handoff: case id from the fire text")
    ap.add_argument("--branch", help="s10-handoff: results branch to fetch question.json from")
    a = ap.parse_args(argv)

    if a.probe == "s10-handoff":
        if not a.case or not CASE_ID_RE.fullmatch(a.case):
            ap.error("s10-handoff needs --case test-<run>")
        result = record_handoff(a.case, a.branch)
        print(f"S10 handoff {'PASS' if result['passed'] else 'FAIL'}: {a.case}, "
              f"{result['seconds_after_intake']} s after intake")
        return 0 if result["passed"] else 1

    if not a.run or not RUN_ID_RE.fullmatch(a.run):
        ap.error("--run must be 4-60 letters, digits, '-' or '_'")
    if a.probe == "s2-plan":
        result = probe_s2_plan(a.run, a.n)
        write(a.run, "s2-plan", result)
        print("\n".join(result["lines"] + [result["quiet"]]))
        return 0
    if a.probe == "s2-fire-all":
        res = fire_all(a.run, a.n)
        print(f"S2 fires: {res['fired']} fired, {res['error']} failed (code {res['code']})")
        return 0 if res["error"] == 0 else 1
    if a.probe == "s2-fire":
        if not a.line or not a.status:
            ap.error("s2-fire needs --line and --status")
        row = log_fire(a.run, a.line, a.status, a.detail)
        print(f"S2 fire logged: {row['status']} {row['line']} at {row['utc']}")
        return 0
    if a.probe == "s2-result":
        if a.arrived is None or a.first_line_ok is None or a.quiet_silent is None:
            ap.error("s2-result needs --arrived, --first-line-ok and --quiet-silent")
        result = score_s2(a.arrived, a.n, a.first_line_ok, a.quiet_silent, a.minutes_max)
        write(a.run, "s2-result", result)
        print(f"S2 {'PASS' if result['passed'] else 'FAIL'}: {a.arrived}/{a.n} arrived")
        return 0 if result["passed"] else 1
    if a.probe == "s11":
        result = probe_s11(a.run, default_transcript_roots())
        write(a.run, "s11", result)
        failed = [k for k, v in result["checks"].items() if not v]
        print(f"S11 {'PASS' if result['passed'] else 'FAIL'}" + (f": {', '.join(failed)}" if failed else ""))
        return 0 if result["passed"] else 1
    if a.probe == "s10-case":
        if not a.question:
            ap.error("s10-case needs --question")
        result = open_case(a.run, a.question)
        print(result["fire_text"])
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
