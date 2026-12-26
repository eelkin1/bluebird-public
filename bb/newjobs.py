"""SWITCHED OFF in config/newjobs.yaml. With it off no run folder gets a `jobs.json`, and everything that reads one does what it did before.
With it on, a briefing's team is told, in its briefs (`section`):

- the Local and Mesoscale Analysts: explain the weather behind each number, and propose changes only where the trained code didn't make it;
- the Ensemble and Observations Analysts: report where the models split and what the sky is doing; no changes to any number;
- the Red Team and the Wildcard: name one way the forecast could fail, the first sign of it, when, and what to do then (bb.failsigns).

Which numbers the trained code made is bb.assemble's to say (`closed`), whether this is on or not. K-ville's night desk is left out.
"""

from __future__ import annotations

import json
from pathlib import Path

from bb import config

FILE = "jobs.json"


def cfg() -> dict:
    return config.load("newjobs")


def on(q: dict | None, night_desk: bool = False) -> bool:
    return cfg().get("enabled") is True and not night_desk and not (q or {}).get("night_desk") and not str((q or {}).get("case", "")).startswith("kville")


def start(rdir: Path, q: dict, night_desk: bool = False) -> dict | None:
    """Fix this run's jobs before its briefs are written, so that a setting changed while it runs changes nothing."""
    if not on(q, night_desk):
        return None
    doc = {"movers": cfg()["movers"], "failure_seats": cfg()["failure_seats"]}
    from bb.output import atomic_write
    atomic_write(rdir / FILE, (json.dumps(doc, indent=1) + "\n").encode())
    return doc


def read(rdir: Path) -> dict | None:
    """This run's jobs, or None: the desk as it always was."""
    try:
        return json.loads((rdir / FILE).read_text())
    except (OSError, ValueError):
        return None


JOB = {
    "local-analyst": "say what the ground, the water, the clouds and the office's own forecasters make of this number: why the weather gives it, "
                     "in plain physics he would follow, and which local detail could make it wrong",
    "mesoscale-analyst": "say what the next two days' column and storm-scale runs make of this number: what falls, when it changes and why, "
                         "and which detail the number is most exposed to",
    "ensemble-analyst": "say where the models split, into which stories, how many are in each, and what separates them. Where they agree, say so in a line",
    "observations-analyst": "say what the sky is doing now, whether it fits the forecast, and which reading would be the first to say it doesn't",
}


def _told(shut: list[str]) -> str:
    return (f"Trained code makes the number for {', '.join(shut)}. Tested on thousands of past forecasts, forecasters' changes to numbers like it added "
            "nothing, so none is taken: propose no move there. If you think it is wrong, say why in your bottom line, with your own odds: that is recorded and scored.")


def section(q: dict, seat: str, jobs: dict | None, closed: dict[str, str]) -> str:
    """This forecaster's job on this case. It says what a good memo does here, not how to write one. With the new jobs off it is "", unless
    a number is closed: whoever could propose a change is always told that one won't be taken (JC-NJ-7)."""
    if not jobs:
        shut = [e["id"] for e in q.get("events", []) if e["id"] in closed]
        return f"\n## Numbers that are closed\n\n{_told(shut)}\n" if shut and seat != "scout" else ""
    out = ["", "## Your job on this case", "", "Where this differs from your seat file, this is what counts."]
    ids = [e["id"] for e in q.get("events", [])]
    shut, free = [e for e in ids if e in closed], [e for e in ids if e not in closed]
    if seat in JOB:
        out += ["", f"Your memo succeeds when it helps Owner understand the number: {JOB[seat]}."]
    if seat in jobs["movers"]:
        if shut:
            out += ["", _told(shut)]
        if free:
            out += ["", f"{', '.join(free)} {'is' if len(free) == 1 else 'are'} open: propose a change there when you see a physical reason the starting number misses."]
    elif seat in JOB:
        out += ["", "You change no number, on any event: leave `moves` empty. Your own odds are still recorded and scored."]
    if seat in jobs["failure_seats"]:
        from bb import failsigns
        out += ["", failsigns.ask(q, seat)]
    return "\n".join(out) + "\n" if len(out) > 4 else ""
