"""The Scorekeeper's morning job: explain each big miss in one line (level 5.3 segments 9 and 11, JC-188).

It also looks back at what each forecaster said about every settled storm (bb.lookback; JC-LB-2), so the forecasters learn from it.
Code finds the misses (bb.misses) and writes every number. This module writes the seat's brief, reads
its reply back by agent id (bb.handback) and files each line with `bb.misses.explain`.

    python -m bb.scorekeep brief --run RUN [--now UTC]   brief for the unexplained misses of the last 36 h
                                                         (prints {"brief": path} or {"brief": null})
    python -m bb.scorekeep apply --run RUN --agent ID    file the seat's lines; prints what was filed and
                                                         any line code refused, with the reason

The brief lives at reports/misses/briefs/<run>.md: the seat-policy hook lets the main session spawn the
Scorekeeper only with that path as the prompt, for a brief written in the last few hours.
"""

from __future__ import annotations

import argparse
import subprocess
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bb import cards, config, grib, handback, ledger, lookback, misses, outcomes, scoring, units

SEAT = "scorekeeper"
BRIEFS = Path("reports/misses/briefs")
CAUSES = ("track", "temperature profile", "timing", "local effect", "missing data", "reasoning error", "none")
CHECKPOINT = {"desk": "start", "kville": "evening", "card": "start"}


def brief_path(run: str, root: Path | None = None) -> Path:
    return (root or config.ROOT) / BRIEFS / f"{run}.md"


def _pct(p: float) -> str:
    return f"{min(100, max(0, round(p * 100)))}%"


def _value(m: dict) -> str:
    kind = {"K": "temperature", "m": "length", "m/s": "speed"}.get(m.get("units") or "")
    return units.render(m["value"], kind) if kind and m.get("value") is not None else "no value recorded"


def _when(r: dict) -> str:
    t = r.get("made_utc")
    lead = r.get("lead_h")
    if not t:
        return ""
    return f" (made {t[:16]}Z" + (f", {lead:.0f} h before the window" if lead is not None and lead >= 0 else
                                 ", after the window opened" if lead is not None else "") + ")"


def _issuers(event: str, family: str, root: Path) -> list[str]:
    """Every issuer at the miss's checkpoint, each with when it was made, plus `@desk` rows"""
    lines = ledger.read(root / "ledger") + scoring.guidance_lines(root / "ledger")
    binary, _ = scoring.items(lines, root / "cases")
    cps = {CHECKPOINT.get(family), scoring.ASKED}
    rows = sorted((r for r in binary if r["event"] == event and r["checkpoint"] in cps), key=lambda r: r["issuer"])
    return [f"{r['issuer']}: {_pct(r['p'])}{_when(r)}" for r in rows]


def _desk_issues(event: str, root: Path) -> str:
    ts = sorted(ln["made_utc"] for ln in ledger.read(root / "ledger")
                if ln.get("kind") == "prediction" and ln.get("event") == event and ln.get("issuer") == "desk_team")
    return ", ".join(f"{t[:16]}Z" for t in ts) or "none logged"


def _where(m: dict, root: Path) -> list[str]:
    """Files worth reading for this miss, as repository paths."""
    out = []
    if m["family"] == "desk":
        case = m["event"].split(":", 1)[0]
        runs = sorted((root / "cases" / case / "runs").glob("d*")) if (root / "cases" / case / "runs").is_dir() else []
        out.append(f"cases/{case}/question.json")
        for r in runs[-1:]:
            rel = f"cases/{case}/runs/{r.name}"
            out += [f"{rel}/briefing.md", f"{rel}/baseline.json", f"{rel}/assembled.json", f"{rel}/memos/ (if any)"]
        out.append(f"cases/{case}/data/ (the saved model outputs the desk used)")
    elif m["family"] == "kville":
        out += ["ledger/ (the night's predictions and the outcome line)", "ops/runs/ladder/ (the evening ladder records)"]
    else:
        out += ["watch/ (the Standing Watch screens)", "config/tripwires.yaml (what the screen looks for)"]
    return out


def _hourly(m: dict, root: Path, get) -> list[str]:
    """"""
    if m["family"] != "desk":
        return []
    case, eid = m["event"].split(":", 1)
    try:
        q = m.get("question") or json.loads((root / "cases" / case / "question.json").read_text())
        ev = next(e for e in q.get("events", []) if e.get("id") == eid)
        return outcomes.hourly(ev, get) or ["no reporting station for this event"]
    except Exception as e:                       # noqa: BLE001 - a gap in the brief, not a failed run
        return [f"hourly reports unavailable ({type(e).__name__}); use bb obs for the last 72 hours"]


def _config_changes(m: dict, root: Path) -> list[str]:
    """"""
    import re
    if m["family"] != "desk":
        return []
    out = []
    case = m["event"].split(":", 1)[0]
    runs = sorted((root / "cases" / case / "runs").glob("d*")) if (root / "cases" / case / "runs").is_dir() else []
    then = None
    for r in runs[-1:]:
        try:
            then = int(json.loads((r / "assembled.json").read_text()).get("desk_version"))
        except Exception:                        # noqa: BLE001
            pass
    for ln in ledger.read(root / "ledger"):
        if (ln.get("kind") == "prediction" and ln.get("event") == m["event"] and ln.get("issuer") == "desk_team"
                and ln.get("made_utc") == m.get("made_utc") and ln.get("backstop_hit")):
            out.append("the team's move hit the limit on how far it may move the baseline when issued")
            break
    try:
        text = (root / "config" / "mechanisms.yaml").read_text()
    except OSError:
        return out
    cur = re.search(r"^desk_version:\s*(\d+)", text, re.M)
    now = int(cur.group(1)) if cur else None
    notes = {int(v): t.strip() for v, t in re.findall(r"#\s*(\d+):\s*(.+)", "\n".join(text.splitlines()[:12]))}
    if then is not None and now is not None and int(now) > then:
        out.append(f"desk mechanisms were version {then} then and are version {now} now: "
                   + "; ".join(f"{v}: {notes[v]}" for v in sorted(notes) if v > then))
    return out


def unexplained(now: datetime, root: Path | None = None) -> list[dict]:
    """Misses with no line yet. One the seat already called unclear is not asked again."""
    return [m for m in misses.recent(now, root) if not m.get("explanation") and not m.get("unclear")]


def write_brief(run: str, now: datetime, root: Path | None = None, ms: list[dict] | None = None,
                get=None) -> Path | None:
    """The brief for `ms` (default: the unexplained misses of the last 36 hours, and the settled storms whose forecasters
    are owed a look back, bb.lookback); None when there are neither."""
    base = root or config.ROOT
    back = ""
    if ms is None:
        ms = unexplained(now, base)
        try:
            back = lookback.review_section(now, base, get)
        except Exception as e:                   # noqa: BLE001 - the misses are explained without it
            print(f"look-back not written: {type(e).__name__}: {e}", file=sys.stderr)
    if not ms and not back:
        return None
    parts = [f"# Scorekeeper brief, morning run {run}", "",
             "Code found these misses: a number Owner saw that was far from what happened. For each, work out "
             "why in physical terms and hand back one line he can read on his phone. Code puts the numbers on "
             "the card; your line carries none.", ""] if ms else [f"# Scorekeeper brief, morning run {run}", "",
             "No big miss to explain today: `explanations` is an empty list. The look back below is the job.", ""]
    for m in ms:
        parts += [f"## {m['event']}", "",
                  f"- What we said: {_pct(m['said_p'])} for “{m['wording']}” ({m['issuer']})"
                  + (f", {misses.said_when(m)}" if misses.said_when(m) else "") + ".",
                  "- Every desk issue for this event: " + (m.get("desk_issues") or _desk_issues(m["event"], base))
                  + ". If the desk "
                  "never issued again before the window, that is part of the story.",
                  f"- What happened: {'it happened' if m['happened'] else 'it did not happen'}; "
                  f"verifying value {_value(m)}.",
                  "- Every issuer's number at the same checkpoint, with when it was made (`@desk` = that "
                  "guidance as it stood when the desk issued; no `@desk` row means that system had nothing on file yet; "
                  "compare like with like): "
                  + ("; ".join(m.get("issuers") or _issuers(m["event"], m["family"], base)) or "none logged") + ".",
                  "- Worth reading: " + "; ".join(m.get("where") or _where(m, base)) + "."]
        hrs = _hourly(m, base, get or grib.http_get)
        if hrs:
            parts += ["- The window's reports, as the outcome was verified (check a claim like \"clear and calm\" "
                      "against these):", *[f"  - {h}" for h in hrs]]
        chg = [m["settings"]] if m.get("settings") else _config_changes(m, base)
        parts += ["- Desk settings then and now (if your line blames a setting, say whether it has changed "
                  "since): " + ("; ".join(chg) if chg else "no change recorded") + ".", ""]
    try:
        from bb import pack
        ctx = pack.seat_card(now, base if root else None)
    except Exception as exc:
        ctx = f"(not available: {type(exc).__name__})"
    parts += ["## Who reads your line", "", ctx, ""]
    parts += ["## What to hand back", "",
              "End with one JSON object and nothing after it:", "",
              "```json",
              json.dumps({"seat": SEAT, "explanations": [{"event": m["event"], "line": "...", "cause": "timing",
                                                          "evidence": ["what you read or ran"]} for m in ms[:1]],
                          "unexplained": [{"event": "...", "why": "..."}] if ms else [], "lesson": None}, indent=1),
              "```", "",
              f"`cause` is one of: {', '.join(CAUSES)}. Put a miss under `unexplained` (with what you'd need) "
              "rather than guess.", ""]
    if back:
        parts.append(back)
    p = brief_path(run, base)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(parts))
    return p


def check_line(line: object) -> str | None:
    """Why code would refuse this explanation line, or None (the same rule as bb.misses.explain)."""
    if not isinstance(line, str) or not " ".join(line.split()):
        return "the line is empty"
    t = " ".join(line.split())
    if misses.DIGIT.search(t) or len(t) > 160:
        return "the explanation must be one line, at most 160 characters, with no digits"
    return None


def read(agent_id: str, memo_root: Path | None = None) -> tuple[dict | None, str | None]:
    """The seat's reply object (one carrying `explanations` or `unexplained`), or (None, why it couldn't be read)."""
    rep, why = handback.reply_with(SEAT, agent_id, "explanations", memo_root)
    if rep is None and why and why.startswith("the JSON object has no"):
        rep, why = handback.reply_with(SEAT, agent_id, "unexplained", memo_root)
    return rep, why


def apply(run: str, agent_id: str, root: Path | None = None, memo_root: Path | None = None) -> dict:
    """File the seat's lines. Returns {"filed": [...], "refused": [{"event", "why"}], "unexplained": [...]}."""
    base = root or config.ROOT
    rep, unreadable = read(agent_id, memo_root)
    if rep is None:
        why = ("no JSON reply from the Scorekeeper was saved" if unreadable == "no reply was saved" else
               f"code couldn't read your reply: {unreadable}; hand back one valid JSON object (check every "
               "bracket closes)")
        return {"filed": [], "refused": [{"event": None, "why": why}], "unexplained": []}
    filed, refused = [], []
    for ex in rep.get("explanations") or []:
        if not isinstance(ex, dict):
            continue
        ev, line = ex.get("event"), ex.get("line")
        try:
            if not isinstance(ev, str) or not isinstance(line, str):
                raise ValueError("each explanation needs an event and a line")
            p = misses.explain(ev, line, base)
            m = json.loads(p.read_text())
            m["cause"] = ex.get("cause") if ex.get("cause") in CAUSES else None
            m["explained_by"] = {"seat": SEAT, "agent_id": agent_id, "run": run}
            if rep.get("lesson"):
                m["lesson"] = str(rep["lesson"])[:600]
            p.write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
            filed.append(ev)
        except ValueError as e:
            refused.append({"event": ev, "why": str(e)})
    left = [u for u in rep.get("unexplained") or [] if isinstance(u, dict)]
    for u in left:                       # stored, shown as "Why: unclear so far", and not asked again
        ev = u.get("event")
        p = misses._dir(base) / f"{misses.slug(ev)}.json" if isinstance(ev, str) else None
        why = " ".join(str(u.get("why") or "").split())
        if p is None or not p.is_file() or not why:
            continue
        m = json.loads(p.read_text())
        if m.get("explanation"):
            continue
        if misses.DIGIT.search(why):         # numbers on the card come from code only
            why = "the evidence doesn't settle it yet"
        m["unclear"] = why if len(why) <= 160 else why[:157].rsplit(" ", 1)[0] + "..."
        m["explained_by"] = {"seat": SEAT, "agent_id": agent_id, "run": run}
        p.write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    out = {"filed": filed, "refused": refused, "unexplained": left}
    if "lookbacks" in rep:
        done = lookback.file_reviews(rep, run, base)
        out = {**out, "refused": refused + done["refused"], "lookbacks": done["filed"]}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.scorekeep", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--run", required=True)
    b.add_argument("--now")
    a2 = sub.add_parser("apply")
    a2.add_argument("--run", required=True)
    a2.add_argument("--agent", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "brief":
        now = cards.parse_utc(a.now, "now") if a.now else datetime.now(timezone.utc)
        p = write_brief(a.run, now)
        print(json.dumps({"brief": str(p.relative_to(config.ROOT)) if p else None}))
    else:
        print(json.dumps(apply(a.run, a.agent)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
