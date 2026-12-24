"""The page answers instantly when the cards already hold the answer (BluebirdAssist.teamTurn). When it needs a fresh
number it fires a `mode: "chat"` request (app/schema.md "Team chat"); the bluebird-desk task answers as the Chief,
without spawning seats, and uses this module:

The answer file holds one paragraph per turn, each starting with the seat id and a colon
(`ensemble-analyst: The members ...`, `chief: ...`), and optionally one line `RECHECK: <why>` when the question
needs the whole team on fresh data (about 40 minutes): the card then carries the ready-made re-check request. A
question that asks for no forecast has a line `NOT SCORED: <why>`, which the Scorecard shows."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from bb import config, render, requests

SPEAKERS = {"chief": "Chief", "observations-analyst": "Observations Analyst", "local-analyst": "Local Analyst",
            "ensemble-analyst": "Ensemble Analyst", "mesoscale-analyst": "Mesoscale Analyst", "red-team": "Red Team",
            "wildcard": "Wildcard"}
TOOL_SEATS = ("observations-analyst", "local-analyst", "ensemble-analyst", "mesoscale-analyst")
MAX_TURNS, TURN_CHARS = 4, 1200
OUTPUT_CAP = 20000
RUN_TIMEOUT = 300
FAMILY_WORD = {"noaa": "American (GEFS)", "ecmwf": "European (ECMWF)", "canada": "Canadian (GEPS)"}


def quick_pull_args(args: list[str]) -> str | None:
    """The case, when args are exactly the quick take's pull (`pull --quick --case CASE`), else None."""
    if len(args) != 4 or args[0] != "pull" or "--quick" not in args or "--case" not in args:
        return None
    i = args.index("--case")
    case = args[i + 1] if i + 1 < len(args) else ""
    return case if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", case) and sorted(args[1:]) == sorted(["--quick", "--case", case]) \
        else None


def quick_summary(case: str, out: str, root: Path) -> str:
    """The quick pull's events as the app shows them: each event's percentage and each ensemble's vote and run."""
    m = re.search(r"\bref ([0-9a-f]{8,40})\b", out)
    if not m:
        return ""
    try:
        rec = json.loads((root / "cases" / case / "data" / f"{m.group(1)}.json").read_text())
    except (OSError, ValueError):
        return ""
    lines = ["Fresh odds (as the app shows them):"]
    for e in rec.get("data", {}).get("events", []):
        if not isinstance(e.get("p"), (int, float)):
            lines.append(f"- {e.get('event')}: no number ({'; '.join(e.get('gaps') or [])[:200]})")
            continue
        pct = render.display_pct(e["p"])
        line = f"- {e.get('event')} {e.get('wording', '')}: {pct}% ({render.word(pct)}), basis {e.get('basis')}"
        votes = e.get("votes") or {}
        runs = (e.get("source") or {}).get("init_utc") or {}
        if votes:
            line += "; votes: " + ", ".join(
                f"{FAMILY_WORD.get(k, k)} {render.display_pct(v)}% ({(e.get('members') or {}).get(k, '?')} members, "
                f"{str(runs.get(k, ''))[11:13]}Z run)" for k, v in votes.items())
            line += "".join(f"; {s['label']} {render.display_pct(s['p'])}% ({s['n']} members, {str(s['init_utc'])[11:13]}Z run), "
                            "shown to compare, not counted" for s in (e.get("beside") or {}).values())
        lines.append(line)
    return "\n".join(lines)
TURN_RE = re.compile(r"^\s*(?:[-*]\s*)?\**\s*([a-z][a-z-]{1,40})\s*\**\s*:\s*(.*)$")


def allowed_tools(root: Path | None = None) -> set[str]:
    """The bb subcommands any forecasting seat may run."""
    seats = json.loads(((root or config.ROOT) / "ops" / "policy" / "seats.json").read_text())["seats"]
    out: set[str] = set()
    for s in TOOL_SEATS:
        out.update((seats.get(s) or {}).get("bb") or [])
    return out


def ran_path(rid: str, root: Path | None = None) -> Path:
    return (root or config.ROOT) / "out" / "req" / rid / "ran.json"


def run_tool(rid: str, args: list[str], root: Path | None = None, runner=None) -> dict:
    """Run `python -m bb ARGS` for a chat; log its output as evidence. Returns {ok, output|error}."""
    root = root or config.ROOT
    if not requests.find(rid, root):
        return {"ok": False, "error": f"no request {rid}"}
    args = [a for a in args if a != "--"]
    if not args:
        return {"ok": False, "error": "name a bb command, e.g. bb.chat run --id ID -- ens --place krdu --case CASE"}
    tools = allowed_tools(root)
    quick_case = quick_pull_args(args)
    if args[0] not in tools and quick_case is None:
        return {"ok": False, "error": f"bb {args[0]} isn't a seat tool; a chat may run: {', '.join(sorted(tools))}, "
                                     "and pull --quick --case CASE for fresh odds"}
    runner = runner or (lambda a: subprocess.run([sys.executable, "-m", "bb", *a], capture_output=True, text=True,
                                                 timeout=RUN_TIMEOUT, cwd=root))
    try:
        p = runner(args)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"bb {args[0]} ran past {RUN_TIMEOUT} s"}
    out = (p.stdout or "")[:OUTPUT_CAP]
    ok = p.returncode == 0 or (quick_case is not None and p.returncode == 1)   # quick pull: 1 = some events have gaps
    if quick_case is not None and ok:
        out = (out + "\n" + quick_summary(quick_case, out, root)).strip()
    cmd = "bb " + " ".join(args)
    requests._log_evidence(rid, f"$ {cmd}\n{out}", root)
    rp = ran_path(rid, root)
    ran = json.loads(rp.read_text()) if rp.is_file() else []
    if "--help" not in args and "-h" not in args:   # looking up a tool's flags isn't worth listing under the answer
        ran.append({"cmd": cmd[:200], "ok": ok})
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(ran[-12:]))
    if not ok:
        return {"ok": False, "error": ((p.stderr or "") + out)[-600:].strip() or f"exit {p.returncode}", "cmd": cmd}
    return {"ok": True, "cmd": cmd, "output": out}


def frame(run: str, rid: str, lines: list | None = None, now: datetime | None = None, root: Path | None = None,
          runner=None) -> dict:
    """"""
    from bb import chatcast
    root = root or config.ROOT
    p = requests.find(rid, root)
    if not p:
        return {"ok": False, "error": f"no request {rid}"}
    rec = json.loads(p.read_text())
    lines = lines if lines is not None else (rec.get("chat_in") or {}).get("forecast")
    try:
        cid = chatcast.frame(rid, rec["text"], rec.get("sent_utc") or rec["received_utc"], lines, run,
                             now or datetime.now(timezone.utc), root)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    rec["forecast"] = {"case": cid}
    p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return {**run_tool(rid, ["pull", "--quick", "--case", cid], root, runner), "case": cid}


NOT_SCORED = "NOT SCORED:"


def not_scored(text: str) -> tuple[str, str | None]:
    """The answer without its `NOT SCORED: why` line, and the why."""
    keep, why = [], None
    for line in (text or "").splitlines():
        if line.strip().upper().startswith(NOT_SCORED):
            why = " ".join(line.split(":", 1)[1].split())[:200] or None
        else:
            keep.append(line)
    return "\n".join(keep), why


def parse_answer(text: str) -> tuple[list[dict], str | None]:
    """The seats' turns and the re-check line from the answer file. Raises ValueError with what to fix."""
    turns: list[dict] = []
    recheck = None
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        if line.strip().upper().startswith("RECHECK:"):
            recheck = " ".join(line.split(":", 1)[1].split())[:200] or None
            continue
        m = TURN_RE.match(line)
        if m and m.group(1) in SPEAKERS:
            turns.append({"seat": m.group(1), "name": SPEAKERS[m.group(1)], "text": m.group(2).strip()})
        elif turns:
            turns[-1]["text"] += " " + line.strip()
        else:
            raise ValueError("start each turn with a seat id and a colon, e.g. 'ensemble-analyst: ...'")
    merged: list[dict] = []
    for t in turns:
        if merged and merged[-1]["seat"] == t["seat"]:
            merged[-1]["text"] += " " + t["text"]
        else:
            merged.append(dict(t))
    turns = [dict(t, text=" ".join(t["text"].split())) for t in merged if t["text"].strip()]
    if not turns:
        raise ValueError("no turns: write at least one 'seat-id: text' paragraph")
    if len(turns) > MAX_TURNS:
        raise ValueError(f"at most {MAX_TURNS} turns; keep it to the seats the question needs")
    long = [t["name"] for t in turns if len(t["text"]) > TURN_CHARS]
    if long:
        raise ValueError(f"keep each turn under {TURN_CHARS} characters (a few sentences): {', '.join(long)}")
    return turns, recheck


def followup(rec: dict, turns: list[dict]) -> dict | None:
    case = (rec.get("target") or {}).get("case")
    if not case:
        return None
    seats = list(dict.fromkeys(t["seat"] for t in turns if t["seat"] != "chief"))[:4]
    return {"v": 1, "id": "q-" + secrets.token_hex(8), "text": f"Re-check on fresh data: {rec['text']}"[:300],
            "door": "app", "mode": "live", "action": "ask",
            "target": {"case": case, "run": (rec.get("target") or {}).get("run") or "", "seats": seats,
                       "kind": "argue" if len(seats) > 1 else "chat"}}


def reply(run: str, rid: str, answer_text: str, now: datetime | None = None, root: Path | None = None,
          cost: dict | None = None, batch: Path | None = None, confirm: str | None = None) -> dict:
    root = root or config.ROOT
    p = requests.find(rid, root)
    if not p:
        return {"ok": False, "why": f"no request {rid}"}
    rec = json.loads(p.read_text())
    answer_text, unscored = not_scored(answer_text)
    try:
        turns, recheck = parse_answer(answer_text)
    except ValueError as exc:
        return {"ok": False, "why": str(exc)}
    if not rec.get("forecast") and not unscored and not (rec.get("target") or {}).get("case"):
        return {"ok": False, "why": "this question isn't saved for the Scorecard yet: run bb.chat frame for the weather he asked "
                                    "about, or add a line 'NOT SCORED: <why>' if he asked for no forecast"}
    cin = rec.get("chat_in") or {"thread": "t-" + rid[2:14], "history": [], "need": ""}
    hist = " ".join(h["text"] for h in cin.get("history") or [])
    if hist:
        requests._log_evidence(rid, "Earlier in this chat: " + hist, root)
    rp = ran_path(rid, root)
    ran = json.loads(rp.read_text()) if rp.is_file() else []
    fu = followup(rec, turns) if recheck else None
    md = "\n".join(f"**{t['name']}:** {t['text']}" for t in turns)
    if recheck:
        md += f"\n\nNeeds the whole team on fresh data: {recheck}"
    case = (rec.get("target") or {}).get("case") or None
    out = requests.reply(run, rid, md[:requests.ANSWER_CAP], now=now, root=root, cost=cost, batch=batch,
                         links=[f"briefings:{case}"] if case else None,
                         extra={"chat": {"thread": cin["thread"], "turns": turns, "ran": ran, "recheck": recheck,
                                         "followup": fu},
                                **({"confirm": {"change_id": confirm, "label": "Confirm"}} if confirm else {}),
                                **({} if rec.get("forecast") or not unscored else {"forecast": {"why": unscored}})})
    if not out.get("ok"):
        return out
    first = f"{turns[0]['name']}: {turns[0]['text']}"
    out["closing"] = first if len(first) <= requests.PUSH_CAP else first[:requests.PUSH_CAP - 1].rsplit(" ", 1)[0] + "…"
    out["commit_paths"] = ["requests", "memory", "cases"]
    return out


def local(run: str, rid: str, name: str, lat=None, lon=None, now: datetime | None = None, root: Path | None = None) -> dict:
    """The town's own forecast, as evidence for this answer and as a card for the next question. {ok, output|error}."""
    from bb import localcast
    if not requests.find(rid, root or config.ROOT):
        return {"ok": False, "error": f"no request {rid}"}
    got = localcast.ask(run, rid, name, lat, lon, now, root or config.ROOT)
    if got["ok"]:
        requests._log_evidence(rid, got["text"], root or config.ROOT)
        return {"ok": True, "output": got["text"]}
    return got


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.chat")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--id", required=True)
    r.add_argument("args", nargs=argparse.REMAINDER)
    fr = sub.add_parser("frame")
    fr.add_argument("--id", required=True)
    fr.add_argument("--run", required=True)
    fr.add_argument("--file")
    lo = sub.add_parser("local")
    lo.add_argument("--id", required=True)
    lo.add_argument("--run", required=True)
    lo.add_argument("--name", required=True)
    lo.add_argument("--lat", type=float)
    lo.add_argument("--lon", type=float)
    y = sub.add_parser("reply")
    y.add_argument("--confirm")
    y.add_argument("--run", required=True)
    y.add_argument("--id", required=True)
    y.add_argument("--answer-file", required=True)
    y.add_argument("--usage", action="store_true")
    y.add_argument("--now")
    a = ap.parse_args(argv)
    if a.cmd in ("run", "frame", "local"):
        if a.cmd == "local":
            out = local(a.run, a.id, a.name, a.lat, a.lon)
        elif a.cmd == "run":
            out = run_tool(a.id, a.args)
        else:
            try:
                d = json.loads(Path(a.file).read_text()) if a.file else None
            except (OSError, ValueError) as exc:
                print(json.dumps({"ok": False, "error": f"unreadable lines file: {exc}"}))
                return 1
            out = frame(a.run, a.id, d.get("lines") if isinstance(d, dict) else d)
        if out.get("ok"):
            print(out["output"])
            return 0
        print(json.dumps(out))
        return 1
    now = datetime.strptime(a.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.now else None
    out = reply(a.run, a.id, Path(a.answer_file).read_text(), now=now,
                cost=requests.usage_cost() if a.usage else None, confirm=a.confirm)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
