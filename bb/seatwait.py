"""How long each forecaster waited inside one tool call (step 1 F2 1.6's live check; handoff step1-F2b)."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

AUDIT = "ops/runs/audit"


def _t(s: str) -> datetime:
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")


def waits(rows: list[dict]) -> dict[str, dict]:
    """{seat: {max_s, after, at}}: the longest gap following a Bash record, per agent (the main session is "desk")."""
    by: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("ts"):
            by[(r.get("agent_type") or "desk", r.get("agent_id"))].append(r)
    out: dict[str, dict] = {}
    for (seat, _), rs in by.items():
        rs.sort(key=lambda r: r["ts"])
        for a, b in zip(rs, rs[1:]):
            if a.get("tool") != "Bash":
                continue
            g = (_t(b["ts"]) - _t(a["ts"])).total_seconds()
            if g > out.get(seat, {}).get("max_s", -1):
                out[seat] = {"max_s": int(g), "at": a["ts"]}
    return out


def read(p: Path) -> list[dict]:
    out = []
    for ln in p.read_text().splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.seatwait")
    ap.add_argument("session", nargs="?")
    ap.add_argument("--since")
    ap.add_argument("--over", type=int, default=300)
    a = ap.parse_args(argv)
    root = config.ROOT / AUDIT
    if a.session:
        paths = [Path(a.session) if a.session.endswith(".jsonl") else root / f"{a.session}.jsonl"]
    else:
        paths = [p for p in sorted(root.glob("*.jsonl")) if (rs := read(p)) and min(r.get("ts", "~") for r in rs) >= (a.since or "")]
    bad = 0
    for p in paths:
        rows = read(p)
        if not rows:
            continue
        w = waits(rows)
        start = min(r.get("ts", "~") for r in rows)[:16]
        over = {s: v for s, v in w.items() if v["max_s"] > a.over and s != "desk"}   # seats only; the desk waits on them
        bad += bool(over)
        top = ", ".join(f"{s} {v['max_s']} s" for s, v in sorted(w.items(), key=lambda x: -x[1]["max_s"])[:6])
        print(f"{p.stem} {start}Z: {top}" + (f"  OVER {a.over} s: {', '.join(over)}" if over else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
