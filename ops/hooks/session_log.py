#!/usr/bin/env python3
"""Bluebird session log (SessionStart hook), for spike S4b and run records.

Records how the session started: the hook input's `source`, `model` and `agent_type` (set when
the session runs as a named agent), plus BLUEBIRD_ROLE and the transcript's path (so bb.spikes can count models per message), to ops/runs/sessions/<session_id>.json.
S4b reads it to learn how a scheduled task picks its main agent and model. No prompt text or
environment values beyond those are stored. Never blocks; always exits 0. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEEP = ("source", "model", "agent_type", "permission_mode", "hook_event_name", "transcript_path")


def session_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_SESSION_DIR", ROOT / "ops" / "runs" / "sessions"))


def safe_id(value: object) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) else "unknown"


def record(data: dict) -> dict:
    out = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "session_id": safe_id(data.get("session_id")),
           "role": os.environ.get("BLUEBIRD_ROLE")}
    for key in KEEP:
        value = data.get(key)
        if isinstance(value, dict):  # some versions send model as {"id": ..., "display_name": ...}
            value = value.get("id") or value.get("display_name")
        out[key] = value if isinstance(value, (str, type(None))) else str(value)[:80]
    out["input_keys"] = sorted(k for k in data if isinstance(k, str))[:40]
    return out


def main() -> int:
    try:
        data = json.loads(sys.stdin.read())
        if isinstance(data, dict):
            line = record(data)
            folder = session_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{line['session_id']}.json").write_text(json.dumps(line, indent=1, sort_keys=True) + "\n")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
