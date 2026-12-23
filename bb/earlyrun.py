"""    python -m bb.earlyrun fire                # builder: start one now, or say why not
    python -m bb.earlyrun claim               # runner: take the turn; prints {"run": RUN} or {"refused": why}
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config

CLAIMS = "ops/runs/early"
RECORDS = "ops/runs/watchdog"
MORNING = "ops/runs/dispatch"
ID = "w%Y%m%dT%H%M%SZ"


def cfg() -> dict:
    return config.load("watchdog")["early_run"]


def _names(folder: str, ref: str = "origin/main") -> list[str]:
    ls = subprocess.run(["git", "ls-tree", "--name-only", f"{ref}:{folder}"], cwd=config.ROOT, capture_output=True, text=True)
    return [n[:-5] for n in ls.stdout.split() if n.endswith(".json")]


def _at(run: str) -> datetime | None:
    try:
        return datetime.strptime(run, ID).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _morning_done(now: datetime, ref: str = "origin/main") -> bool:
    """Today's 7:12 am run has a finished record on main (it commits one when it starts, too)."""
    day = now.astimezone(ZoneInfo(config.load("watchdog")["tz"])).strftime("m%Y%m%dT")
    for n in _names(MORNING, ref):
        if n.startswith(day):
            got = subprocess.run(["git", "show", f"{ref}:{MORNING}/{n}.json"], cwd=config.ROOT, capture_output=True, text=True)
            try:
                if json.loads(got.stdout).get("step") == "done":
                    return True
            except ValueError:
                continue
    return False


def going(now: datetime, claims: list[str], records: list[str]) -> str | None:
    """The early run that has its turn now: claimed, no record yet, and not so old that it has died."""
    dead = timedelta(minutes=cfg()["dead_minutes"])
    return next((r for r in claims if (t := _at(r)) and now - t < dead and r not in records), None)


def wait_clear(now=None, state=None, sleep=time.sleep) -> str | None:
    """The scheduled run, before it starts: let an early run that is still writing the same cards finish. Returns the run it
    stopped waiting for, if any; the scheduled run then goes ahead, since only it sends alerts."""
    now = now or (lambda: datetime.now(timezone.utc))
    if state is None:
        def state():
            subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=config.ROOT, capture_output=True)
            return _names(CLAIMS), _names(RECORDS)
    end = now() + timedelta(seconds=cfg()["wait_seconds"])
    while (r := going(now(), *state())):
        if now() >= end:
            return r
        sleep(20)
    return None


def why_not(now: datetime, claims: list[str], records: list[str], morning_done: bool = True) -> str | None:
    """None when an early run may start now. A run is over when its record is on main; one with no record after `dead_minutes`
    has died."""
    c = cfg()
    dead = timedelta(minutes=c["dead_minutes"])
    slot = now.replace(minute=c["scheduled_minute"], second=0, microsecond=0)
    nxt = slot if slot > now else slot + timedelta(hours=1)
    if nxt - now < timedelta(minutes=c["clear_minutes"]):
        return f"the scheduled run starts at {nxt:%H:%M}Z, and this one might not be done by then"
    last = nxt - timedelta(hours=1)
    if now - last < dead and not any(last <= t < nxt and r not in claims for r in records if (t := _at(r))):
        return f"the {last:%H:%M}Z scheduled run has no record on main yet, so it is probably still going"
    if (r := going(now, claims, records)):
        return f"early run {r} is still going"
    a, b = c["morning"]
    if not morning_done and a <= f"{now.astimezone(ZoneInfo(config.load('watchdog')['tz'])):%H:%M}" < b:
        return "the 7:12 am run writes the same cards and isn't done yet"
    return None


def check(now: datetime | None = None) -> str | None:
    subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=config.ROOT, capture_output=True)
    now = now or datetime.now(timezone.utc)
    return why_not(now, _names(CLAIMS), _names(RECORDS), _morning_done(now))


def claim(now: datetime | None = None, commit=None) -> dict:
    """The claim goes to main before anything else runs, so the next `why_not` sees it."""
    from bb import watchdog
    now = now or datetime.now(timezone.utc)
    if (why := check(now)):
        return {"refused": why}
    run = now.strftime(ID)
    p = config.ROOT / CLAIMS / f"{run}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"run": run, "claimed_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")
    if commit is None:
        from bb.dispatchnext import _run
        def commit(r, path):  # noqa: E306
            return _run("commit", ["-m", f"Early hourly run {r}: started", "--branch", "main", "--run", r, "--slot", r, path])[0] == 0
    if not commit(run, CLAIMS):
        return {"refused": "the claim couldn't be written to main"}
    watchdog.save(watchdog.load(run) | {"early": True})
    return {"run": run}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.earlyrun", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["fire", "claim"])
    a = ap.parse_args(argv)
    if a.cmd == "claim":
        out = claim()
    elif (why := check()):
        out = {"refused": why}
    else:
        from bb import testfire
        try:
            out = testfire.fire("hourly-early")
        except testfire.FireError as e:
            out = {"refused": str(e)}
    print(json.dumps(out))
    return 1 if "refused" in out else 0


if __name__ == "__main__":
    raise SystemExit(main())
