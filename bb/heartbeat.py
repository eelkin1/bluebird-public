"""The heartbeat run (level 1.8): claim the slot, write heartbeat cards, one controlled push.

Product Document section 24 (Reliability): "A run claims its slot with a marker; a re-run of
a claimed slot exits. Alerts are at-most-once: `alerts/<id>.json` is committed with status
`sending` before the push fires." and "Each run writes heartbeat cards ... The page footer
turns amber after one missed slot and red after two." Settings: config/heartbeat.yaml.

    python -m bb.heartbeat slot [--at UTC]
    python -m bb.heartbeat claim --run RUN [--slot SLOT]
    python -m bb.heartbeat cards --run RUN --slot SLOT --stage start|pushed [--status ok|failed]
    python -m bb.heartbeat push-decide --run RUN --slot SLOT
    python -m bb.heartbeat push-done --run RUN --slot SLOT --result sent|failed

Exit codes: 0 done (claimed / PUSH line printed), 10 nothing to do (slot already claimed /
no push due), 2 refused, 3 a commit could not be pushed (for push-decide this means no push:
the alert must be on the remote before it fires). Markers and alert files go to the branch
in config (`claude/heartbeat`), which runs may push to. The push itself is the agent's one
`PushNotification` call with the exact printed line; code never sends it.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, commit, config

MARKERS = "ops/runs/slots"
ALERTS = "alerts"
CLAIMED, NOTHING, REFUSED, FAILED = 0, 10, 2, 3


def settings() -> dict:
    return config.load("heartbeat")


@dataclass(frozen=True)
class Slot:
    slot_id: str
    day: date              # local date
    scheduled: datetime    # UTC
    next_scheduled: datetime  # UTC, the following day's slot (DST-aware)
    late_minutes: int      # how late the run started (0 if early or on time)

    def stale_after(self, grace_minutes: int) -> datetime:
        return self.next_scheduled + timedelta(minutes=grace_minutes)


def _scheduled(day: date, cfg: dict) -> datetime:
    hh, mm = (int(x) for x in cfg["slot"]["local_time"].split(":"))
    local = datetime.combine(day, time(hh, mm), tzinfo=ZoneInfo(cfg["slot"]["tz"]))
    return local.astimezone(timezone.utc)


def slot_for(now: datetime, cfg: dict | None = None) -> Slot:
    """The slot a run starting at `now` (UTC) belongs to: the latest scheduled start at or
    before now + early_minutes, counted in local wall time so DST never shifts the slot."""
    cfg = cfg or settings()
    s = cfg["slot"]
    local_day = now.astimezone(ZoneInfo(s["tz"])).date()
    early = timedelta(minutes=s["early_minutes"])
    day = local_day if _scheduled(local_day, cfg) <= now + early else local_day - timedelta(days=1)
    sched = _scheduled(day, cfg)
    late = max(0, int((now - sched).total_seconds() // 60))
    return Slot(f"{s['prefix']}-{day:%Y%m%d}", day, sched, _scheduled(day + timedelta(days=1), cfg), late)


def slot_from_id(slot_id: str, cfg: dict | None = None) -> Slot:
    cfg = cfg or settings()
    prefix = cfg["slot"]["prefix"] + "-"
    if not slot_id.startswith(prefix):
        raise ValueError(f"slot must look like {prefix}YYYYMMDD")
    day = datetime.strptime(slot_id[len(prefix):], "%Y%m%d").date()
    return Slot(slot_id, day, _scheduled(day, cfg), _scheduled(day + timedelta(days=1), cfg), 0)


# --- remote state on the heartbeat branch -------------------------------------------------

def remote_read(git: commit.Git, branch: str, path: str) -> dict | None:
    """The JSON file at `path` on origin/<branch>, or None if the branch or file is absent."""
    if git(["ls-remote", "--exit-code", "--heads", "origin", branch]).returncode == 2:
        return None
    if git(["fetch", "-q", "origin", branch]).returncode != 0:
        raise OSError(f"could not fetch {branch}")
    shown = git(["show", f"FETCH_HEAD:{path}"])
    if shown.returncode != 0:
        return None
    try:
        return json.loads(shown.stdout)
    except ValueError:
        return {"unreadable": True}


WORKTREE = "out/state"


def _write_and_push(repo: Path, git: commit.Git, branch: str, path: str, data: dict,
                    message: str, **kw) -> commit.Result:
    """Commit in a fresh throwaway worktree at the state branch's tip (or main, before the
    branch exists), so the run's own checkout never moves onto the state branch, whose older
    copy of main would replace the code mid-run."""
    wt = repo / WORKTREE
    git(["worktree", "remove", "--force", WORKTREE])
    git(["worktree", "prune"])
    start = "origin/main"
    if git(["ls-remote", "--exit-code", "--heads", "origin", branch]).returncode != 2:
        if git(["fetch", "-q", "origin", branch]).returncode != 0:
            raise OSError(f"could not fetch {branch}")
        start = git(["rev-parse", "FETCH_HEAD"]).stdout.strip()
    made = git(["worktree", "add", "-q", "--detach", WORKTREE, start])
    if made.returncode != 0:
        raise OSError(f"could not make the state worktree: {made.stderr.strip()[:200]}")
    wgit = commit.make_git(wt)
    base = wgit(["rev-parse", "HEAD"]).stdout.strip()
    cards.write_json(wt / path, data)
    return commit.commit_and_push([path], message, branch, wgit, base=base, **kw)


def claim(run_id: str, slot: Slot, repo: Path, git: commit.Git, cfg: dict | None = None,
          now: datetime | None = None, **kw) -> tuple[int, str]:
    cfg = cfg or settings()
    branch = cfg["branch"]
    path = f"{MARKERS}/{slot.slot_id}.json"
    held = remote_read(git, branch, path)
    if held is not None:
        return NOTHING, f"already claimed: {slot.slot_id} by {held.get('run_id', '?')}; exiting"
    now = now or datetime.now(timezone.utc)
    marker = {"run_id": run_id, "slot": slot.slot_id, "claimed_utc": cards.utc_text(now),
              "scheduled_utc": cards.utc_text(slot.scheduled), "late_minutes": slot.late_minutes,
              "late": slot.late_minutes > cfg["slot"]["late_minutes"]}
    res = _write_and_push(repo, git, branch, path, marker, f"Heartbeat: claim {slot.slot_id} ({run_id})", **kw)
    if res.status != "pushed":
        held = remote_read(git, branch, path)
        if held is not None and held.get("run_id") != run_id:
            return NOTHING, f"lost the race: {slot.slot_id} claimed by {held.get('run_id', '?')}; exiting"
        return FAILED, f"could not push the claim for {slot.slot_id}: {res.log[-1:] or res.status}"
    return CLAIMED, f"claimed {slot.slot_id} (late {slot.late_minutes} min)"


# --- cards -------------------------------------------------------------------------------

def history_card(run_id: str, slot: Slot, status: str, *, now: datetime, cfg: dict,
                 version: str | None = None) -> dict:
    """ops/heartbeat/<slot>: one per day, so the footer can show the last few days."""
    return cards.validate_card({
        "card_id": f"ops/heartbeat/{slot.slot_id}",
        "version": cards.CONTRACT_VERSION,
        "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(max(slot.stale_after(cfg["slot"]["grace_minutes"]),
                                              now + timedelta(minutes=1))),
        "desk_version": version or cards.desk_version(),
        "writer": slot.slot_id,
        "model_runs": [],
        "payload": {"run_id": run_id, "slot": slot.slot_id, "status": status,
                    "day": slot.day.isoformat(), "scheduled_utc": cards.utc_text(slot.scheduled)},
    })


def stage_cards(run_id: str, slot: Slot, stage: str, status: str, *, now: datetime | None = None,
                cfg: dict | None = None, version: str | None = None) -> list[dict]:
    """`start` writes now/heartbeat/start; `pushed` writes now/heartbeat/pushed (the footer's
    card, stale at the next slot plus grace) and the day's history card."""
    cfg = cfg or settings()
    now = now or datetime.now(timezone.utc)
    stale = max(slot.stale_after(cfg["slot"]["grace_minutes"]), now + timedelta(minutes=1))
    stale_minutes = int((stale - now).total_seconds() // 60) + 1
    out = [cards.heartbeat_card(run_id, slot.slot_id, stage, status, now=now,
                                stale_minutes=stale_minutes, version=version)]
    if stage == "pushed":
        out.append(history_card(run_id, slot, status, now=now, cfg=cfg, version=version))
    return out


# --- the one controlled push ---------------------------------------------------------------

def push_line(slot: Slot, now: datetime, cfg: dict) -> str:
    local = now.astimezone(ZoneInfo(cfg["slot"]["tz"]))
    clock = local.strftime("%I:%M %p").lstrip("0").lower()
    return cfg["push"]["text"].format(time=clock, day=f"{local:%a} {local.day} {local:%b}")


def push_decide(run_id: str, slot: Slot, repo: Path, git: commit.Git, cfg: dict | None = None,
                now: datetime | None = None, **kw) -> tuple[int, str]:
    cfg = cfg or settings()
    if (repo / "ops" / "PAUSE").exists():          # level 5.1: the kill switch stops every push
        return NOTHING, "NO PUSH: ops/PAUSE exists"
    aid = cfg["push"]["alert_id"]
    path = f"{ALERTS}/{aid}.json"
    held = remote_read(git, cfg["branch"], path)
    if held is not None:
        return NOTHING, f"NO PUSH: {aid} is already {held.get('status', '?')} (run {held.get('run_id', '?')})"
    now = now or datetime.now(timezone.utc)
    line = push_line(slot, now, cfg)
    alert = {"alert_id": aid, "run_id": run_id, "slot": slot.slot_id, "status": "sending",
             "line": line, "sending_utc": cards.utc_text(now)}
    res = _write_and_push(repo, git, cfg["branch"], path, alert, f"Heartbeat: alert {aid} sending ({run_id})", **kw)
    if res.status != "pushed":
        return FAILED, f"NO PUSH: could not commit {path} before sending ({res.log[-1:] or res.status})"
    return CLAIMED, f"PUSH: {line}"


def push_done(run_id: str, slot: Slot, result: str, repo: Path, git: commit.Git,
              cfg: dict | None = None, now: datetime | None = None, **kw) -> tuple[int, str]:
    cfg = cfg or settings()
    aid = cfg["push"]["alert_id"]
    path = f"{ALERTS}/{aid}.json"
    held = remote_read(git, cfg["branch"], path)
    if held is None or held.get("run_id") != run_id or held.get("status") != "sending":
        return REFUSED, f"{aid} is not this run's sending alert; not changed"
    now = now or datetime.now(timezone.utc)
    held.update({"status": result, f"{result}_utc": cards.utc_text(now)})
    res = _write_and_push(repo, git, cfg["branch"], path, held, f"Heartbeat: alert {aid} {result} ({run_id})", **kw)
    if res.status != "pushed":
        return FAILED, f"could not record {aid} as {result}"
    return CLAIMED, f"recorded {aid} as {result}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.heartbeat", description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=Path("."))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sl = sub.add_parser("slot", help="print the slot a run starting now belongs to")
    sl.add_argument("--at", help="UTC time instead of now, YYYY-MM-DDTHH:MM:SSZ")
    cl = sub.add_parser("claim", help="claim the slot with a marker; exit 10 if already claimed")
    cl.add_argument("--run", required=True)
    cl.add_argument("--slot")
    cd = sub.add_parser("cards", help="add this stage's heartbeat cards to out/cards_batch.json")
    cd.add_argument("--run", required=True)
    cd.add_argument("--slot", required=True)
    cd.add_argument("--stage", required=True, choices=("start", "pushed"))
    cd.add_argument("--status", default="ok", choices=("ok", "failed"))
    cd.add_argument("--batch", type=Path)
    for name in ("push-decide", "push-done"):
        p = sub.add_parser(name)
        p.add_argument("--run", required=True)
        p.add_argument("--slot", required=True)
        if name == "push-done":
            p.add_argument("--result", required=True, choices=("sent", "failed"))
    args = ap.parse_args(argv)
    cfg = settings()
    git = commit.make_git(args.repo)
    try:
        if args.cmd == "slot":
            now = cards.parse_utc(args.at, "--at") if args.at else datetime.now(timezone.utc)
            s = slot_for(now, cfg)
            print(json.dumps({"slot": s.slot_id, "scheduled_utc": cards.utc_text(s.scheduled),
                              "next_utc": cards.utc_text(s.next_scheduled), "late_minutes": s.late_minutes}))
            return 0
        if args.cmd == "claim":
            s = slot_for(datetime.now(timezone.utc), cfg)  # keeps how late this run is
            if args.slot and args.slot != s.slot_id:
                s = slot_from_id(args.slot, cfg)
            code, msg = claim(args.run, s, args.repo, git, cfg)
        elif args.cmd == "cards":
            batch_path = args.batch or args.repo / cards.DEFAULT_BATCH
            built = stage_cards(args.run, slot_from_id(args.slot, cfg), args.stage, args.status, cfg=cfg)
            if args.stage == "pushed":
                from bb import dispatch
                w = dispatch.wn3_footer_card(args.slot, datetime.now(timezone.utc), args.repo)
                built = built + ([w] if w else [])
            for c in built:
                batch = cards.add_to_batch(batch_path, c)
            code, msg = 0, f"ok: {len(built)} card(s) added; {len(batch['writes'])} in {batch_path}"
        elif args.cmd == "push-decide":
            code, msg = push_decide(args.run, slot_from_id(args.slot, cfg), args.repo, git, cfg)
        else:
            code, msg = push_done(args.run, slot_from_id(args.slot, cfg), args.result, args.repo, git, cfg)
    except commit.Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return REFUSED
    except (cards.Invalid, OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return FAILED
    print(msg)
    return code


if __name__ == "__main__":
    sys.exit(main())
