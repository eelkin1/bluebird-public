"""The chat's fresh numbers: the code half of the chat in the app (app/src/js/96-chat.js).

The answer file holds one paragraph per speaker, each starting with the seat id and a colon (`chief: Unlikely, ...`), and optionally one line `RECHECK: <why>` when the question
needs the whole team on fresh data (about 40 minutes): the app then offers the full briefing. A
question that asks for no forecast has a line `NOT SCORED: <why>`, which the Scorecard shows."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import askextra, config, render, requests, units

SPEAKERS = {"chief": "Chief", "observations-analyst": "Observations Analyst", "local-analyst": "Local Analyst",
            "ensemble-analyst": "Ensemble Analyst", "mesoscale-analyst": "Mesoscale Analyst", "red-team": "Red Team",
            "wildcard": "Wildcard"}
TOOL_SEATS = ("observations-analyst", "local-analyst", "ensemble-analyst", "mesoscale-analyst")
MAX_TURNS, TURN_CHARS = 4, 700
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
    return "\n".join(odds_lines(rec.get("data", {}).get("events", [])) + earlier(case, root))


def odds_lines(rows: list[dict]) -> list[str]:
    lines = ["Fresh odds (as the app shows them):"]
    for e in rows:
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
        for k, a in (e.get("amounts") or {}).items():
            line += (f"; {FAMILY_WORD.get(k, k)} amount: about {units.render(a['p50'], 'length', 1)}, most members "
                     f"{units.render(a['p10'], 'length', 1)} to {units.render(a['p90'], 'length', 1)}")
        lines.append(line + askextra.say(e))
    return lines


def day_rows(rec: dict, root: Path) -> list[dict]:
    """The chance of each day, for the small row of bars under an answer to "which days ...?" (app/src/js/96-chat.js)"""
    from bb import askcheck
    case = (rec.get("forecast") or {}).get("case")
    asked = f"{rec.get('text') or ''}\n{(rec.get('chat_in') or {}).get('need') or ''}"
    if not case or not any(p["want"] == "daily" for p in askcheck.parts(asked)):
        return []
    recs = []
    for f in (root / "cases" / case / "data").glob("*.json"):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if d.get("command") == "bb pull --quick":
            recs.append((str(d.get("retrieved_utc")), d["data"].get("events") or []))
    try:
        evs = {e["id"]: e for e in json.loads((root / "cases" / case / "question.json").read_text())["events"]}
    except (OSError, ValueError, KeyError):
        return []
    out = []
    for r in max(recs, key=lambda x: x[0])[1] if recs else []:
        days = r.get("by_day") or []
        if len(days) < 2 or r.get("event") not in evs:
            continue
        rows = []
        for d in days:
            k = d.get("official_k", d.get("typical_k"))
            rows.append({"day": d["day"], "night": bool(d.get("night")), "pct": render.display_pct(d["p"]), "sure": d.get("sure") or "",
                         "temp_f": None if k is None else round(units.from_si(k, "temperature", "degF"))})
        name = evs[r["event"]]["place"]["name"]
        what = str(r.get("wording") or "").split(f" in {name}", 1)[0]
        out.append({"place": re.sub(r"\s*\([^)]*\)", "", name), "what": what[:1].lower() + what[1:], "days": rows})
    return out


def earlier(case: str, root: Path, now: datetime | None = None) -> list[str]:
    """What Bluebird's own hourly check said about the same thing before, so "has it changed since this morning?" has a
    before to go with the after. Only lines and places the check follows."""
    from bb import asked
    try:
        q = json.loads((root / "cases" / case / "question.json").read_text())
        at = now or datetime.fromisoformat(str(q["asked_utc"]).replace("Z", "+00:00"))
        tz = ZoneInfo(q["events"][0]["window"].get("tz") or "America/New_York")
    except (OSError, ValueError, KeyError, IndexError):
        return []
    day = at.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    seen = []
    for f in [*(root / "watch" / "refresh").glob("*.json"), *(root / "watch" / "runs").glob("*.json")]:
        m = re.search(r"(\d{8}T\d{6})Z", f.name)
        t = datetime.strptime(m[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) if m else None
        if t and day - timedelta(hours=24) <= t <= at:
            seen.append((t, f))
    seen.sort()
    morning = [x for x in seen if x[0] >= day.replace(hour=5)]
    picks = ([x for x in seen if x[0] < day.replace(hour=5)][-1:]) + morning[:1] + (morning[-1:] if len(morning) > 1 else [])
    out = []
    for t, f in picks:
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for ev in q["events"]:
            p = asked._screen_p(ev, rec)
            if p is not None:
                out.append(f"- Bluebird's own check at {t.astimezone(tz):%-I:%M %p %a %-d %b} had the same thing, {ev['id']}, at {render.display_pct(p)}% "
                           "(the likeliest single day)")
    return (["Earlier numbers, to say what changed:"] + out) if out else []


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


def asked_for(rec: dict) -> list[str]:
    """"""
    return [s for s in (rec.get("target") or {}).get("seats") or [] if s in SPEAKERS] or ["chief"]


def _asked_check(rec: dict, answer: str, root: Path) -> dict:
    """"""
    from bb import askcheck
    try:
        said = next((h["text"] for h in reversed((rec.get("chat_in") or {}).get("history") or []) if h.get("who") == "owner"), "")
        c = askcheck.check(rec["text"], answer, said)
        if c["ok"]:
            return {}
        once = ran_path(rec["id"], root).with_name("asked.json")
        if once.is_file():
            return {}
        once.parent.mkdir(parents=True, exist_ok=True)
        once.write_text(json.dumps(c))
        return {"again": askcheck.why(c) + ". (This check only asks once: if it has misread his question, send the same answer again.)"}
    except Exception:  # noqa: BLE001
        return {}


def reply(run: str, rid: str, answer_text: str, now: datetime | None = None, root: Path | None = None,
          cost: dict | None = None, batch: Path | None = None, confirm: str | None = None, undo: str | None = None) -> dict:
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
    who = asked_for(rec)
    if any(t["seat"] not in who for t in turns):
        return {"ok": False, "why": f"he is talking with {' and '.join(SPEAKERS[s] for s in who)} only: say it all as {', '.join(who)}"}
    if not rec.get("forecast") and not unscored and not (rec.get("target") or {}).get("case"):
        return {"ok": False, "why": "this question isn't saved for the Scorecard yet: run bb.chat frame for the weather he asked "
                                    "about, or add a line 'NOT SCORED: <why>' if he asked for no forecast"}
    checked = _asked_check(rec, " ".join(f"{t['text']}\n" for t in turns), root)
    if checked.get("again"):
        return {"ok": False, "why": checked["again"]}
    cin = rec.get("chat_in") or {"thread": "t-" + rid[2:14], "history": [], "need": ""}
    hist = " ".join(h["text"] for h in cin.get("history") or [])
    if hist:
        requests._log_evidence(rid, "Earlier in this chat: " + hist, root)
    rp = ran_path(rid, root)
    ran = json.loads(rp.read_text()) if rp.is_file() else []
    said = [t["text"] if t["seat"] == "chief" else f"{t['name']}: {t['text']}" for t in turns]
    md = "\n".join(t["text"] if t["seat"] == "chief" else f"**{t['name']}:** {t['text']}" for t in turns)
    if recheck:
        md += f"\n\nNeeds the whole team on fresh data: {recheck}"
    case = (rec.get("target") or {}).get("case") or None
    out = requests.reply(run, rid, md[:requests.ANSWER_CAP], now=now, root=root, cost=cost, batch=batch, undo=(undo, "Undo") if undo else None,
                         links=[f"briefings:{case}"] if case else None,
                         extra={"chat": {"thread": cin["thread"], "turns": turns, "ran": ran, "recheck": recheck, "days": day_rows(rec, root)},
                                **({"confirm": {"change_id": confirm, "label": "Confirm"}} if confirm else {}),
                                **({} if rec.get("forecast") or not unscored else {"forecast": {"why": unscored}})})
    if not out.get("ok"):
        return out
    first = said[0]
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


def wx(run: str, rid: str, name: str, lat=None, lon=None, first: str | None = None, last: str | None = None, now: datetime | None = None,
       root: Path | None = None, collect=None) -> dict:
    """Everything a weather app knows about a town (bb.plainwx), as evidence for this answer. {ok, output|error}."""
    from datetime import date

    from bb import localcast, plainwx
    root = root or config.ROOT
    if not requests.find(rid, root):
        return {"ok": False, "error": f"no request {rid}"}
    try:
        a, b = (date.fromisoformat(x) if x else None for x in (first, last))
        out = plainwx.text((collect or plainwx.collect)(localcast.spot(name, lat, lon), now or datetime.now(timezone.utc), a, b))
    except Exception as e:  # noqa: BLE001 - said in the answer, never a run that dies
        return {"ok": False, "error": f"no weather for {name}: {str(e)[:200] or type(e).__name__}"}
    out = out[:OUTPUT_CAP]
    requests._log_evidence(rid, out, root)
    return {"ok": True, "output": out}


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
    w = sub.add_parser("wx")
    for f, t in (("--id", str), ("--run", str), ("--name", str), ("--lat", float), ("--lon", float), ("--from", str), ("--to", str)):
        w.add_argument(f, type=t, required=f in ("--id", "--run", "--name"), dest={"--from": "first", "--to": "last"}.get(f))
    y = sub.add_parser("reply")
    y.add_argument("--confirm")
    y.add_argument("--undo")
    y.add_argument("--run", required=True)
    y.add_argument("--id", required=True)
    y.add_argument("--answer-file", required=True)
    y.add_argument("--usage", action="store_true")
    y.add_argument("--now")
    a = ap.parse_args(argv)
    if a.cmd in ("run", "frame", "local", "wx"):
        if a.cmd == "local":
            out = local(a.run, a.id, a.name, a.lat, a.lon)
        elif a.cmd == "wx":
            out = wx(a.run, a.id, a.name, a.lat, a.lon, a.first, a.last)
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
                cost=requests.usage_cost() if a.usage else None, confirm=a.confirm, undo=a.undo)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
