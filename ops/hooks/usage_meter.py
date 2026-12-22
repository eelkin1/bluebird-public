#!/usr/bin/env python3
"""Bluebird usage meter (Stop hook).

Product Document section 25, Controls: "A Stop hook sums token usage from each transcript
into ops/runs." Reads the session transcript (`transcript_path` in the hook input) and every
subagent transcript beside it (`<session_id>/subagents/agent-*.jsonl`), counts each API
message once (by message id; a message is written once per content block), and writes the
totals per model to `ops/runs/usage/<session_id>.json`. Stop fires at the end of every turn;
each run rewrites the same run-unique file with the whole-session totals.

Never blocks: errors are written into the record or swallowed, and the hook exits 0.
Spike S7 (level 1.5) checks these numbers against claude.ai/settings/usage.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def usage_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_USAGE_DIR", ROOT / "ops" / "runs" / "usage"))


def safe_id(value: object) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) else "unknown"


def transcript_files(transcript: Path) -> list[Path]:
    files = [transcript] if transcript.is_file() else []
    sub = transcript.with_suffix("") / "subagents"
    if sub.is_dir():
        files += sorted(sub.glob("agent-*.jsonl"))
    return files


def sum_usage(files: list[Path]) -> dict:
    seen: set[str] = set()
    by_model: dict[str, dict] = {}
    bad_lines = 0
    for path in files:
        is_sub = path.parent.name == "subagents"
        with open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    bad_lines += 1
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "assistant":
                    continue
                msg = entry.get("message")
                if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                    continue
                key = msg.get("id") or entry.get("requestId") or entry.get("uuid")
                if key in seen:
                    continue
                seen.add(key)
                model = msg.get("model") if isinstance(msg.get("model"), str) else "unknown"
                row = by_model.setdefault(model, {f: 0 for f in FIELDS} | {"messages": 0, "subagent_messages": 0})
                for f in FIELDS:
                    v = msg["usage"].get(f)
                    if isinstance(v, int) and v >= 0:
                        row[f] += v
                row["messages"] += 1
                if is_sub:
                    row["subagent_messages"] += 1
    totals = {f: sum(r[f] for r in by_model.values()) for f in FIELDS}
    return {"by_model": by_model, "totals": totals, "bad_lines": bad_lines}


def measure(data: object) -> dict:
    d = data if isinstance(data, dict) else {}
    session = safe_id(d.get("session_id"))
    record = {
        "kind": "usage",
        "version": 1,
        "session_id": session,
        "measured_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    tp = d.get("transcript_path")
    if not isinstance(tp, str) or not tp:
        record["error"] = "no transcript_path in hook input"
        return record
    files = transcript_files(Path(tp))
    if not files:
        record["error"] = "transcript not found"
        return record
    record["transcripts"] = len(files)
    record.update(sum_usage(files))
    return record


def main() -> int:
    try:
        data = json.loads(sys.stdin.read())
    except Exception:
        data = None
    try:
        record = measure(data)
        folder = usage_dir()
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f".{record['session_id']}.json.tmp"
        tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        tmp.replace(folder / f"{record['session_id']}.json")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
