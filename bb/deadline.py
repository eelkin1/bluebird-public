"""Per-command time limits for the forecasters' data commands (step 1, item 1.6).

A seat's `bb` command that hangs used to run until the run environment's 15-minute Bash limit and
return nothing, holding the whole desk. `arm(argv)` starts a timer for the commands listed in
config/deadlines.yaml; when it fires, the command prints a named gap in the usual `gaps:` form
and the process exits at once (worker threads waiting on the network can't hold it open).

Armed only from `python -m bb` (the `bb` launcher), never when tests call `cli.main` directly.
`BB_DEADLINE_OFF=1` turns it off (backfills and builders running long pulls by hand).

A round's finish time (step 4 Q1, JC-S4-3): on a morning with a 7:00 release, the desk driver writes the round's
latest finish to `out/stage.json` (`open_stage`). A listed command started after it, or still running at it, stops
and asks the forecaster to hand back what it has. Nothing reads the clock on a morning that is on time.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config


def limit_for(argv: list[str], cfg: dict | None = None) -> float | None:
    if os.environ.get("BB_DEADLINE_OFF") or not argv:
        return None
    cmds = (cfg or config.load("deadlines")).get("commands") or {}
    sec = cmds.get(f"{argv[0]} {argv[1]}") if len(argv) > 1 else None
    if sec is None and not any(k.startswith(f"{argv[0]} ") for k in cmds):
        sec = cmds.get(argv[0])     # a command listed by subcommand has no limit for the others
    return float(sec) if sec else None


def gap_text(argv: list[str], sec: float) -> str:
    cmd = " ".join(argv[:2]) if argv[:1] == ["wn3"] else argv[0]
    return (f"bb {cmd} · stopped at its {sec:.0f} s limit\n"
            f"gaps: bb {cmd} did not finish within its {sec:.0f} s limit and returned nothing "
            f"(a slow data host); try a shorter window or one source, or go on without it\n")


# ---- a round's finish time ----------------------------------------------------------------------

STALE_H = 1.0      # a stage file this long past its time was left by a run that died: ignore it


def _files() -> tuple[Path, Path]:
    return config.ROOT / "out" / "stage.json", config.ROOT / "out" / "stage_stops.jsonl"


def open_stage(name: str, until: datetime) -> None:
    stage, stops = _files()
    stage.parent.mkdir(parents=True, exist_ok=True)
    stops.unlink(missing_ok=True)
    stage.write_text(json.dumps({"round": name, "until_utc": until.astimezone(timezone.utc).isoformat()}) + "\n")


def close_stage() -> list[str]:
    """End the round: -> the commands that were stopped because its time was up."""
    stage, stops = _files()
    got = []
    try:
        got = [json.loads(ln)["command"] for ln in stops.read_text().splitlines() if ln.strip()]
    except (OSError, ValueError, KeyError):
        pass
    stage.unlink(missing_ok=True)
    stops.unlink(missing_ok=True)
    return got


def stage_left(now: datetime | None = None) -> float | None:
    """Seconds until the open round's finish time (0 or less: it has passed), or None when no round is timed."""
    try:
        until = datetime.fromisoformat(json.loads(_files()[0].read_text())["until_utc"])
        left = (until - (now or datetime.now(timezone.utc))).total_seconds()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None if left < -STALE_H * 3600 else left


def stage_text(argv: list[str]) -> str:
    cmd = " ".join(argv[:2]) if argv[:1] == ["wn3"] else argv[0]
    try:
        with _files()[1].open("a") as f:
            f.write(json.dumps({"command": f"bb {cmd}"}) + "\n")
    except OSError:
        pass
    if argv[0] == "page":
        return "bb page · stopped: time is up and the briefing is due. The last page that passed this check goes out. Hand back now.\n"
    return (f"bb {cmd} · stopped: this round's time is up, the briefing is due\n"
            f"gaps: bb {cmd} not run to the end (out of time). Hand back your memo now from what you already have, "
            f"and name this under gaps\n")


def arm(argv: list[str], out=None, exit_fn=os._exit, cfg: dict | None = None) -> threading.Timer | None:
    """Start the timer for this command; returns it (cancel it when the command finishes)."""
    sec = limit_for(argv, cfg)
    if sec is None:
        return None
    stream = out or sys.stdout
    left = stage_left()
    timed = left is not None and left < sec
    if timed:
        sec = max(0.0, left)

    def fire() -> None:
        try:
            stream.write(stage_text(argv) if timed else gap_text(argv, sec))
            stream.flush()
        finally:
            exit_fn(0)

    if timed and sec <= 0:
        fire()
        return None
    t = threading.Timer(sec, fire)
    t.daemon = True
    t.start()
    return t
