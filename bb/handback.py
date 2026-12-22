"""A seat's hand-back text, found by its agent id (level 5.3 segments 9-10, JC-188).

The memo-capture hook (ops/hooks/memo_capture.py) saves every seat's final message under
`ops/runs/memos/<session_id>/<seat>-<agent_id>.txt`, and its SubagentHandback text as
`<seat>-<agent_id>.handback.txt`, whatever the seat. Seats that are not part of a case round (the
Scorekeeper in the morning run, the Standards Editor after render) are read back from there by the
agent id the run passes to code, so no hook routing is needed and the run never retypes a reply.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from bb import config
from bb.memo import NoMemo, extract

ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def memo_dir() -> Path:
    return Path(os.environ.get("BLUEBIRD_MEMO_DIR", config.ROOT / "ops" / "runs" / "memos"))


def text(seat: str, agent_id: str, root: Path | None = None) -> str | None:
    """The newest saved reply of `seat` with `agent_id` (hand-back first, then the final message)."""
    if not ID.fullmatch(seat or "") or not ID.fullmatch(agent_id or ""):
        return None
    d = root or memo_dir()
    if not d.is_dir():
        return None
    for suffix in (".handback.txt", ".txt"):
        hits = sorted(d.glob(f"*/{seat}-{agent_id}{suffix}"), key=lambda p: p.stat().st_mtime)
        for p in reversed(hits):
            t = p.read_text(encoding="utf-8")
            if t.strip():
                return t
    return None


def reply(seat: str, agent_id: str, root: Path | None = None) -> dict | None:
    """The reply's JSON object, or None when there is no reply or no object in it."""
    t = text(seat, agent_id, root)
    if t is None:
        return None
    try:
        return extract(t)
    except (NoMemo, json.JSONDecodeError):
        return None


def reply_with(seat: str, agent_id: str, key: str, root: Path | None = None) -> tuple[dict | None, str | None]:
    """(the reply object carrying `key`, None) or (None, why it couldn't be read). Level 5.3 retest: a reply
    whose JSON is malformed must not be mistaken for an inner object (a lone fix) that happens to parse."""
    t = text(seat, agent_id, root)
    if t is None:
        return None, "no reply was saved"
    try:
        obj = extract(t)
    except NoMemo:
        obj = None
    if isinstance(obj, dict) and key in obj:
        return obj, None
    s = t.strip()
    i = s.find("{")
    try:
        json.loads(s[i:] if i >= 0 else s)
        why = f"the JSON object has no {key!r}"
    except json.JSONDecodeError as e:
        why = f"the JSON doesn't parse ({e.msg} at character {e.pos})"
    return None, why
