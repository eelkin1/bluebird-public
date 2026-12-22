"""`bb preflight`: check before any work that a desk run can deliver (desk reliability segment 3).

    bb preflight --case CASE [--run RUN] [--sources] [--now UTC]

Checks, in order:
1. The framed question is valid (bb.question check).
2. Case state: no live lock held by another run; phase.json readable. A case an earlier run left
   mid-way is fine for a desk run (it restarts at baseline, JC-94) and is named as a note.
3. Each event: code can number it (a supported kind, the place known, the window not already over,
   and a model reaching the window's start or, past the models' reach, a past-years number).
4. With --sources: one cheap GET per key source (config/cases.yaml `preflight.sources`). A source
   that doesn't answer is a named gap, never a stop: the pull carries on PARTIAL.

Prints {"verdict", "say", "stops", "gaps", "notes", "events"}; `say` is one plain sentence.
Verdicts and exits: go 0, go_with_gaps 3 (gaps named), words_only 3 (no event can be numbered:
the briefing is words only), stop 4 (`stops` says why). Exit 2: bad arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config, events, question  # noqa: E402
from bb import case as bbcase  # noqa: E402

GO, GAPS, STOP = 0, 3, 4


def _cfg() -> dict:
    return config.load("cases")["preflight"]


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def event_check(ev: dict, now: datetime, cfg: dict | None = None) -> dict:
    """{event, numberable, kind, basis_hint, why}. basis_hint: models | history | None."""
    cfg = cfg or _cfg()
    out = {"event": ev.get("id"), "numberable": False, "kind": None, "basis_hint": None, "why": None}
    try:
        kind = events.classify(ev)
    except (events.EventError, KeyError) as e:
        return out | {"why": f"code has no number for this kind of event yet ({e})"}
    out["kind"] = kind
    try:
        lat, lon, _ = events.point(ev)
    except (events.EventError, KeyError) as e:
        return out | {"why": f"the place isn't one Bluebird knows ({e})"}
    w = ev["window"]
    start, end = _t(w["start_utc"]), _t(w["end_utc"])
    if end <= now:
        return out | {"why": "the window has already ended"}
    lead_h = (start - now).total_seconds() / 3600.0
    reach = float(cfg["reach_h"].get(kind, 0))
    if lead_h <= reach:
        return out | {"numberable": True, "basis_hint": "models"}
    hist = config.load("events").get("history", {})
    from bb import history
    has_acis = history.acis_id(ev, lat, lon) is not None
    if kind in cfg["history_kinds"] and hist.get("enabled") and has_acis:
        return out | {"numberable": True, "basis_hint": "history"}
    return out | {"why": f"it starts past the models' reach ({reach / 24:.0f} days) and past years "
                         "can't stand in for this kind of event"}


def case_state(case_id: str, run_id: str | None, now: datetime) -> tuple[list[str], list[str]]:
    """(stops, notes)."""
    stops, notes = [], []
    lock = bbcase.read_lock(case_id)
    if bbcase._live(lock, now) and lock.get("run_id") != run_id:
        stops.append(f"another run ({lock.get('run_id')}) is working on this case until {lock.get('expires_utc')}")
    try:
        ph = bbcase.read_phase(case_id)
    except bbcase.CaseError as e:
        stops.append(f"the case's state can't be read ({e})")
        return stops, notes
    if ph["phase"] not in ("framed", "baseline", "published") and ph.get("run_id") != run_id:
        notes.append(f"an earlier run ({ph.get('run_id')}) stopped at phase {ph['phase']}; "
                     "this run starts the case over")
    return stops, notes


def sources(session, cfg: dict | None = None) -> list[str]:
    cfg = cfg or _cfg()
    gaps = []
    for s in cfg["sources"]:
        try:
            session.get(s["url"], timeout=float(cfg["source_timeout_s"]), cache=False)
        except Exception as e:     # noqa: BLE001 - any failure is a named gap, never a crash
            gaps.append(f"{s['name']} isn't answering ({type(e).__name__})")
    return gaps


def preflight(case_id: str, run_id: str | None = None, now: datetime | None = None,
              session=None) -> tuple[int, dict]:
    now = now or datetime.now(timezone.utc)
    cfg = _cfg()
    stops, gaps, notes, evs = [], [], [], []
    try:
        q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    except (bbcase.CaseError, OSError, ValueError) as e:
        q, stops = None, [f"the case can't be read ({e})"]
    if q is not None:
        errs = [e for e in question.check(q) if "no event has a code number" not in e]
        if errs:
            stops.append("the framed question isn't valid: " + "; ".join(errs[:3]))
        st, nt = case_state(case_id, run_id, now)
        stops += st
        notes += nt
        if not errs:
            evs = [event_check(e, now, cfg) for e in q["events"]]
            for e in evs:
                if not e["numberable"]:
                    gaps.append(f"{e['event']}: {e['why']}")
                elif e["basis_hint"] == "history":
                    notes.append(f"{e['event']}: past the models' reach, so its number is past years only")
    if session is not None and not stops:
        gaps += sources(session, cfg)
    if stops:
        verdict, code = "stop", STOP
        say = "Stopped before any work: " + stops[0] + "."
    elif evs and not any(e["numberable"] for e in evs):
        verdict, code = "words_only", GAPS
        say = "Bluebird can't number any part of this question, so the team's answer will be in words only."
    elif gaps:
        verdict, code = "go_with_gaps", GAPS
        say = "Going ahead with gaps: " + "; ".join(gaps[:3]) + "."
    else:
        verdict, code = "go", GO
        say = "All checks passed."
    return code, {"verdict": verdict, "say": say, "stops": stops, "gaps": gaps, "notes": notes, "events": evs}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb preflight")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", default=None)
    ap.add_argument("--sources", action="store_true", help="also check the key sources answer")
    ap.add_argument("--now", default=None)
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 2
    now = _t(a.now) if a.now else None
    session = None
    if a.sources:
        from bb import net
        session = net.Session(a.run)
    code, rec = preflight(a.case, a.run, now, session)
    print(json.dumps(rec, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
