#!/usr/bin/env python3
"""Bluebird memo capture (SubagentStop hook, and PreToolUse on SubagentHandback).

Product Document section 6 and Agent Manual overview: a SubagentStop hook saves each seat's
memo verbatim, so the Chief never retypes one. This first version (level 1.4, spike S4) saves
the seat's final message exactly as written to a run-unique file:

    ops/runs/memos/<session_id>/<agent_type>-<agent_id>.txt

plus one index line in ops/runs/memos/<session_id>/index.jsonl (seat, agent id, sha256, bytes).
Routing into cases/<id>/runs/<run_id>/memos/r<round>/<seat>.json and schema validation come
with the case level (2.x).

In this runtime a seat returns its report through the SubagentHandback tool (spike S4 run 1),
so the hook also runs as PreToolUse on that tool and saves the hand-back text to
`<seat>-<agent_id>.handback.txt` (the longest string in the tool input, field named in the
index). SubagentStop can fire on several stop attempts; each rewrites the `.txt` file and adds
an index line, so the last one stands.

The final message comes from the hook input's `last_assistant_message` when present, else from
the last assistant entry of `agent_transcript_path`. Standard library only.

**Routing into the case (level 3.1).** After the session copy is saved, the memo is routed to
the one case that is waiting for this seat: a case whose `lock.json` is live, whose phase is
`r1_open` (round 1), `challenge` (the challenge seats' memos) or `r2` (round 2), and which has
this seat's brief under the lock holder's `runs/<run_id>/briefs/`. In that run folder:

    memos/r<n>/<seat>.txt        the hand-back text, byte for byte: the memo of record
    memos/r<n>/<seat>.json       the memo object, when it passes bb.memo (with question.json)
    memos/r<n>/<seat>.check.json the check result and attempt count
    (challenge/<seat>.* for the challenge phase)

An accepted memo may still carry typed numbers (they are returned on the first hand-back only, rules
v3): `check.json` lists them as `unverified_figures`, and the Chief's decide step shows them as
figures no code stands behind.

Standard library only: the runtime runs this hook with the bare system python3 (no packages).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


FROZEN_PREFIX = "kville-v1-"   # the night desk's frozen seats (bb/kvsnapshot.py): memos filed under the seat's name


def seat_name(agent: object) -> object:
    return agent[len(FROZEN_PREFIX):] if isinstance(agent, str) and agent.startswith(FROZEN_PREFIX) else agent


def cases_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_CASES_DIR", ROOT / "cases"))


ROUTE_PHASES = {"r1_open": ("memos/r1", 1), "challenge": ("challenge", 1), "r2": ("memos/r2", 2)}


def _live(lock: dict) -> bool:
    try:
        exp = datetime.fromisoformat(str(lock["expires_utc"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return False
    return exp > datetime.now(timezone.utc)


def find_route(seat: str) -> tuple[Path, Path, int] | None:
    """(case folder, output folder, expected round) for the one case waiting on this seat."""
    hits = []
    root = cases_dir()
    if not root.is_dir() or not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", seat):
        return None
    for case in sorted(root.iterdir()):
        try:
            phase = json.loads((case / "phase.json").read_text()).get("phase")
            lock = json.loads((case / "lock.json").read_text())
        except (OSError, ValueError, AttributeError):
            continue
        if phase not in ROUTE_PHASES or not isinstance(lock, dict) or not _live(lock):
            continue
        run = safe_id(lock.get("run_id"))
        run_dir = case / "runs" / run
        if run == "unknown" or not (run_dir / "briefs" / f"{seat}.md").is_file():
            continue
        sub, rnd = ROUTE_PHASES[phase]
        hits.append((case, run_dir / sub, rnd))
    return hits[0] if len(hits) == 1 else None


def route(seat: str, text: str, source: str) -> str | None:
    """Save into the case; return a re-ask message when the memo must be fixed, else None."""
    if not text.strip():
        return None
    found = find_route(seat)
    if found is None:
        return None
    case, out, rnd = found
    if seat == SCOUT:
        return route_scout(out.parent.parent, text, source)
    check_path = out / f"{seat}.check.json"
    try:
        prev = json.loads(check_path.read_text())
    except (OSError, ValueError):
        prev = {}
    if prev.get("ok") or prev.get("null"):
        return None  # accepted or nulled already: the record stands
    attempt = int(prev.get("attempts", 0)) + 1
    sys.path.insert(0, str(ROOT))
    from bb import memo as bbmemo

    try:
        question = json.loads((case / "question.json").read_text())
    except (OSError, ValueError):
        question = None
    try:
        obj = bbmemo.extract(text)
        # Typed numbers refuse the first hand-back only (level BQ): the seat gets its slips back.
        errs = bbmemo.check(obj, question=question, numbers=attempt < 2)
        if not errs and obj.get("round") != rnd:
            errs = [f"$.round: this case expects round {rnd}"]
        if not errs and obj.get("seat") != seat:
            errs = [f"$.seat: you are {seat}"]
    except bbmemo.NoMemo as e:
        obj, errs = None, [str(e)]
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{seat}.txt").write_bytes(text.encode("utf-8"))
    result = {"seat": seat, "round": rnd, "attempts": attempt, "source": source,
              "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
              "ok": not errs, "errors": errs, "null": bool(errs) and attempt >= 2}
    if not errs:
        left = list(dict.fromkeys(bbmemo.typed_numbers(obj)))
        if left:
            result["unverified_figures"] = left[:20]
    if not errs:
        (out / f"{seat}.json").write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")
    check_path.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    if errs and attempt < 2:
        return ("Your memo did not pass the check (one re-ask). Fix these and hand back the "
                "corrected memo JSON only:\n- " + "\n- ".join(errs[:12]))
    return None


SCOUT = "scout"
FENCE = re.compile(r"```(?:ya?ml)?[ \t]*\n.*?```", re.S)


def route_scout(run_dir: Path, text: str, source: str) -> str | None:
    """The Scout hands back one fenced YAML list, not a memo (level 4.4b). Save it as
    `runs/<run>/scout/reply.txt`; `bb scout-ingest` validates it (this hook has no YAML parser).
    One re-ask when the reply is not exactly one fenced block."""
    d = run_dir / "scout"
    d.mkdir(parents=True, exist_ok=True)
    check_path = d / "check.json"
    try:
        prev = json.loads(check_path.read_text())
    except (OSError, ValueError):
        prev = {}
    if prev.get("ok") or prev.get("null"):
        return None
    attempt = int(prev.get("attempts", 0)) + 1
    ok = len(FENCE.findall(text)) == 1
    (d / "reply.txt").write_bytes(text.encode("utf-8"))
    check_path.write_text(json.dumps({"seat": SCOUT, "attempts": attempt, "source": source, "ok": ok,
                                      "null": not ok and attempt >= 2,
                                      "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()},
                                     indent=1, sort_keys=True) + "\n")
    if not ok and attempt < 2:
        return ("Hand back exactly one fenced YAML block (```yaml ... ```), a list of items as your "
                "instructions describe, and nothing else.")
    return None


def memo_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_MEMO_DIR", ROOT / "ops" / "runs" / "memos"))


def safe_id(value: object) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) else "unknown"


def text_of(message: object) -> str | None:
    """Text of an assistant message: a string, or the joined text blocks of a content list."""
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        message = message.get("content")
        if isinstance(message, str):
            return message
    if isinstance(message, list):
        parts = [b.get("text", "") for b in message if isinstance(b, dict) and b.get("type") == "text"]
        return "".join(parts) if parts else None
    return None


def last_from_transcript(path: object) -> str | None:
    if not isinstance(path, str) or not path:
        return None
    last = None
    with open(Path(path).expanduser(), encoding="utf-8") as fh:
        for raw in fh:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("type") != "assistant":
                continue
            text = text_of(entry.get("message"))
            if text:
                last = text
    return last


def capture(data: dict) -> Path | None:
    seat = seat_name(data.get("agent_type"))
    if not isinstance(seat, str) or not seat:
        return None  # not a subagent stop we can name
    memo = data.get("last_assistant_message")
    source = "last_assistant_message"
    if not isinstance(memo, str):
        memo = text_of(memo)
    if memo is None:
        memo = last_from_transcript(data.get("agent_transcript_path"))
        source = "agent_transcript_path"
    if memo is None:
        memo, source = "", "none"
    folder = memo_dir() / safe_id(data.get("session_id"))
    folder.mkdir(parents=True, exist_ok=True)
    agent_id = safe_id(data.get("agent_id"))
    path = folder / f"{safe_id(seat)}-{agent_id}.txt"
    raw = memo.encode("utf-8")
    path.write_bytes(raw)
    line = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "seat": seat,
        "agent_id": agent_id,
        "file": path.name,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "source": source,
    }
    with open(folder / "index.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, sort_keys=True) + "\n")
    return path


def longest_string(value: object, path: str = "") -> tuple[str, str] | None:
    best = None
    if isinstance(value, str):
        return (path or "value", value)
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in items:
        found = longest_string(item, f"{path}.{key}" if path else str(key))
        if found and (best is None or len(found[1]) > len(best[1])):
            best = found
    return best


def capture_handback(data: dict) -> Path | None:
    seat = seat_name(data.get("agent_type"))
    if not isinstance(seat, str) or not seat or data.get("tool_name") != "SubagentHandback":
        return None
    found = longest_string(data.get("tool_input"))
    field, memo = found if found else ("none", "")
    folder = memo_dir() / safe_id(data.get("session_id"))
    folder.mkdir(parents=True, exist_ok=True)
    agent_id = safe_id(data.get("agent_id"))
    path = folder / f"{safe_id(seat)}-{agent_id}.handback.txt"
    raw = memo.encode("utf-8")
    path.write_bytes(raw)
    line = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "seat": seat,
            "agent_id": agent_id, "file": path.name, "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(), "source": f"handback:{field}"}
    with open(folder / "index.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, sort_keys=True) + "\n")
    return path


def error_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_HOOK_ERROR_DIR", ROOT / "ops" / "runs" / "hook-errors"))


def log_error(raw: str) -> None:
    """"""
    try:
        now = datetime.now(timezone.utc)
        folder = error_dir()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        head = {k: data.get(k) for k in ("session_id", "agent_type", "agent_id", "hook_event_name", "tool_name")} \
            if isinstance(data, dict) else {}
        body = (f"hook: memo_capture\nutc: {now.strftime('%Y-%m-%dT%H:%M:%SZ')}\npython: {sys.executable} "
                f"{sys.version.split()[0]}\ninput: {json.dumps(head, sort_keys=True)}\n\n"
                + traceback.format_exc())
        (folder / f"h{now.strftime('%Y%m%dT%H%M%SZ')}-{os.getpid()}.txt").write_text(body, encoding="utf-8")
    except Exception:
        pass


def main() -> int:
    raw = ""
    try:
        raw = sys.stdin.read()
        data = json.loads(raw)
        if not isinstance(data, dict):
            return 0
        if data.get("tool_name") == "SubagentHandback":
            path = capture_handback(data)
            source = "handback"
        else:
            path = capture(data)
            source = "subagent_stop"
        if path is None:
            return 0
        reask = route(str(seat_name(data.get("agent_type"))), path.read_text(encoding="utf-8"), source)
    except Exception:
        log_error(raw)
        return 0
    if reask:
        print(reask, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
