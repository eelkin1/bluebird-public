"""bb usage snapshot: save this session's token usage before the run commits (spike S7).

The Stop hook (ops/hooks/usage_meter.py) writes `ops/runs/usage/<session_id>.json` after
each turn ends. A scheduled run is one long turn that commits and pushes before it ends,
so the hook's file is written after the last push and never reaches the repository. The run
therefore calls this as its last step before `bb commit`: it finds the session's transcript
from the SessionStart record (ops/runs/sessions/, written by ops/hooks/session_log.py) and
writes the same record, marked `"source": "snapshot"`. Messages after the snapshot (the
commit step and the final reply) are not counted; S7 measures how much that misses.

    python -m bb.usage snapshot [--session SESSION_ID] [--kind STEP]
    python -m bb.usage week                    this week's use by group (config/usage.yaml)

Every record carries `run`: the run step its session followed (step 3 Q0), read from the routine's prompt
(`ops/run-steps/<step>.md`, the first one named in the session's first message), or `--kind`.

Standard library only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _meter():
    spec = importlib.util.spec_from_file_location("usage_meter", ROOT / "ops" / "hooks" / "usage_meter.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def session_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_SESSION_DIR", ROOT / "ops" / "runs" / "sessions"))


def find_session(session: str | None) -> dict:
    folder = session_dir()
    if session:
        path = folder / f"{session}.json"
    else:
        records = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime) if folder.is_dir() else []
        if not records:
            raise FileNotFoundError(f"no SessionStart record in {folder}")
        path = records[-1]
    return json.loads(path.read_text())


STEP = re.compile(r"ops/run-steps/([a-z0-9][a-z0-9._-]*)\.md")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def run_step(transcript: str | os.PathLike | None, max_lines: int = 40) -> str | None:
    """The run step a session followed: the first ops/run-steps/<step>.md named in its first user message."""
    if not transcript:
        return None
    try:
        with open(transcript, encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i >= max_lines:
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") != "user":
                    continue
                m = STEP.search(_text((d.get("message") or {}).get("content")))
                return m.group(1) if m else None
    except OSError:
        return None
    return None


def snapshot(session: str | None = None, kind: str | None = None) -> dict:
    meter = _meter()
    start = find_session(session)
    record = meter.measure({"session_id": start.get("session_id"), "transcript_path": start.get("transcript_path")})
    record["source"] = "snapshot"
    record["run"] = kind or run_step(start.get("transcript_path")) or "other"
    folder = meter.usage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{record['session_id']}.json"
    out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    record["_path"] = str(out)
    return record


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.usage", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sn = sub.add_parser("snapshot", help="save this session's usage now")
    sn.add_argument("--session")
    sn.add_argument("--kind")
    sub.add_parser("week", help="this week's use by group")
    args = ap.parse_args(argv)
    if args.cmd == "week":
        from datetime import datetime, timezone
        from bb import budget
        print(json.dumps(budget.week_by_group(datetime.now(timezone.utc)), indent=1))
        return 0
    try:
        rec = snapshot(args.session, args.kind)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if rec.get("error"):
        print(f"error: {rec['error']} ({rec['_path']})", file=sys.stderr)
        return 1
    t = rec["totals"]
    print(f"ok: {rec['_path']}: input {t['input_tokens']}, output {t['output_tokens']}, "
          f"cache write {t['cache_creation_input_tokens']}, cache read {t['cache_read_input_tokens']}, "
          f"{rec['transcripts']} transcript(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
