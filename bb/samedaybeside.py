"""The hourly run's side of the same-day numbers: starts `python -m bb.samedayrun moment` beside its other work and reads what it said. One hour in five has a moment."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from bb import config, sameday

UTC = timezone.utc


def which(now: datetime) -> int | None:
    """The moment this hour is, for the hourly run; the first belongs to the engine's morning run."""
    for n, t in enumerate(sameday.cfg()["moments"]):
        if t and now.hour == int(t[:2]) and int(t[3:]) <= now.minute <= sameday.cfg()["latest_min"]:
            return n
    return None


def start(run: str, now: datetime, root: Path, spawn=None) -> dict | None:
    """None when this hour isn't one of its moments."""
    if which(now.astimezone(UTC)) is None:
        return None
    log = Path(root) / "out" / f"sameday-{run}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as f:
        p = (spawn or _spawn)([sys.executable, "-m", "bb.samedayrun", "moment"], f)
    return {"result": "running", "pid": p.pid, "log": str(log), "until": time.time() + float(sameday.cfg()["run"]["budget_s"])}


def _spawn(words: list[str], f):
    return subprocess.Popen(words, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=config.ROOT, start_new_session=True)


def running(pid: int) -> bool:
    """The driver's own calls are separate processes, so it can be a child of this one or not."""
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
        return "Z" != Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False


def finish(job: dict, sleep=time.sleep) -> dict:
    """Waits for it, but not past its limit; then it is stopped, and this moment has no number."""
    while (on := running(job["pid"])) and time.time() < job["until"]:
        sleep(2)
    if on:
        os.killpg(job["pid"], signal.SIGKILL)
        return {"result": "failed: took too long and was stopped"}
    said = [x for x in Path(job["log"]).read_text(errors="replace").splitlines() if x.strip()]
    last = said[-1] if said else "said nothing"
    return {"result": last[:300] if last.startswith(("{", "moment", "nothing made", "not one")) else f"failed: {last[:200]}"}
