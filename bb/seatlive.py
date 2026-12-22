"""    python -m bb.seatlive frame --id REQUEST_ID --run RUN      writes out/question-RUN.json, prints {case, file}
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

KINDS = ("chat", "argue", "cross")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def next_id(case: str, root: Path) -> str:
    base = re.sub(r"-\d+$", "", case)
    taken = {p.name for p in (root / "cases").glob(f"{base}*")}
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def latest_desk_run(case: str, root: Path) -> str | None:
    runs = sorted(p.name for p in (root / "cases" / case / "runs").glob("d*") if (p / "staff.json").is_file())
    return runs[-1] if runs else None


MAX_Q = 500          # schemas/question.json: a seat question is at most 500 characters


def _cut(t: str, n: int) -> str:
    t = " ".join(str(t or "").split())
    return t if len(t) <= n else t[: t.rfind(" ", 0, n - 1)].rstrip(",;:.") + "…"


def pressed_question(seat: str, room: dict, text: str, kind: str, seats: list[str]) -> str:
    """"""
    me = next((s for s in room["seats"] if s["seat"] == seat), None)
    ask = "Pull the freshest data and say whether your view and move still hold, change or fall."
    parts = [f"Owner pressed you: \"{_cut(text, 150)}\""]
    if me:
        for m in me["moves"][:1]:
            parts.append(f"Your move was {m['mechanism']} {m.get('size') or ''} on {m['event']}, "
                         f"{'kept' if m.get('accepted') else 'overruled'}.".replace("  ", " "))
        parts.append(f"You said: \"{_cut(me['memo_summary'], 120)}\"")
    if kind == "argue":
        for s in room["seats"]:
            if s["seat"] in seats and s["seat"] != seat:
                parts.append(f"The {s['name']} argued against you: \"{_cut(s['memo_summary'], 90)}\"")
                break
    if kind == "cross" and room.get("red_team"):
        parts.append(f"The Chief presses the Red Team's verdict: \"{_cut(room['red_team']['verdict'], 90)}\"")
    keep = []                                 # in order of importance; a part that won't fit is left out
    for p in parts:
        if len(" ".join(keep + [p, ask])) <= MAX_Q:
            keep.append(p)
    out = " ".join(keep + [ask])
    return out[:MAX_Q]


def frame(rec: dict, run: str, now: datetime, root: Path | None = None) -> dict:
    """The new case's question.json (not yet saved) and its follows record."""
    from bb import deskroom
    root = root or config.ROOT
    t = rec.get("target") or {}
    case = t.get("case")
    if not case or not (root / "cases" / case / "question.json").is_file():
        raise ValueError(f"no case {case!r} to dig into")
    old_run = t.get("run") if (root / "cases" / case / "runs" / str(t.get("run") or "x")).is_dir() else None
    old_run = old_run or latest_desk_run(case, root)
    if old_run is None:
        raise ValueError(f"case {case} has no desk run to dig into")
    room = deskroom.room(case, old_run, root)
    q = json.loads((root / "cases" / case / "question.json").read_text())
    kind = t.get("kind") if t.get("kind") in KINDS else "chat"
    seats = [s for s in t.get("seats") or [] if s != "chief"] or \
        [s["seat"] for s in room["seats"] if s["role"] == "analyst"]
    ends = [e["window"]["end_utc"] for e in q.get("events", []) if (e.get("window") or {}).get("end_utc")]
    if ends and max(ends) <= _utc(now):
        raise ValueError("every event in that briefing is already over; ask a new question instead")
    new = next_id(case, root)
    sq = {k: v for k, v in (q.get("seat_questions") or {}).items()
          if k not in ("red-team", "wildcard", "scout")}            # bb.desk writes these for the new run
    for s in seats:
        sq[s] = pressed_question(s, room, rec.get("text") or "", kind, seats)
    tier = "standard"                       # a dig is a team run, kept at the lighter tier (JC-R1-5)
    out = {k: v for k, v in q.items()}
    out.update({"case": new, "asked_utc": _utc(now), "question": rec.get("text") or q.get("question"),
                "seat_questions": sq, "tier": tier})
    follows = {"schema": "follows.v1", "case": case, "run": old_run, "request_id": rec.get("id"),
               "seats": seats, "kind": kind, "text": rec.get("text"), "framed_utc": _utc(now), "framed_by": run}
    return {"question": out, "follows": follows}


def write_follows(new_case: str, follows: dict, root: Path | None = None) -> Path:
    root = root or config.ROOT
    p = root / "cases" / new_case / "follows.json"
    p.write_text(json.dumps(follows, indent=1, sort_keys=True) + "\n")
    return p


def follows_of(case: str, root: Path | None = None) -> dict | None:
    p = (root or config.ROOT) / "cases" / case / "follows.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    from bb import requests as bbreq
    ap = argparse.ArgumentParser(prog="python -m bb.seatlive", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("frame")
    f.add_argument("--id", required=True)
    f.add_argument("--run", required=True)
    w = sub.add_parser("follows")
    w.add_argument("--case", required=True)
    w.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        if a.cmd == "frame":
            p = bbreq.find(a.id)
            if p is None:
                raise ValueError(f"no request {a.id}")
            got = frame(json.loads(p.read_text()), a.run, now)
            out = config.ROOT / "out" / f"question-{a.run}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(got["question"], indent=1, ensure_ascii=False) + "\n")
            pend = config.ROOT / "out" / f"follows-{a.run}.json"
            pend.write_text(json.dumps(got["follows"], indent=1, sort_keys=True) + "\n")
            print(json.dumps({"ok": True, "case": got["question"]["case"], "file": f"out/question-{a.run}.json",
                              "follows": got["follows"]["case"], "seats": got["follows"]["seats"]}))
            return 0
        pend = config.ROOT / "out" / f"follows-{a.run}.json"
        fl = json.loads(pend.read_text())
        p = write_follows(a.case, fl)
        print(json.dumps({"ok": True, "path": str(p.relative_to(config.ROOT))}))
        return 0
    except (ValueError, OSError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
