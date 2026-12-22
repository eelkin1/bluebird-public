"""Dispatcher slots: claim a slot once, and write the footer's heartbeat cards (level 2.6).

Reuses the heartbeat's slot and claim logic (bb.heartbeat) with a slot from
`config/dispatch.yaml`. Markers go to main (`ops/runs/slots/<slot>.json`); R12 showed scheduled
runs can push there. The afternoon run writes `now/heartbeat/start` and `now/heartbeat/pushed`
(the footer: "Desk last ran 4:24 pm ✓"), stale at the next slot of any dispatcher plus grace.
The day strip stays the morning slot's (`ops/heartbeat/hb-<date>`).

    python -m bb.dispatch slot --name afternoon [--at UTC]
    python -m bb.dispatch claim --name afternoon --run RUN [--slot SLOT]
    python -m bb.dispatch next --name afternoon --run RUN [...]   # the driver (bb/dispatchnext.py)
    python -m bb.dispatch rehearse [--only ID ...]   # its offline rehearsal (bb/rehearse_afternoon.py)
    python -m bb.dispatch cards --name afternoon --run RUN --slot SLOT --stage start|pushed
                                [--status ok|failed] [--batch out/cards_batch.json]

Exit codes as bb.heartbeat: 0 done, 10 already claimed, 2 refused, 3 could not push the claim.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, commit, config, heartbeat


def settings() -> dict:
    return config.load("dispatch")


def slot_cfg(name: str, cfg: dict | None = None) -> dict:
    cfg = cfg or settings()
    if name not in cfg["slots"]:
        raise ValueError(f"unknown dispatcher slot {name!r}")
    return cfg["slots"][name]


def next_footer_slot(now: datetime, cfg: dict | None = None) -> datetime:
    """The next scheduled start of any dispatcher after `now` (UTC), in local wall time."""
    cfg = cfg or settings()
    tz = ZoneInfo(next(iter(cfg["slots"].values()))["slot"]["tz"])
    local = now.astimezone(tz)
    times = sorted(time(*(int(x) for x in t.split(":"))) for t in cfg["footer_slots_local"])
    for add in range(3):
        day = local.date() + timedelta(days=add)
        for t in times:
            cand = datetime.combine(day, t, tzinfo=tz).astimezone(timezone.utc)
            if cand > now:
                return cand
    raise ValueError("no next slot")


def footer_cards(run_id: str, slot_id: str, stage: str, status: str, now: datetime,
                 cfg: dict | None = None, version: str | None = None) -> list[dict]:
    cfg = cfg or settings()
    stale = next_footer_slot(now, cfg) + timedelta(minutes=cfg["footer_grace_minutes"])
    minutes = int((stale - now).total_seconds() // 60) + 1
    return [cards.heartbeat_card(run_id, slot_id, stage, status, now=now, stale_minutes=minutes, version=version)]


def wn3_footer_card(slot_id: str, now: datetime, repo: Path | None = None, loader=None) -> dict | None:
    """The footer's WN3 heartbeat (Product Document section 22) from the wn3-cache status: the
    newest run with a station product. Stale when the next main cycle is due and missing:
    init + 6 h + arrival + late allowance. None if the cache can't be read (the old card then
    goes amber, then red, on its own). Never raises: the footer must not fail on WN3."""
    try:
        if config.load("wn3").get("purged"):
            return None
        if loader is None:
            from bb import wn3cache
            loader = wn3cache.load
        cache = loader(repo)
        if not cache.status:
            return None
        c = config.load("wn3")["cycles"]
        init = cache.status["init"]
        due = init + timedelta(hours=6, seconds=int(c["arrival_after_init_s"]["main"]) + int(c["late_after_s"]))
        minutes = max(1, int((due - now).total_seconds() // 60) + 1)
        return cards.wn3_card(cards.utc_text(init), slot_id, "ok", now=now, stale_minutes=minutes)
    except Exception:  # noqa: BLE001 - any failure means "no fresh WN3 card"
        return None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "next":   # level 4.1: the afternoon run's driver
        from bb import dispatchnext
        return dispatchnext.main(argv[1:])
    if argv and argv[0] == "rehearse":   # level 4.1: the afternoon run's offline rehearsal
        from bb import rehearse_afternoon
        return rehearse_afternoon.main(argv[1:])
    ap = argparse.ArgumentParser(prog="python -m bb.dispatch", description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=Path("."))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sl = sub.add_parser("slot")
    sl.add_argument("--name", required=True)
    sl.add_argument("--at")
    cl = sub.add_parser("claim")
    cl.add_argument("--name", required=True)
    cl.add_argument("--run", required=True)
    cl.add_argument("--slot")
    cd = sub.add_parser("cards")
    cd.add_argument("--name", required=True)
    cd.add_argument("--run", required=True)
    cd.add_argument("--slot", required=True)
    cd.add_argument("--stage", required=True, choices=("start", "pushed"))
    cd.add_argument("--status", default="ok", choices=("ok", "failed"))
    cd.add_argument("--batch", type=Path)
    a = ap.parse_args(argv)
    try:
        scfg = slot_cfg(a.name)
        if a.cmd == "slot":
            now = cards.parse_utc(a.at, "--at") if a.at else datetime.now(timezone.utc)
            s = heartbeat.slot_for(now, scfg)
            print(json.dumps({"slot": s.slot_id, "scheduled_utc": cards.utc_text(s.scheduled),
                              "late_minutes": s.late_minutes}))
            return 0
        if a.cmd == "claim":
            s = heartbeat.slot_for(datetime.now(timezone.utc), scfg)
            if a.slot and a.slot != s.slot_id:
                s = heartbeat.slot_from_id(a.slot, scfg)
            code, msg = heartbeat.claim(a.run, s, a.repo, commit.make_git(a.repo), scfg)
        else:
            heartbeat.slot_from_id(a.slot, scfg)  # validates the id
            batch_path = a.batch or a.repo / cards.DEFAULT_BATCH
            now = datetime.now(timezone.utc)
            out = footer_cards(a.run, a.slot, a.stage, a.status, now)
            w = wn3_footer_card(a.slot, now, a.repo) if a.stage == "pushed" else None
            for c in out + ([w] if w else []):
                batch = cards.add_to_batch(batch_path, c)
            code, msg = 0, f"ok: footer card added; {len(batch['writes'])} in {batch_path}"
    except commit.Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return heartbeat.REFUSED
    except (cards.Invalid, OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return heartbeat.FAILED
    print(msg)
    return code


if __name__ == "__main__":
    sys.exit(main())
