"""- Seat files: `.claude/agents/kville-v1-<seat>.md` (Claude Code loads subagents only from `.claude/agents/`), the
  same file with `name: kville-v1-<seat>` and every `knowledge/X` it names pointed at `knowledge/kville-v1/X`.
- Knowledge: `knowledge/kville-v1/` holds the Chief's charter and every knowledge file the seats name, with the
  same rewrite, so a frozen file never reads a live one.
- Who reads it: `bb.desk briefs` adds `"agent": "kville-v1-<seat>"` for a night-desk case (the run step spawns
  that subagent), and the night desk's run step tells the Chief to read `knowledge/kville-v1/chief.md`.

Both folders are covered by the lock (`.claude/` protected, `knowledge/kville-v1/` tier1).

    python -m bb.kvsnapshot take     # (re)take the snapshot from the live files: a reviewed, protected change
    python -m bb.kvsnapshot check    # exit 1 if a frozen file is missing or reads a live knowledge file
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

TAG = "kville-v1"
KREF = re.compile(r"knowledge/(?!" + TAG + r"/)([A-Za-z0-9_./-]+\.md)")


def seats() -> list[str]:
    return list(config.load("staffing")["night_desk"])


def agent_name(seat: str) -> str:
    return f"{TAG}-{seat}"


def _root(root: Path | None) -> Path:
    return root or config.ROOT


def _rewrite(text: str) -> str:
    return KREF.sub(lambda m: f"knowledge/{TAG}/{m.group(1)}", text)


def _knowledge_refs(text: str) -> set[str]:
    return {m.group(1) for m in KREF.finditer(text)}


def take(root: Path | None = None) -> list[str]:
    r = _root(root)
    written, todo, done = [], {"chief.md"}, set()
    for seat in seats():
        src = (r / ".claude/agents" / f"{seat}.md").read_text()
        todo |= _knowledge_refs(src)
        out = re.sub(r"^name: .*$", f"name: {agent_name(seat)}", src, count=1, flags=re.M)
        out = re.sub(r"^(description: )(.*)$", r"\1[K-ville v1] \2", out, count=1, flags=re.M)
        dst = r / ".claude/agents" / f"{agent_name(seat)}.md"
        dst.write_text(_rewrite(out))
        written.append(str(dst.relative_to(r)))
    while todo:                                   # knowledge files, and the ones they name in turn
        rel = todo.pop()
        if rel in done or not (r / "knowledge" / rel).is_file():
            continue
        done.add(rel)
        text = (r / "knowledge" / rel).read_text()
        todo |= _knowledge_refs(text)
        dst = r / "knowledge" / TAG / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(_rewrite(text))
        written.append(str(dst.relative_to(r)))
    return sorted(written)


def check(root: Path | None = None) -> list[str]:
    r = _root(root)
    problems = []
    files = [r / ".claude/agents" / f"{agent_name(s)}.md" for s in seats()] + [r / "knowledge" / TAG / "chief.md"]
    for f in files + sorted((r / "knowledge" / TAG).rglob("*.md")):
        if not f.is_file():
            problems.append(f"missing {f.relative_to(r)}")
            continue
        text = f.read_text()
        live = _knowledge_refs(text)
        if live:
            problems.append(f"{f.relative_to(r)} reads live knowledge: {sorted(live)}")
        for rel in re.findall(r"knowledge/" + TAG + r"/([A-Za-z0-9_./-]+\.md)", text):
            if not (r / "knowledge" / TAG / rel).is_file():
                problems.append(f"{f.relative_to(r)} names missing knowledge/{TAG}/{rel}")
    import json
    pol = r / "ops/policy/seats.json"
    rows = json.loads(pol.read_text())["seats"] if pol.is_file() else {}
    for s in seats():
        f = r / ".claude/agents" / f"{agent_name(s)}.md"
        if f.is_file() and f"name: {agent_name(s)}\n" not in f.read_text():
            problems.append(f"{f.relative_to(r)}: name is not {agent_name(s)}")
        if f.is_file() and s in rows:
            gone = sorted(set(re.findall(r"`bb ([a-z0-9]+) --", f.read_text())) - set(rows[s].get("bb", [])))
            if gone:
                problems.append(f"{f.relative_to(r)} names bb commands its seat may no longer run: {gone}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvsnapshot")
    ap.add_argument("cmd", choices=["take", "check"])
    a = ap.parse_args(argv)
    if a.cmd == "take":
        print("\n".join(take()))
        return 0
    p = check()
    print("\n".join(p) or "snapshot complete")
    return 1 if p else 0


if __name__ == "__main__":
    sys.exit(main())
