"""Layout (records go to run-unique paths; *.jsonl merges by union):

Every record has a stable `id` made from its source, so writing the same thing twice (a retried run, a
re-run backfill) adds nothing. Text is kept verbatim, capped at TEXT_CAP characters.

    python -m bb.memory add-said --run RUN --door app|chat|ask|plan|tap|build --text TEXT [--at UTC]
                                 [--kind K] [--ref key=value ...] [--source KEY]
    python -m bb.memory add-event --run RUN --kind K --text TEXT [--at UTC] [--ref key=value ...] [--source KEY]
    python -m bb.memory backfill --run RUN           from cases, plans, alerts and scored outcomes
    python -m bb.memory search QUERY [--since YYYY-MM-DD] [--door D] [--kind K] [--limit N]
    python -m bb.memory fact-set --run RUN --group G --kind K --text TEXT --source S [--fact ID]
    python -m bb.memory fact-forget --run RUN --fact ID [--source S]
    python -m bb.memory fact-undo --run RUN --change CHANGE_ID [--source S]
    python -m bb.memory facts                        the active facts, as JSON

`search` prints matching lines, newest first, within a size cap: an agent asks for what it needs instead of
loading history. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

ROOT = Path(__file__).resolve().parents[1]
TEXT_CAP = 4000
SEARCH_CHAR_CAP = 6000  # about 1,500 tokens: the most a search hands an agent
DOORS = ("app", "chat", "ask", "plan", "tap", "build")
RUN_RE = re.compile(r"[A-Za-z0-9_-]{4,60}")
UTC_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
REF_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,23}")
STOP = {"the", "a", "an", "of", "to", "in", "on", "at", "for", "and", "or", "is", "it", "my", "i", "me", "what",
        "did", "do", "about", "say", "said", "owner", "he", "his", "was", "be", "with", "this", "that"}


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mem_root(root: Path | None = None) -> Path:
    return (root or ROOT) / "memory"


def make_id(prefix: str, source: str) -> str:
    return prefix + "-" + hashlib.sha256(source.encode()).hexdigest()[:16]


def _clean_refs(refs: dict | None) -> dict:
    out = {}
    for k, v in (refs or {}).items():
        if isinstance(k, str) and REF_KEY_RE.fullmatch(k) and isinstance(v, (str, int, float)) and str(v):
            out[k] = str(v)[:120]
    return out


def _check(run: str, at: str) -> None:
    if not RUN_RE.fullmatch(run or ""):
        raise ValueError(f"bad run id: {run!r}")
    if not UTC_RE.fullmatch(at or ""):
        raise ValueError(f"bad UTC time: {at!r}")


def iter_records(layer: str, root: Path | None = None) -> Iterator[dict]:
    base = mem_root(root) / layer
    if not base.is_dir():
        return
    for path in sorted(base.glob("*/*.jsonl")):
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("id"):
                yield rec


def known_ids(layer: str, root: Path | None = None) -> set[str]:
    return {r["id"] for r in iter_records(layer, root)}


def _append(layer: str, rec: dict, run: str, root: Path | None, seen: set[str] | None) -> bool:
    ids = seen if seen is not None else known_ids(layer, root)
    if rec["id"] in ids:
        return False
    path = mem_root(root) / layer / rec["at_utc"][:7] / f"{run}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    ids.add(rec["id"])
    return True


def add_said(run: str, door: str, text: str, at: str | None = None, kind: str = "message",
             refs: dict | None = None, source: str | None = None, root: Path | None = None,
             seen: set[str] | None = None) -> dict:
    """"""
    at = at or now_utc()
    _check(run, at)
    if door not in DOORS:
        raise ValueError(f"unknown door: {door!r}")
    text = (text or "").strip()[:TEXT_CAP]
    if not text:
        raise ValueError("empty text")
    rec = {"schema": "said.v1", "id": make_id("s", source or f"{door}|{at}|{text}"), "at_utc": at, "door": door,
           "kind": kind, "text": text, "refs": _clean_refs(refs), "run": run}
    rec["added"] = _append("said", {k: v for k, v in rec.items() if k != "added"}, run, root, seen)
    return rec


def add_event(run: str, kind: str, text: str, at: str | None = None, refs: dict | None = None,
              source: str | None = None, root: Path | None = None, seen: set[str] | None = None) -> dict:
    """Record something Bluebird did."""
    at = at or now_utc()
    _check(run, at)
    text = (text or "").strip()[:TEXT_CAP]
    if not text or not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", kind or ""):
        raise ValueError("an event needs a kind and text")
    rec = {"schema": "event.v1", "id": make_id("e", source or f"{kind}|{at}|{text}"), "at_utc": at, "kind": kind,
           "text": text, "refs": _clean_refs(refs), "run": run}
    rec["added"] = _append("events", {k: v for k, v in rec.items() if k != "added"}, run, root, seen)
    return rec


# ---------------------------------------------------------------- backfill from records that already exist

def _load(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _lines(paths: Iterable[Path]) -> Iterator[dict]:
    for p in paths:
        try:
            text = p.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield d


def backfill(run: str, root: Path | None = None, now: datetime | None = None) -> dict:
    """Seed the Record from cases, plans, alerts and scored outcomes. Idempotent."""
    from bb import sweep
    root = root or ROOT
    given_up = sweep._utc((now or datetime.now(timezone.utc)) - timedelta(hours=int(sweep.settings()["window_hours"])))
    said_seen, ev_seen = known_ids("said", root), known_ids("events", root)
    n = {"said": 0, "events": 0}

    def said(**kw):
        if add_said(run, root=root, seen=said_seen, **kw)["added"]:
            n["said"] += 1

    def event(**kw):
        if add_event(run, root=root, seen=ev_seen, **kw)["added"]:
            n["events"] += 1

    for q in sorted((root / "cases").glob("*/question.json")):
        if q.parent.name.startswith("chat-"):       # a chat question's saved forecast: the request is already on record
            continue
        d = _load(q)
        if not d or not d.get("question") or not UTC_RE.fullmatch(str(d.get("asked_utc", ""))):
            continue
        case = d.get("case") or q.parent.name
        said(door="ask", text=d["question"], at=d["asked_utc"], kind="question", refs={"case": case},
             source=f"case|{case}|question")
        ph = _load(q.parent / "phase.json") or {}
        for h in ph.get("history") or []:
            if h.get("phase") == "published" and UTC_RE.fullmatch(str(h.get("at_utc", ""))):
                event(kind="briefing", text=f"Briefing published: {d['question']}", at=h["at_utc"],
                      refs={"case": case, "run": h.get("run_id", "")},
                      source=f"case|{case}|published|{h.get('run_id')}")
        fb = _load(q.parent / "fallback.json") or {}
        if UTC_RE.fullmatch(str(fb.get("at_utc", ""))):   # level R1 seg 7: code answered after the team didn't finish
            event(kind="briefing_fallback", text=f"Team didn't finish; code's answer published: {d['question']}",
                  at=fb["at_utc"], refs={"case": case}, source=f"case|{case}|fallback")
        if ph.get("phase") not in (None, "published") and not fb and not d.get("night_desk") \
                and str(ph.get("updated_utc") or d["asked_utc"]) < given_up:
            event(kind="case_stuck",
                  text=f"No finished briefing on record (case stopped at {ph.get('phase')}): {d['question']}",
                  at=ph.get("updated_utc") or d["asked_utc"], refs={"case": case},
                  source=f"case|{case}|stuck|{ph.get('phase')}")

    plans: dict[str, dict] = {}
    for d in _lines([root / "plans" / "registry.jsonl"]):
        if d.get("id") and d.get("status", "active") == "active":
            plans.setdefault(d["id"], d)
    for pid, d in plans.items():
        at = d.get("first_seen_utc")
        if not UTC_RE.fullmatch(str(at or "")):
            continue
        where = (d.get("place") or {}).get("name") or d.get("name") or pid
        src = ",".join(d.get("sources") or [])
        event(kind="plan_added", text=f"Plan saved ({d.get('type')}, from {src or 'unknown'}): {where}, "
              f"{d.get('start', '?')} to {d.get('end', '?')}", at=at, refs={"plan": pid},
              source=f"plan|{pid}|added")

    for a in sorted((root / "alerts").glob("*.json")):
        d = _load(a)
        if not d or not d.get("line"):
            continue
        at = d.get("sent_utc") or d.get("sending_utc")
        if not UTC_RE.fullmatch(str(at or "")):
            continue
        event(kind="push", text=f"Push ({d.get('kind')}, {d.get('status')}): {d['line']}", at=at,
              refs={"alert": d.get("alert_id", a.stem), "case": d.get("case", "")}, source=f"alert|{a.stem}")

    for d in _lines(sorted((root / "ledger").glob("*/*/*/*.jsonl"))):
        if d.get("kind") != "outcome_event" or not d.get("event"):
            continue
        at = d.get("written_utc") or d.get("window_end_utc")
        if not UTC_RE.fullmatch(str(at or "")):
            continue
        what = "happened" if d.get("hit") else "did not happen"
        event(kind="outcome", text=f"Scored {d['event']}: {what}", at=at, refs={"case": d.get("case", "")},
              source=f"outcome|{d.get('hash') or d['event']}")
    return n


# ---------------------------------------------------------------- search

def _terms(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return [w[:-1] if len(w) > 4 and w.endswith("s") else w for w in words if w not in STOP]


def search(query: str, since: str | None = None, door: str | None = None, kind: str | None = None,
           limit: int = 20, root: Path | None = None) -> list[dict]:
    """Records matching the query, best and newest first. An empty query lists the newest."""
    q = set(_terms(query))
    hits = []
    for layer in ("said", "events"):
        for r in iter_records(layer, root):
            if since and r.get("at_utc", "") < since:
                continue
            if door and r.get("door") != door:
                continue
            if kind and r.get("kind") != kind:
                continue
            words = set(_terms(r.get("text", "") + " " + " ".join(r.get("refs", {}).values())))
            score = len(q & words) if q else 1
            if score:
                hits.append((score, r.get("at_utc", ""), layer, r))
    hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
    return [dict(r, layer=layer) for _, _, layer, r in hits[:max(1, limit)]]


def render(hits: list[dict], cap: int = SEARCH_CHAR_CAP) -> str:
    out, used = [], 0
    for h in hits:
        who = f"Owner ({h.get('door')})" if h["layer"] == "said" else f"Bluebird ({h.get('kind')})"
        line = f"{h.get('at_utc', '')[:16].replace('T', ' ')}Z {who}: {h.get('text', '')}"
        if used + len(line) > cap:
            out.append(f"... {len(hits) - len(out)} more; narrow the search.")
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out) if out else "Nothing found."


# ---------------------------------------------------------------- standing facts (set, forget, undo)

FACT_GROUPS = ("where", "plans", "prefs", "said")
FACT_KINDS = ("pref", "instruction", "lesson", "about")
FACT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
FACT_TEXT_CAP = 400  # a fact is one sentence; the core card carries every active one


def fact_slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())[:6]
    return ("-".join(words) or "fact")[:48] + "-" + hashlib.sha256(text.encode()).hexdigest()[:6]


def _change(run: str, op: str, at: str | None, body: dict, root: Path | None) -> dict:
    at = at or now_utc()
    _check(run, at)
    key = json.dumps([op, at, body], sort_keys=True)
    rec = {"schema": "fact.v1", "id": make_id("c", key), "at_utc": at, "op": op, "run": run, **body}
    _append("facts", rec, run, root, None)
    return rec


def set_fact(run: str, text: str, group: str, kind: str, source: str, fact_id: str | None = None,
             at: str | None = None, root: Path | None = None) -> dict:
    """Add a fact, or replace the one with this fact_id. Returns the change (its id is the Undo handle)."""
    text = " ".join((text or "").split())
    if not text or len(text) > FACT_TEXT_CAP:
        raise ValueError(f"a fact is 1 to {FACT_TEXT_CAP} characters")
    if group not in FACT_GROUPS or kind not in FACT_KINDS:
        raise ValueError(f"group in {FACT_GROUPS}, kind in {FACT_KINDS}")
    fact_id = fact_id or fact_slug(text)
    if not FACT_ID_RE.fullmatch(fact_id) or not (source or "").strip():
        raise ValueError("a fact needs a fact id and a source")
    return _change(run, "set", at, {"fact_id": fact_id, "group": group, "kind": kind, "text": text,
                                    "source": source.strip()[:200]}, root)


def forget_fact(run: str, fact_id: str, source: str = "Owner asked", at: str | None = None,
                root: Path | None = None) -> dict:
    if fact_id not in active_facts(root):
        raise ValueError(f"no active fact {fact_id!r}")
    return _change(run, "forget", at, {"fact_id": fact_id, "source": source[:200]}, root)


def forgotten(fact_id: str, root: Path | None = None) -> bool:
    """"""
    return fact_id not in active_facts(root) and \
        any(c.get("op") == "forget" and c.get("fact_id") == fact_id for c in iter_records("facts", root))


def undo_change(run: str, change_id: str, source: str = "Owner tapped Undo", at: str | None = None,
                root: Path | None = None) -> dict:
    if change_id not in {c["id"] for c in iter_records("facts", root) if c.get("op") in ("set", "forget")}:
        raise ValueError(f"no set or forget change {change_id!r}")
    return _change(run, "undo", at, {"undoes": change_id, "source": source[:200]}, root)


def active_facts(root: Path | None = None) -> dict[str, dict]:
    """Replay the log: {fact_id: {fact_id, group, kind, text, source, since, change_id}}.
    An undone change is dropped from the replay, so undoing a forget brings the fact back and undoing a
    replacement brings back the older text."""
    changes = sorted(iter_records("facts", root), key=lambda c: (c.get("at_utc", ""), c["id"]))
    undone = {c.get("undoes") for c in changes if c.get("op") == "undo"}
    out: dict[str, dict] = {}
    for c in changes:
        if c["id"] in undone:
            continue
        if c.get("op") == "set":
            out[c["fact_id"]] = {"fact_id": c["fact_id"], "group": c["group"], "kind": c["kind"],
                                 "text": c["text"], "source": c["source"], "since": c["at_utc"],
                                 "change_id": c["id"]}
        elif c.get("op") == "forget":
            out.pop(c.get("fact_id"), None)
    return out


def _refs(pairs: list[str] | None) -> dict:
    out = {}
    for p in pairs or []:
        k, _, v = p.partition("=")
        out[k] = v
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.memory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add-said")
    s.add_argument("--run", required=True)
    s.add_argument("--door", required=True, choices=DOORS)
    s.add_argument("--text", required=True)
    s.add_argument("--at")
    s.add_argument("--kind", default="message")
    s.add_argument("--ref", action="append")
    s.add_argument("--source")
    e = sub.add_parser("add-event")
    e.add_argument("--run", required=True)
    e.add_argument("--kind", required=True)
    e.add_argument("--text", required=True)
    e.add_argument("--at")
    e.add_argument("--ref", action="append")
    e.add_argument("--source")
    b = sub.add_parser("backfill")
    b.add_argument("--run", required=True)
    q = sub.add_parser("search")
    q.add_argument("query", nargs="?", default="")
    q.add_argument("--since")
    q.add_argument("--door", choices=DOORS)
    q.add_argument("--kind")
    q.add_argument("--limit", type=int, default=20)
    fs = sub.add_parser("fact-set")
    fs.add_argument("--run", required=True)
    fs.add_argument("--group", required=True, choices=FACT_GROUPS)
    fs.add_argument("--kind", required=True, choices=FACT_KINDS)
    fs.add_argument("--text", required=True)
    fs.add_argument("--source", required=True)
    fs.add_argument("--fact")
    ff = sub.add_parser("fact-forget")
    ff.add_argument("--run", required=True)
    ff.add_argument("--fact", required=True)
    ff.add_argument("--source", default="Owner asked")
    fu = sub.add_parser("fact-undo")
    fu.add_argument("--run", required=True)
    fu.add_argument("--change", required=True)
    fu.add_argument("--source", default="Owner tapped Undo")
    sub.add_parser("facts")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "fact-set":
            r = set_fact(a.run, a.text, a.group, a.kind, a.source, a.fact)
            print(json.dumps({"change_id": r["id"], "fact_id": r["fact_id"]}))
            return 0
        if a.cmd == "fact-forget":
            print(json.dumps({"change_id": forget_fact(a.run, a.fact, a.source)["id"]}))
            return 0
        if a.cmd == "fact-undo":
            print(json.dumps({"change_id": undo_change(a.run, a.change, a.source)["id"]}))
            return 0
        if a.cmd == "facts":
            print(json.dumps(active_facts(), indent=1, ensure_ascii=False))
            return 0
        if a.cmd == "add-said":
            r = add_said(a.run, a.door, a.text, a.at, a.kind, _refs(a.ref), a.source)
            print(json.dumps({"id": r["id"], "added": r["added"]}))
        elif a.cmd == "add-event":
            r = add_event(a.run, a.kind, a.text, a.at, _refs(a.ref), a.source)
            print(json.dumps({"id": r["id"], "added": r["added"]}))
        elif a.cmd == "backfill":
            if not RUN_RE.fullmatch(a.run):
                raise ValueError("bad run id")
            print(json.dumps(backfill(a.run)))
        else:
            print(render(search(a.query, a.since, a.door, a.kind, a.limit)))
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
