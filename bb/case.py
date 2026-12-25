"""Case files: layout, the phase state machine and the one-writer lock (level 3.1).

Product Document sections 6 and 23. A case is a folder `cases/<id>/`:

    question.json          the frame (schemas/question.json), written once by `new`
    phase.json             where the case stands, with its history (this module)
    lock.json              the one writer, with a 45-minute expiry (config/cases.yaml)
    data/                  tool outputs (bb.output)
    runs/<run_id>/         everything one run writes: briefs/<seat>.md,
                           memos/r<round>/<seat>.json (and the raw hand-back text),
                           challenge/, log.jsonl

phase.json and lock.json are the only shared files a run rewrites, and only while it holds
the lock; everything else a run writes is under its own `runs/<run_id>/`.

**Phases.** framed → baseline → r1_open → r1_closed → scenarios → challenge → r2 →
assembled → edited → published. Moves are one step forward, plus three shortcuts:
- framed → published, only for a quick-tier case (the quick take was the answer);
- assembled → published, skipping `edited` (the Standards Editor runs on full briefings only);
- published → baseline, a reconvene (an update on an open case, by a new run).
Anything else is refused; there is no way back to an earlier phase within a briefing, so a
round-one read gate that opened (r1_closed) never closes again during that briefing.

**Lock.** `acquire` succeeds when there is no lock, the lock has expired, or this run already
holds it (which refreshes the expiry). Between runs in different containers the lock only
counts once it is on main: a run pulls main, acquires, and commits lock.json through
`python -m bb.commit`; if the push loses a race it re-reads the lock and stops if another run
holds it. `set_phase` and `release` refuse unless this run holds a live lock.

    python -m bb.case new QUESTION.json --run RUN
    python -m bb.case lock CASE --run RUN
    python -m bb.case phase CASE --to PHASE --run RUN
    python -m bb.case unlock CASE --run RUN
    python -m bb.case status CASE

Each prints one JSON object; exit 0 on success, 1 when refused. Standard library plus
bb.config (YAML), no network.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config, question, runmeta
from bb.output import CASE_ID, atomic_write

PHASES = ["framed", "baseline", "r1_open", "r1_closed", "scenarios", "challenge", "r2",
          "assembled", "edited", "published"]
SHORTCUTS = {("assembled", "published"), ("published", "baseline")}
QUICK_ONLY = ("framed", "published")
SEAT_FILE = question.SEAT


class CaseError(ValueError):
    """A refused case operation (bad id, illegal transition, lock not held)."""


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def cases_root(root: Path | None = None) -> Path:
    return root or config.ROOT / "cases"


def case_path(case_id: str, root: Path | None = None) -> Path:
    if not isinstance(case_id, str) or not CASE_ID.match(case_id):
        raise CaseError(f"bad case id {case_id!r}")
    return cases_root(root) / case_id


def _run(run_id: str) -> str:
    if not runmeta.valid_run_id(run_id or ""):
        raise CaseError(f"bad run id {run_id!r}")
    return run_id


def _seat(seat: str) -> str:
    if not isinstance(seat, str) or not SEAT_FILE.fullmatch(seat):
        raise CaseError(f"bad seat name {seat!r}")
    return seat


# ---- Layout ------------------------------------------------------------------------------

def run_dir(case_id: str, run_id: str, root: Path | None = None) -> Path:
    return case_path(case_id, root) / "runs" / _run(run_id)


def brief_path(case_id: str, run_id: str, seat: str, root: Path | None = None) -> Path:
    return run_dir(case_id, run_id, root) / "briefs" / f"{_seat(seat)}.md"


def memo_path(case_id: str, run_id: str, rnd: int, seat: str, root: Path | None = None) -> Path:
    if rnd not in (1, 2):
        raise CaseError("round must be 1 or 2")
    return run_dir(case_id, run_id, root) / "memos" / f"r{rnd}" / f"{_seat(seat)}.json"


def challenge_dir(case_id: str, run_id: str, root: Path | None = None) -> Path:
    return run_dir(case_id, run_id, root) / "challenge"


def _write_json(path: Path, obj: dict) -> None:
    atomic_write(path, (json.dumps(obj, indent=1, sort_keys=True) + "\n").encode())


# ---- Lock --------------------------------------------------------------------------------

def lock_minutes() -> float:
    return float(config.load("cases")["lock_minutes"])


def read_lock(case_id: str, root: Path | None = None) -> dict | None:
    try:
        return json.loads((case_path(case_id, root) / "lock.json").read_text())
    except (OSError, ValueError):
        return None


def _live(lock: dict | None, now: datetime) -> bool:
    try:
        return lock is not None and _parse(lock["expires_utc"]) > now
    except (KeyError, TypeError, ValueError):
        return False  # an unreadable lock is treated as expired


def holds_lock(case_id: str, run_id: str, root: Path | None = None, now: datetime | None = None) -> bool:
    lock = read_lock(case_id, root)
    return _live(lock, _now(now)) and lock.get("run_id") == run_id


def acquire(case_id: str, run_id: str, root: Path | None = None, now: datetime | None = None) -> dict:
    _run(run_id)
    t = _now(now)
    d = case_path(case_id, root)
    if not (d / "question.json").exists():
        raise CaseError(f"no case {case_id}")
    lock = read_lock(case_id, root)
    if _live(lock, t) and lock.get("run_id") != run_id:
        raise CaseError(f"case {case_id} is locked by {lock.get('run_id')} until {lock.get('expires_utc')}")
    new = {"run_id": run_id, "acquired_utc": _iso(t),
           "expires_utc": _iso(t + timedelta(minutes=lock_minutes()))}
    if lock and not _live(lock, t) and lock.get("run_id") != run_id:
        new["took_over_from"] = lock.get("run_id")
    _write_json(d / "lock.json", new)
    if read_lock(case_id, root) != new:  # another writer got there between our read and write
        raise CaseError(f"lost the race for case {case_id}")
    return new


def renew(case_id: str, run_id: str, root: Path | None = None, now: datetime | None = None) -> bool:
    """Push a run's lock expiry forward."""
    lock = read_lock(case_id, root)
    if not lock or lock.get("run_id") != run_id:
        return False
    t = _now(now)
    new = dict(lock, expires_utc=_iso(t + timedelta(minutes=lock_minutes())), renewed_utc=_iso(t))
    _write_json(case_path(case_id, root) / "lock.json", new)
    return read_lock(case_id, root) == new


def release(case_id: str, run_id: str, root: Path | None = None, now: datetime | None = None) -> None:
    if not holds_lock(case_id, run_id, root, now):
        raise CaseError(f"run {run_id} does not hold the lock on {case_id}")
    (case_path(case_id, root) / "lock.json").unlink()


# ---- Phase -------------------------------------------------------------------------------

def read_phase(case_id: str, root: Path | None = None) -> dict:
    try:
        ph = json.loads((case_path(case_id, root) / "phase.json").read_text())
    except (OSError, ValueError) as e:
        raise CaseError(f"case {case_id} has no readable phase.json: {e}") from e
    if ph.get("phase") not in PHASES:
        raise CaseError(f"case {case_id} phase.json names unknown phase {ph.get('phase')!r}")
    return ph


def allowed(src: str, dst: str, tier: str) -> bool:
    if src not in PHASES or dst not in PHASES:
        return False
    if PHASES.index(dst) == PHASES.index(src) + 1:
        return True
    if (src, dst) == QUICK_ONLY:
        return tier == "quick"
    return (src, dst) in SHORTCUTS


def set_phase(case_id: str, dst: str, run_id: str, root: Path | None = None,
              now: datetime | None = None) -> dict:
    t = _now(now)
    if not holds_lock(case_id, run_id, root, t):
        raise CaseError(f"run {run_id} must hold the lock on {case_id} to change its phase")
    ph = read_phase(case_id, root)
    tier = ph.get("tier", "")
    if run_id.startswith("i") and (ph["phase"], dst) == QUICK_ONLY:
        tier = "quick"   # the intake closing a simple question with its quick take (charter step 4)
    restart = (dst == "baseline" and ph.get("run_id") != run_id and run_id.startswith("d")
               and ph["phase"] not in ("framed", "baseline"))
    if not allowed(ph["phase"], dst, tier) and not restart:
        raise CaseError(f"case {case_id}: {ph['phase']} → {dst} is not allowed")
    if restart:
        ph.setdefault("history", []).append({"restart_from": ph["phase"], "abandoned_run": ph.get("run_id"),
                                             "run_id": run_id, "at_utc": _iso(t)})
    ph["phase"] = dst
    ph["run_id"] = run_id
    ph["updated_utc"] = _iso(t)
    ph.setdefault("history", []).append({"phase": dst, "run_id": run_id, "at_utc": _iso(t)})
    _write_json(case_path(case_id, root) / "phase.json", ph)
    return ph


def force_phase(case_id: str, dst: str, run_id: str, root: Path | None = None) -> dict:
    """"""
    if not holds_lock(case_id, run_id, root):
        raise CaseError(f"run {run_id} must hold the lock on {case_id} to change its phase")
    try:
        ph = read_phase(case_id, root)
    except CaseError:
        try:
            q = json.loads((case_path(case_id, root) / "question.json").read_text())
        except (OSError, ValueError):
            q = {}
        ph = {"case": case_id, "phase": "framed", "tier": q.get("tier", "full"), "history": []}
    t = _iso(_now(None))
    ph["phase"], ph["run_id"], ph["updated_utc"] = dst, run_id, t
    ph.setdefault("history", []).append({"phase": dst, "run_id": run_id, "at_utc": t, "forced": True})
    _write_json(case_path(case_id, root) / "phase.json", ph)
    return ph


def new_case(q: dict, run_id: str, root: Path | None = None, now: datetime | None = None) -> dict:
    """Write question.json and phase.json (framed) for a new case. Refuses an existing case."""
    _run(run_id)
    errs = question.check(q)
    if errs:
        raise CaseError("question.json is invalid: " + "; ".join(errs))
    d = case_path(q["case"], root)
    if (d / "question.json").exists() or (d / "phase.json").exists():
        raise CaseError(f"case {q['case']} already exists; an update works from its phase.json")
    t = _now(now)
    _write_json(d / "question.json", q)
    ph = {"schema": "phase.v1", "case": q["case"], "tier": q["tier"], "phase": "framed",
          "run_id": run_id, "updated_utc": _iso(t),
          "history": [{"phase": "framed", "run_id": run_id, "at_utc": _iso(t)}]}
    _write_json(d / "phase.json", ph)
    return ph


def status(case_id: str, root: Path | None = None, now: datetime | None = None) -> dict:
    ph = read_phase(case_id, root)
    lock = read_lock(case_id, root)
    return {"case": case_id, "phase": ph["phase"], "tier": ph.get("tier"),
            "lock": lock if _live(lock, _now(now)) else None}


def owner_tz(at: datetime, cfg: dict | None = None) -> str:
    """"""
    from bb import whereabouts
    return whereabouts.tz(at, cfg)


def owner_where(at: datetime, cfg: dict | None = None) -> str:
    """"""
    from bb import whereabouts
    return whereabouts.describe(at, cfg)


def eta(minutes: int, now: datetime | None = None, cfg: dict | None = None) -> str:
    """"""
    from zoneinfo import ZoneInfo
    now = now or datetime.now(timezone.utc)
    tz = owner_tz(now, cfg)
    t = (now + timedelta(minutes=minutes)).astimezone(ZoneInfo(tz))
    city = tz.split("/")[-1].replace("_", " ")
    return f"{t:%H:%M} {'ET' if tz == 'America/New_York' else city + ' time'}"


def when(utc: str, now: datetime | None = None, cfg: dict | None = None) -> str:
    """"""
    from zoneinfo import ZoneInfo
    t = datetime.fromisoformat(utc.replace("Z", "+00:00"))

    def clock(x: datetime) -> str:
        h = x.strftime("%I").lstrip("0")
        return f"{h}{x.strftime(':%M') if x.minute else ''} {x.strftime('%p').lower()}"
    et = t.astimezone(ZoneInfo("America/New_York"))
    out = f"{et:%a} {et.day} {et:%b} {clock(et)} ET"
    tz = owner_tz(now or datetime.now(timezone.utc), cfg)
    if tz != "America/New_York":
        loc = t.astimezone(ZoneInfo(tz))
        day = "" if loc.date() == et.date() else f"{loc:%a} "
        out += f" ({day}{clock(loc)} {tz.split('/')[-1].replace('_', ' ')})"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.case")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("question")
    n.add_argument("--run", required=True)
    for name in ("lock", "unlock"):
        s = sub.add_parser(name)
        s.add_argument("case")
        s.add_argument("--run", required=True)
    p = sub.add_parser("phase")
    p.add_argument("case")
    p.add_argument("--to", required=True, choices=PHASES)
    p.add_argument("--run", required=True)
    sub.add_parser("status").add_argument("case")
    sub.add_parser("eta").add_argument("--minutes", type=int, default=40)
    sub.add_parser("when").add_argument("utc")
    a = ap.parse_args(argv)
    if a.cmd == "eta":
        print(eta(a.minutes))
        return 0
    if a.cmd == "when":
        print(when(a.utc))
        return 0
    try:
        if a.cmd == "new":
            out = new_case(json.loads(Path(a.question).read_text()), a.run)
        elif a.cmd == "lock":
            out = acquire(a.case, a.run)
        elif a.cmd == "unlock":
            release(a.case, a.run)
            out = {"case": a.case, "unlocked": True}
        elif a.cmd == "phase":
            out = set_phase(a.case, a.to, a.run)
        else:
            out = status(a.case)
    except (CaseError, OSError, ValueError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"ok": True, **out}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
