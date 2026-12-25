"""A memo says "local-analyst"; the staff record says "opus". Neither says which version of the model answered, which
wording of its instructions it had, or what it used. The run's own session transcripts do, but they are gone when the
run ends. So just before a desk run commits, code writes `seats_used.json` beside its memos: for each forecaster the
exact model, a fingerprint of the files that instruct it, its tokens and its minutes. A failure here is never the run's.

    python -m bb.seatmeter --case CASE --run RUN
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from bb import config

COMMON = ("knowledge/desk-standards.md", "knowledge/seat-guide.md")
FILE = "seats_used.json"


def fingerprint(seat: str, root: Path | None = None) -> str | None:
    """The first 12 characters of a hash over the seat's agent file and the guides every seat reads."""
    root = root or config.ROOT
    h, agent = hashlib.sha256(), root / ".claude" / "agents" / f"{seat}.md"
    if not agent.is_file():
        return None
    for f in (agent, *(root / c for c in COMMON)):
        h.update(f.read_bytes() if f.is_file() else b"-")
    return h.hexdigest()[:12]


def _minutes(path: Path) -> float | None:
    """From the seat's first message to its last. A seat resumed for round two includes the wait between."""
    ts = [m.group(1) for m in re.finditer(r'"timestamp":\s*"([^"]+)"', path.read_text(errors="replace"))]
    if len(ts) < 2:
        return None
    a, b = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (min(ts), max(ts)))
    return round((b - a).total_seconds() / 60, 1)


def measure(agents: dict[str, str], transcript: Path, root: Path | None = None) -> dict[str, dict]:
    """{seat: {"models": {exact model: tokens and messages}, "instructions", "minutes"}} from the subagents' transcripts."""
    from bb import usage
    meter = usage._meter()
    out = {}
    for seat, aid in agents.items():
        rec: dict = {"instructions": fingerprint(seat, root)}
        f = transcript.with_suffix("") / "subagents" / f"agent-{aid}.jsonl"
        if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(aid)) and f.is_file():
            rec["models"] = {m: {k: v for k, v in r.items() if k != "subagent_messages"}
                             for m, r in meter.sum_usage([f])["by_model"].items()}
            rec["minutes"] = _minutes(f)
        else:
            rec["gap"] = "no transcript for this forecaster"
        out[seat] = rec
    return out


def write(case_dir: Path, run: str, agents: dict[str, str], root: Path | None = None) -> Path:
    from bb import usage
    from bb.output import atomic_write
    path = case_dir / "runs" / run / FILE
    doc = {"schema": "seats_used.v1", "run": run,
           "seats": measure(agents, Path(usage.find_session(None)["transcript_path"]), root)}
    atomic_write(path, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())
    return path


def main(argv=None) -> int:
    from bb import case as bbcase
    ap = argparse.ArgumentParser(prog="bb.seatmeter")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    cdir = bbcase.case_path(a.case)
    try:
        st = json.loads((cdir / "runs" / a.run / "desk_state.json").read_text())
        agents = dict(st.get("agents") or {})
        if (st.get("editor") or {}).get("agent_id"):
            agents["standards-editor"] = st["editor"]["agent_id"]
        if (st.get("design") or {}).get("agent_id"):
            agents["briefing-designer"] = st["design"]["agent_id"]
        path = write(cdir, a.run, agents)
    except Exception as e:  # noqa: BLE001 - a missing record never costs a briefing
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}))
        return 1
    print(json.dumps({"ok": True, "path": str(path)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
