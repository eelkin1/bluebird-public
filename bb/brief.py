"""`bb brief <case> <seat>`: write one seat's round-one brief (level 3.1).

Agent Manual, Chief tab step 7: the brief comes from a template with the framed events and
that seat's question, verbatim, and never carries the baseline's verdict, the quick take or
another seat's view of this case. So of this case it reads only `question.json` (events and this seat's
question) and `knowledge/templates/brief.md`, never `data/`, other briefs or memos. From settled past
cases it adds how that seat's own forecasts turned out (bb.lookback).

Refused unless: the seat is on the roster (`ops/policy/seats.json`); the question asks that
seat something; the case is at `baseline` (staffed, round one not yet open); and the caller's
run holds the case lock. The brief lands at `cases/<id>/runs/<run_id>/briefs/<seat>.md` and is
never overwritten.

    bb brief <case> <seat> --run RUN

prints {"ok": true, "path": ...}; exit 0, or 1 when refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from string import Template
from zoneinfo import ZoneInfo

from bb import case as bbcase
from bb import config
from bb.output import atomic_write

TEMPLATE = config.ROOT / "knowledge" / "templates" / "brief.md"
ROSTER = config.ROOT / "ops" / "policy" / "seats.json"


def roster() -> set[str]:
    return set(json.loads(ROSTER.read_text())["seats"])


def _local(utc: str, tz: str) -> str:
    t = datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(ZoneInfo(tz))
    return t.strftime("%a %d %b %H:%M %Z")


def event_lines(q: dict, mute: set | frozenset = frozenset()) -> str:
    """The framed events. `mute`: the ones this forecaster can't propose a change to, so the note on how isn't there."""
    out = []
    for ev in q["events"]:
        w = ev["window"]
        from bb import events
        stop = events.counted_at(ev)
        out.append(f"- **{ev['id']}**: {ev['wording'].rstrip('. ')}. Place: {ev['place']['name']} "
                   + (f"(code counts it at {stop}, the likeliest stop, so the chance somewhere on the route is at least that) " if stop else "") +
                   f"(tools: `--place {ev['id']}`). "
                   f"Window: {_local(w['start_utc'], w['tz'])} to {_local(w['end_utc'], w['tz'])} "
                   f"({w['start_utc']} to {w['end_utc']}). Verified by: {ev['verifying_source']}."
                   + ("" if ev["id"] in mute else _scenario_note(ev)))
    return "\n".join(out)


def _scenario_note(ev: dict) -> str:
    """"""
    from bb import assemble, events
    try:
        kind = events.classify(ev)
    except Exception:  # noqa: BLE001 - a brief never fails on one event
        return ""
    if kind not in assemble.AMOUNT_KINDS:
        return ""
    if kind == "thunder":
        return (" Scenarios code always has here: `S-over` (a storm at the place in the window) and `S-under` (none). To "
                "argue storms are likelier or less likely than the starting chance, propose a `scenario_reweight` with "
                "`target` `S-over` or `S-under` (ratio above one makes that one likelier).")
    return (" Scenarios code always has here: `S-under` and `S-over`, split at this event's amount. To argue the "
            "models carry too much or too little, propose a `scenario_reweight` with `target` `S-under` (ratio "
            "above one makes \"under\" likelier) or `S-over`.")


SCOUT_TEMPLATE = config.ROOT / "knowledge" / "templates" / "brief-scout.md"


def voices_lines() -> str:
    vs = (config.load("voices") or {}).get("voices") or []
    return "\n".join(f"- {v['name']} ({v.get('outlet', '')}, {v.get('host', '')})" for v in vs) or \
        "None listed: quote no meteorologist by name above grade C."


def render(q: dict, seat: str, run_id: str, root: Path | None = None) -> str:
    if seat == "scout":            # level 4.4b: no file tools, so the brief is its whole prompt
        return Template(SCOUT_TEMPLATE.read_text()).substitute(
            case=q["case"], events=event_lines(q), question=q["seat_questions"][seat], voices=voices_lines())
    from bb import pack   # level R1 seg 6 (JC-R1-1): who the forecast is for, in words, no digits
    try:
        context = pack.forecaster_card()
    except Exception as exc:  # the brief must never fail on the context
        context = f"(not available: {type(exc).__name__})"
    job, mute = _job(q, seat, run_id, root)
    text = Template(TEMPLATE.read_text()).substitute(
        seat=seat, case=q["case"], run=run_id, events=event_lines(q, mute),
        question=q["seat_questions"][seat], context=context) + job
    try:
        from bb import ground
        g = ground.path(q["case"], run_id, root)
        if g.is_file():
            text += ("\n## On the ground now\n\n"
                     f"Closed and flooded roads, damage, river crests and warnings at these places, just read: `{g.relative_to(g.parents[4])}`. "
                     "Where his question turns on them, say which ones matter and why.\n")
    except Exception:  # noqa: BLE001 - a brief never fails on its side reading
        pass
    try:
        from bb import flightodds
        text += flightodds.for_forecasters(q, root)
    except Exception:  # noqa: BLE001 - a brief never fails on its side reading
        pass
    try:                   # what became of this forecaster's own past forecasts (JC-LB-1)
        from bb import case as bbcase, lookback, skillq
        text += lookback.section(q, seat, skillq.read(bbcase.case_path(q["case"], root)))
    except Exception:  # noqa: BLE001 - a brief never fails on its history
        pass
    try:                   # step 3 C3 (JC-S3-21): the morning skill questions, when the morning run wrote them
        from bb import case as bbcase, skillq
        text += skillq.own_section(q, seat)
        text += skillq.brief_section(skillq.read(bbcase.case_path(q["case"], root)), seat)
    except Exception:  # noqa: BLE001 - a brief never fails on its side question
        pass
    return text


def _job(q: dict, seat: str, run_id: str, root: Path | None) -> tuple[str, set]:
    """This forecaster's job on this case, when the new jobs are on (bb.newjobs), and the events it can't change."""
    try:
        from bb import assemble, desk, newjobs
        rdir = bbcase.run_dir(q["case"], run_id, root)
        shut, jobs = assemble.closed_in(rdir, q), desk._jobs(rdir)
        mute = {e["id"] for e in q["events"] if desk._not_theirs(seat, e["id"], shut, jobs)}
        return newjobs.section(q, seat, jobs, shut), mute
    except Exception:  # noqa: BLE001 - a brief never fails on this
        return "", set()


def write_brief(case_id: str, seat: str, run_id: str, root: Path | None = None, now=None) -> Path:
    if seat not in roster():
        raise bbcase.CaseError(f"{seat!r} is not a roster seat (ops/policy/seats.json)")
    if not bbcase.holds_lock(case_id, run_id, root, now):
        raise bbcase.CaseError(f"run {run_id} must hold the lock on {case_id} to write briefs")
    ph = bbcase.read_phase(case_id, root)
    if ph["phase"] != "baseline":
        raise bbcase.CaseError(f"briefs are written at baseline; case {case_id} is at {ph['phase']}")
    q = json.loads((bbcase.case_path(case_id, root) / "question.json").read_text())
    if seat not in q["seat_questions"]:
        raise bbcase.CaseError(f"question.json asks {seat} nothing in case {case_id}")
    path = bbcase.brief_path(case_id, run_id, seat, root)
    if path.exists():
        raise bbcase.CaseError(f"brief already written: {path}")
    atomic_write(path, render(q, seat, run_id, root).encode())
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb brief")
    ap.add_argument("case")
    ap.add_argument("seat")
    ap.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    try:
        path = write_brief(a.case, a.seat, a.run)
    except (bbcase.CaseError, OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"ok": True, "path": str(path.relative_to(config.ROOT))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
