#!/usr/bin/env python3
"""Bluebird audit log (PostToolUse hook; also called by seat_policy.py for denials).

Product Document section 24, "Other rules": a PostToolUse audit log records the time, agent
type, tool and decision. One JSON line per tool call goes to a run-unique file,
`ops/runs/audit/<session_id>.jsonl` (`*.jsonl` merges by union). Tool inputs and results are
not logged: they can hold calendar or email text, and the transcript already keeps them. One
exception (level 3.4 segment 17, JC-79): a call the hook DENIES to a seat records its shape, the
path and pattern of a Read/Grep/Glob or the first words of a Bash command, cut to 160 characters,
so a refused seat call can be diagnosed. Seats cannot reach calendar or email text. A call of the app's own tools
that seat_policy.py let through adds a line "checked" with the names of its fields, never their values.

The log never blocks anything: every error is swallowed and the hook exits 0.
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


def audit_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_AUDIT_DIR", ROOT / "ops" / "runs" / "audit"))


def safe_id(value: object) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) else "unknown"


def record(data: object, decision: str, reason: str | None = None) -> dict:
    d = data if isinstance(data, dict) else {}
    tool = d.get("tool_name")
    line = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "session_id": safe_id(d.get("session_id")),
        "agent_type": d.get("agent_type") if isinstance(d.get("agent_type"), str) else None,
        "agent_id": safe_id(d.get("agent_id")) if d.get("agent_id") else None,
        "tool": tool if isinstance(tool, str) else None,
        "decision": decision,
    }
    if reason:
        line["reason"] = reason[:300]
    if decision == "checked":
        line["fields"] = field_names(d.get("tool_input"))
    if decision == "denied" and line["tool"] == "Bash" and os.environ.get("BLUEBIRD_ROLE") == "context":
        line["program"] = context_program(d.get("tool_input"))
    if decision == "denied" and line["agent_type"]:
        shape = input_shape(line["tool"], d.get("tool_input"))
        if shape:
            line["input"] = shape
    return line


def field_names(tool_input: object) -> list[str]:
    """Names only: the call's own fields, and `files[].x` for the fields of its first file entries."""
    if not isinstance(tool_input, dict):
        return []
    names = {str(k) for k in tool_input}
    files = tool_input.get("files")
    for f in files[:50] if isinstance(files, list) else []:
        names |= {f"files[].{k}" for k in f} if isinstance(f, dict) else set()
    return sorted(n for n in names if re.fullmatch(r"[A-Za-z_\[\].]{1,40}", n))[:30]


CONTEXT_PROGRAMS = ("cd", "git", "ls", "cat", "uv", "python", "python3", "date", "env", "printenv", "echo", "curl")


def context_program(tool_input: object) -> str:
    """"""
    cmd = tool_input.get("command") if isinstance(tool_input, dict) else None
    words = cmd.split() if isinstance(cmd, str) else []
    first = words[0].rsplit("/", 1)[-1] if words else ""
    return first if first in CONTEXT_PROGRAMS else "other"


def input_shape(tool: object, tool_input: object) -> dict | None:
    """Paths and patterns of a denied seat call (never file contents or results)."""
    if not isinstance(tool_input, dict):
        return None
    cut = lambda v: v[:160] if isinstance(v, str) else None
    if tool == "Bash":
        words = cut(tool_input.get("command"))
        return {"command": " ".join(words.split()[:8])} if words else None
    keys = {"Read": ("file_path",), "Grep": ("path", "pattern", "glob"), "Glob": ("path", "pattern")}.get(tool)
    if not keys:
        return None
    out = {k: cut(tool_input.get(k)) for k in keys if cut(tool_input.get(k)) is not None}
    return out or None


def append(data: object, decision: str, reason: str | None = None) -> None:
    """Append one audit line. Never raises."""
    try:
        line = record(data, decision, reason)
        folder = audit_dir()
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / f"{line['session_id']}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, sort_keys=True) + "\n")
    except Exception:
        pass


def post_tool_decision(data: object) -> str:
    """PostToolUse fires after a call that ran; mark calls whose result is an error."""
    resp = data.get("tool_response") if isinstance(data, dict) else None
    if isinstance(resp, str) and resp.lower().startswith(("error", "<tool_use_error>")):
        return "ran_error"
    if isinstance(resp, dict) and (resp.get("is_error") or resp.get("isError")):
        return "ran_error"
    return "ran"


def main() -> int:
    try:
        data = json.loads(sys.stdin.read())
    except Exception:
        data = None
    append(data, post_tool_decision(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
