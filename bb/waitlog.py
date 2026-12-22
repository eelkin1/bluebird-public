"""Wait on a background command's log (level 3.4 segment 1).

The desk-briefing run starts `bb pull --full` in the background (it can take 25 minutes). The
harness refuses a long `sleep` and the seat policy doesn't allow Monitor, so the run waits with
this instead: one command that polls the log and returns as soon as a marker line appears, or
after `full.wait_s` seconds (config/snapshot.yaml), under the Bash tool's 10-minute limit.

    python -m bb.waitlog FILE --until TEXT [--until TEXT ...] [--max SECONDS]

A marker matches a line that starts with TEXT. Prints the last 20 lines of the log either way.
Exit 0: a marker appeared. Exit 1: time limit reached, no marker yet (run it again), or no log file at
all after `full.wait_start_s` seconds (the command never started). Exit 2: bad arguments.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from bb import config

TAIL = 20


def found(path: Path, markers: list[str]) -> tuple[bool, list[str]]:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return False, []
    return any(ln.startswith(m) for ln in lines for m in markers), lines[-TAIL:]


def wait(path: Path, markers: list[str], max_s: float, poll_s: float,
         sleep=time.sleep, clock=time.monotonic, start_s: float | None = None) -> tuple[bool, list[str]]:
    """`start_s`: give up this early when the log file does not even exist."""
    t0 = clock()
    end = t0 + max_s
    while True:
        ok, tail = found(path, markers)
        if ok or clock() >= end or (start_s is not None and clock() - t0 >= start_s and not path.exists()):
            return ok, tail
        sleep(min(poll_s, max(0.0, end - clock())))


def main(argv: list[str] | None = None) -> int:
    cfg = config.load("snapshot")["full"]
    ap = argparse.ArgumentParser(prog="python -m bb.waitlog")
    ap.add_argument("file", type=Path)
    ap.add_argument("--until", action="append", required=True)
    ap.add_argument("--max", type=float, default=float(cfg["wait_s"]))
    a = ap.parse_args(argv)
    if a.max <= 0 or a.max > float(cfg["wait_max_s"]):
        print(f"bb.waitlog: --max must be between 0 and {cfg['wait_max_s']} seconds", file=sys.stderr)
        return 2
    ok, tail = wait(a.file, a.until, a.max, float(cfg["wait_poll_s"]),
                    start_s=float(cfg["wait_start_s"]))
    say = "marker found" if ok else "still running; run this again" if a.file.exists() else "never started: no log file"
    print(f"bb.waitlog: {say} ({a.file})")
    print("\n".join(tail))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
