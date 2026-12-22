"""Level R1 segment 0 spike: can a request from the app (or a Claude chat) start the desk task?

The test page, or a Claude chat, starts the `bluebird-desk` scheduled task through the Claude Code
Remote connector's fire_trigger with one line of text:

    spike:<id>;sent:<YYYY-MM-DDTHH:MM:SSZ>;door:<app|chat>

The task's run step (`ops/run-steps/desk-request.md`) calls

    python -m bb.deskspike --text TEXT --run RUN"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT_RE = re.compile(r"spike:([A-Za-z0-9_-]{4,40});sent:(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ);door:(app|chat)")
MARKER = "/var/tmp/bluebird-session-start.json"
MAX_MARKER_AGE_S = 3600


def parse(text: str) -> dict | None:
    m = TEXT_RE.search(text or "")
    if not m:
        return None
    return {"spike": m.group(1), "sent_utc": m.group(2), "door": m.group(3)}


def hook_state(marker: Path, now: datetime) -> dict:
    """Did this session's SessionStart hook run? (Fresh marker = yes.)"""
    try:
        data = json.loads(marker.read_text())
        fin = datetime.strptime(data["finished_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return {"hook_ran": False, "uv_sync": None}
    age = (now - fin).total_seconds()
    return {"hook_ran": 0 <= age <= MAX_MARKER_AGE_S, "uv_sync": data.get("uv_sync"), "hook_age_s": round(age)}


def record(text: str, run: str, now: datetime, marker: Path, root: Path = ROOT) -> dict:
    req = parse(text)
    rec = {"schema": "deskspike.v1", "run": run, "started_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if req is None:
        rec.update({"ok": False, "why": "no spike line in the fire text"})
    else:
        sent = datetime.strptime(req["sent_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        rec.update(req)
        rec["latency_s"] = round((now - sent).total_seconds())
        rec.update(hook_state(marker, now))
        rec["role"] = os.environ.get("BLUEBIRD_ROLE")
        rec["ok"] = bool(rec["hook_ran"])
    out = root / "ops" / "runs" / "spikes" / "r1" / f"{run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    rec["path"] = str(out.relative_to(root))
    if req is None:
        rec["push"] = "Bluebird test: the desk started but found no test line."
    else:
        settings = "settings loaded" if rec["hook_ran"] else "settings NOT loaded"
        rec["push"] = (f"Bluebird test ({req['door']}): the desk got it {rec['latency_s']} s after you sent it; "
                       f"{settings}.")
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.deskspike")
    ap.add_argument("--text", required=True)
    ap.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,60}", a.run):
        print(json.dumps({"ok": False, "why": "bad run id"}))
        return 2
    rec = record(a.text, a.run, datetime.now(timezone.utc), Path(MARKER))
    print(json.dumps({"ok": rec["ok"], "path": rec["path"], "status": "proactive",
                      "message": f"<routine_summary>{rec['push']}</routine_summary>", "push": rec["push"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
