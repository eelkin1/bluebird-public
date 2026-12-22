"""The middle of three ways to make seats argue about a briefing:
- instant: the page's own Claude voices the seats from their memos (app/assist.js, seconds);
- **quick debate** (this module): the real seat agents argue on the case as it stands. They read the case files only:
  no commands, no downloads, no new case. The Chief (this desk session) closes and says whether a full re-check is
  worth it. No number ever changes. A few minutes.
- full re-check: mode `live`, a new case on fresh data (bb.seatlive, about 40 minutes).

The request is mode `debate` with target {case, run, seats, kind argue|cross|chat, rounds 1-3}. Code runs the turn
order with the same one-instruction protocol as the desk driver:

    python -m bb.debate next --run RUN --id ID [--agent SEAT=AGENT_ID] [--chief-file FILE] [--now UTC]

prints one JSON line; `do` is spawn | resume | chief | write_cards | finish | failed. Every seat turn is checked by
code: at most `turn_chars`, and every number must already be in the case (the desk room, the briefing) or an
earlier turn; one resume, then the turn is shown as held back. The transcript is `cases/<case>/debates/<id>.json`
and travels on the reply card (`replies/<id>/reply`, payload `debate`), rewritten as each turn lands.

While a debate runs, `out/debate-active.json` marks this session: the seat hook then lets seats spawn from a debate
brief and refuses them every tool but Read, Grep and Glob (ops/hooks/seat_policy.py).
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config, requests  # noqa: E402

KINDS = ("argue", "cross", "chat")
NOT_SPEAKERS = ("scout", "standards-editor", "scorekeeper")   # no memo to argue from, or not a forecaster
MARKER = "out/debate-active.json"
TURN_CHARS = 900          # about 120 words
CHIEF_CHARS = 700
MAX_ROUNDS = 3
RESUME = ("Code couldn't show your turn: {problems}. Fix only that and hand back the whole JSON object again "
          "(seat, text, evidence_refs).")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_path(case: str, rid: str, root: Path) -> Path:
    return root / "cases" / case / "debates" / f"{rid}.json"


def brief_dir(case: str, rid: str, root: Path) -> Path:
    return root / "cases" / case / "debates" / rid


def _save(st: dict, root: Path) -> None:
    p = state_path(st["case"], st["id"], root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=1, ensure_ascii=False) + "\n")


def _find(rid: str, root: Path) -> dict | None:
    for p in (root / "cases").glob(f"*/debates/{rid}.json"):
        return json.loads(p.read_text())
    return None


# ---------------------------------------------------------------- framing

def plan(kind: str, seats: list[str], rounds: int) -> list[dict]:
    if kind == "chat":
        return [{"n": 1, "who": seats[0], "role": "turn"}]
    steps: list[dict] = []
    for _ in range(rounds):
        if kind == "argue":
            steps += [{"who": s, "role": "turn"} for s in seats]
        else:
            steps += [{"who": "chief", "role": "question"}, {"who": seats[0], "role": "turn"}]
    steps.append({"who": "chief", "role": "close"})
    for i, s in enumerate(steps, 1):
        s["n"] = i
    return steps


def frame(rec: dict, run: str, now: datetime, root: Path) -> dict:
    """The debate's state from the request's target."""
    from bb import deskroom, seatlive
    t = rec.get("target") or {}
    case = t.get("case")
    if not case or not (root / "cases" / case / "question.json").is_file():
        raise ValueError("pick a briefing for the seats to debate")
    drun = t.get("run") if (root / "cases" / case / "runs" / str(t.get("run") or "x") / "staff.json").is_file() \
        else seatlive.latest_desk_run(case, root)
    if drun is None:
        raise ValueError(f"briefing {case} has no team run to debate")
    room = deskroom.room(case, drun, root)
    names = {s["seat"]: s["name"] for s in room["seats"] if s["seat"] not in NOT_SPEAKERS}
    kind = t.get("kind") if t.get("kind") in KINDS else "argue"
    seats = [s for s in dict.fromkeys(t.get("seats") or []) if s != "chief" and s not in NOT_SPEAKERS]
    bad = [s for s in seats if s not in names]
    if bad:
        raise ValueError(f"{', '.join(bad)} didn't work on that briefing")
    if kind == "argue" and len(seats) < 2:
        raise ValueError("an argument needs two seats")
    if kind in ("cross", "chat") and len(seats) != 1:
        raise ValueError(f"{'a cross-examination' if kind == 'cross' else 'a seat chat'} takes one seat")
    try:
        rounds = int(t.get("rounds") or 2)
    except (TypeError, ValueError):
        rounds = 2
    rounds = max(1, min(MAX_ROUNDS, rounds))
    return {"schema": "debate.v1", "id": rec["id"], "case": case, "run": drun, "kind": kind, "seats": seats,
            "names": {**{s: names[s] for s in seats}, "chief": "Chief"}, "rounds": rounds,
            "topic": rec.get("text") or "", "plan": plan(kind, seats, rounds), "turns": [], "pending": None,
            "chief_call": None, "followup": None, "status": "working", "driver_run": run,
            "started_utc": _utc(now), "done_utc": None}


# ---------------------------------------------------------------- what the seats read, and what code accepts

def evidence(st: dict, root: Path) -> str:
    """Everything a number may come from"""
    from bb import deskroom
    rdir = root / "cases" / st["case"] / "runs" / st["run"]
    parts = [json.dumps(deskroom.room(st["case"], st["run"], root), ensure_ascii=False), st["topic"]]
    for f in ("briefing.md", "quick_take.md"):
        if (rdir / f).is_file():
            parts.append((rdir / f).read_text())
    parts += [t["text"] for t in st["turns"] if t.get("status") == "ok"]
    return "\n".join(parts)


def _flat(x) -> str:
    if isinstance(x, (list, tuple)):
        return "; ".join(_flat(i) for i in x)
    if isinstance(x, dict):
        return str(x.get("text") or x.get("point") or json.dumps(x, ensure_ascii=False))
    return str(x)


def _seat_block(s: dict) -> list[str]:
    out = [f"### {s['name']} ({s['role'].replace('_', ' ')})", "", s.get("memo_summary") or "(no memo summary)"]
    for m in s.get("moves") or []:
        out.append(f"- Move on {m['event']}: {m['mechanism']} {m.get('size') or ''} "
                   f"({m.get('verdict') or m.get('status') or 'filed'})".replace("  ", " "))
    for e in (s.get("evidence") or [])[:5]:
        out.append(f"- Evidence: {_flat(e)}")
    if s.get("what_would_change"):
        out.append(f"- What would change its mind: {_flat(s['what_would_change'])}")
    for d in s.get("dissent") or []:
        out.append(f"- Dissent: {_flat(d)}")
    return out + [""]


def write_brief(st: dict, step: dict, root: Path) -> Path:
    from bb import deskroom
    room = deskroom.room(st["case"], st["run"], root)
    seat = step["who"]
    by = {s["seat"]: s for s in room["seats"]}
    total = len(st["plan"])
    lines = [f"# Quick debate {st['id']}, turn {step['n']} of {total}: {st['names'][seat]}", "",
             f"Owner asked: \"{st['topic']}\"", "",
             f"Briefing `{st['case']}`, team run `{st['run']}`. This is a quick debate on what the desk already has: "
             "nothing new is fetched, no model is re-run and no number changes. If you think fresh data would change "
             "the answer, say so; the Chief decides whether a full re-check is worth it.", "",
             "## Your view as filed", ""] + _seat_block(by[seat])
    others = [s for s in st["seats"] if s != seat] if st["kind"] == "argue" else []
    if others:
        lines += ["## The other side as filed", ""]
        for o in others:
            lines += _seat_block(by[o])
    lines += ["## The debate so far", ""]
    lines += [f"- {st['names'][t['seat']]}: {t['text']}" for t in st["turns"]] or ["- (you speak first)"]
    lines += ["", "## Your turn", ""]
    if st["kind"] == "argue":
        lines.append("Answer the others directly: where they're right, where they're wrong, and why, in physical terms. "
                     "Concede what the evidence concedes.")
    elif st["kind"] == "cross":
        q = next((t["text"] for t in reversed(st["turns"]) if t["seat"] == "chief"), "")
        lines.append(f"The Chief asks you: \"{q}\" Answer it straight.")
    else:
        lines.append("Answer Owner's question from your view of this briefing.")
    lines += ["", f"At most about 120 words ({TURN_CHARS} characters). A number may appear only if it is already in this "
              f"brief or in the case's files; otherwise say it in words. You may Read files under `cases/{st['case']}/` "
              "(the briefing, memos, baseline). No commands and no downloads: they are refused in a quick debate.", "",
              "## Hand back", "", "End with one JSON object and nothing after it:", "",
              f'{{"seat": "{seat}", "text": "<your turn>", "evidence_refs": ["files you read"]}}', ""]
    p = brief_dir(st["case"], st["id"], root) / f"{step['n']}-{seat}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines))
    return p


def check_turn(text, st: dict, root: Path, cap: int = TURN_CHARS) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        return ["the turn has no text"]
    probs = []
    if len(text) > cap:
        probs.append(f"it is {len(text)} characters; keep it under {cap}")
    bad = requests.check_numbers(text, evidence(st, root))
    if bad:
        probs.append(f"these numbers aren't in the case: {', '.join(bad)} (say them in words)")
    return probs


# ---------------------------------------------------------------- the driver

def _marker(st: dict | None, root: Path) -> None:
    p = root / MARKER
    if st is None:
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"id": st["id"], "case": st["case"], "started_utc": st["started_utc"]}) + "\n")


def card_view(st: dict) -> dict:
    """What the reply card carries (app/schema.md, "Quick debate")."""
    return {"case": st["case"], "run": st["run"], "kind": st["kind"], "seats": st["seats"], "rounds": st["rounds"],
            "status": st["status"], "turns_total": sum(1 for s in st["plan"] if s["role"] != "close"),
            "turns": [{"n": t["n"], "seat": t["seat"], "name": st["names"][t["seat"]], "role": t["role"],
                       "status": t["status"], "text": t["text"], "evidence_refs": t.get("evidence_refs", [])}
                      for t in st["turns"]],
            "chief_call": st["chief_call"], "followup": st["followup"]}


def _progress(st: dict, run: str, now: datetime, root: Path) -> dict:
    done = len(st["turns"])
    total = sum(1 for s in st["plan"] if s["role"] != "close")
    last = st["turns"][-1]
    msg = f"Quick debate under way: {st['names'][last['seat']]} has spoken ({done} of {total} turns)."
    batch = root / "out" / f"debate-{st['id']}-batch.json"
    batch.unlink(missing_ok=True)
    requests.reply(run, st["id"], msg, status="working", now=now, root=root, case=st["case"], check=False,
                   extra={"debate": card_view(st)}, batch=batch)
    return {"do": "write_cards", "batch": str(batch.relative_to(root)),
            "say": "Write this batch to the app (Writing cards to the app), then call next again with no flags."}


def followup(st: dict) -> dict:
    """"""
    return {"v": 1, "id": "q-" + secrets.token_hex(8), "text": f"Re-check on fresh data: {st['topic']}"[:300],
            "door": "app", "mode": "live", "action": "ask",
            "target": {"case": st["case"], "run": st["run"], "seats": st["seats"],
                       "kind": st["kind"] if st["kind"] != "chat" else "chat"}}


def answer_md(st: dict) -> str:
    names = " vs ".join(st["names"][s] for s in st["seats"])
    head = {"argue": f"Quick debate: {names}", "cross": f"Quick debate: the Chief questions the {names}",
            "chat": f"Quick debate: the {names} answers"}[st["kind"]]
    lines = [head, ""]
    if st["chief_call"]:
        lines += [f"**Chief:** {st['chief_call']['text']}", ""]
    turns = [t for t in st["turns"] if t["role"] != "close"]
    lines += [f"- **{st['names'][t['seat']]}:** {t['text']}" for t in turns]
    text = "\n".join(lines)
    if len(text) <= requests.ANSWER_CAP or not turns:
        return text
    head = "\n".join(lines[:len(lines) - len(turns)])
    room = (requests.ANSWER_CAP - len(head) - 1) // len(turns)
    out = []
    for t in turns:
        lead = f"- **{st['names'][t['seat']]}:** "
        body = t["text"]
        keep = max(room - len(lead), 40)
        if len(body) > keep:
            body = body[:keep - 1].rsplit(" ", 1)[0] + "…"
        out.append(lead + body)
    return (head + "\n" + "\n".join(out))[:requests.ANSWER_CAP]


def _finish(st: dict, run: str, now: datetime, root: Path) -> dict:
    st.update(status="done", done_utc=_utc(now), pending=None)
    if (st["chief_call"] or {}).get("recheck") == "yes":
        st["followup"] = followup(st)
    _save(st, root)
    _marker(None, root)
    batch = root / "out" / f"debate-{st['id']}-batch.json"
    batch.unlink(missing_ok=True)
    out = requests.reply(run, st["id"], answer_md(st), now=now, root=root, case=st["case"], check=False,
                         cost=requests.usage_cost(), extra={"debate": card_view(st)}, batch=batch)
    out["commit_paths"] = ["requests", "memory", f"cases/{st['case']}/debates"]
    call = (st["chief_call"] or {}).get("text") or ""
    line = answer_md(st).splitlines()[0] + (f". {call}" if call else "")
    out["closing"] = line if len(line) <= requests.PUSH_CAP else line[:requests.PUSH_CAP - 1].rsplit(" ", 1)[0] + "…"
    return out


def next_step(run: str, rid: str, now: datetime | None = None, root: Path | None = None,
              agents: dict[str, str] | None = None, chief_file: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    root = root or config.ROOT
    agents = agents or {}
    st = _find(rid, root)
    if st is None:
        p = requests.find(rid, root)
        if not p:
            return {"do": "failed", "error": f"no request {rid}"}
        try:
            st = frame(json.loads(p.read_text()), run, now, root)
        except (ValueError, FileNotFoundError) as exc:
            out = requests.reply(run, rid, f"Couldn't start the quick debate: {exc}.", status="failed", now=now,
                                 root=root, check=False)
            return {"do": "failed", "error": str(exc), "batch": out["batch"], "commit_paths": ["requests", "memory"],
                    "closing": f"Couldn't start the quick debate: {exc}."}
        _save(st, root)
    if st["status"] == "done":
        return {"do": "finish", "already": True, "id": rid}
    _marker(st, root)
    pend = st.get("pending")
    if pend and pend["role"] == "turn":
        aid = agents.get(pend["who"]) or pend.get("agent_id")
        if not aid:
            return {"do": "spawn", "seat": pend["who"], "brief": pend["brief"],
                    "say": f"Spawn {pend['who']}: one Agent call, prompt = its brief path only. Wait, then call next "
                           f"with --agent {pend['who']}=AGENT_ID."}
        from bb import handback
        rep, why = handback.reply_with(pend["who"], aid, "text")
        probs = [why or "no reply"] if rep is None else check_turn(rep.get("text"), st, root)
        if probs and not pend.get("resumed"):
            pend.update(agent_id=aid, resumed=True)
            _save(st, root)
            return {"do": "resume", "seat": pend["who"], "agent_id": aid,
                    "message": RESUME.format(problems="; ".join(probs)[:600]),
                    "say": f"SendMessage the agent its message, wait, then call next with --agent {pend['who']}={aid}."}
        turn = {"n": pend["n"], "seat": pend["who"], "role": "turn", "agent_id": aid}
        if probs:
            turn.update(status="held", text="(held back: code couldn't show this turn)", problems=probs)
        else:
            refs = [str(r)[:200] for r in (rep.get("evidence_refs") or [])][:8] if isinstance(
                rep.get("evidence_refs"), list) else []
            turn.update(status="ok", text=" ".join(rep["text"].split()), evidence_refs=refs)
        st["turns"].append(turn)
        st["pending"] = None
        _save(st, root)
        return _progress(st, run, now, root)
    if pend and pend["who"] == "chief":
        if chief_file is None or not chief_file.is_file():
            return _chief_ask(st, pend)
        try:
            obj = json.loads(chief_file.read_text())
        except ValueError:
            obj = None
        text = obj.get("text") if isinstance(obj, dict) else None
        probs = check_turn(text, st, root, CHIEF_CHARS)
        if pend["role"] == "close" and isinstance(obj, dict) and obj.get("recheck") not in ("yes", "no"):
            probs.append("recheck must be yes or no")
        if probs:
            pend["tries"] = pend.get("tries", 0) + 1
            _save(st, root)
            if pend["tries"] < 2:
                return _chief_ask(st, pend, probs)
            text, obj = ("The Chief couldn't put this one into words the code could check.",
                         {"recheck": "no", "reason": ""})
        text = " ".join(text.split())
        if pend["role"] == "close":
            st["chief_call"] = {"text": text, "recheck": obj.get("recheck"),
                                "reason": " ".join(str(obj.get("reason") or "").split())[:200]}
        st["turns"].append({"n": pend["n"], "seat": "chief", "role": pend["role"], "status": "ok", "text": text})
        st["pending"] = None
        _save(st, root)
        if pend["role"] == "close":
            return _finish(st, run, now, root)
    done = {t["n"] for t in st["turns"]}
    step = next((s for s in st["plan"] if s["n"] not in done), None)
    if step is None:
        return _finish(st, run, now, root)
    if step["who"] == "chief":
        st["pending"] = dict(step)
        _save(st, root)
        return _chief_ask(st, st["pending"])
    brief = write_brief(st, step, root)
    st["pending"] = {**step, "brief": str(brief.relative_to(root))}
    _save(st, root)
    return {"do": "spawn", "seat": step["who"], "brief": st["pending"]["brief"],
            "say": f"Spawn {step['who']}: one Agent call, subagent_type {step['who']}, prompt = its brief path only. "
                   f"Wait, then call next with --agent {step['who']}=AGENT_ID."}


def _chief_ask(st: dict, pend: dict, probs: list[str] | None = None) -> dict:
    f = f"out/debate-{st['id']}-{pend['n']}.json"
    seat = st["names"][st["seats"][0]]
    if pend["role"] == "question":
        ask = (f"As the Chief, ask the {seat} one sharp question (at most about 60 words) that tests its view on "
               f"\"{st['topic']}\". Read cases/{st['case']}/debates/{st['id']}.json for what was said so far. "
               f"Write {{\"text\": \"...\"}} to {f}.")
    else:
        ask = (f"As the Chief, close the debate (at most about 90 words): where they agree, where they don't, and "
               f"whether a full re-check on fresh data (about 40 minutes) is worth it. If the question is about "
               f"something this case doesn't cover (another place, day or kind of weather), say so plainly and set "
               f"recheck yes so he is offered a full briefing on it. Read "
               f"cases/{st['case']}/debates/{st['id']}.json first. You never change a number. Write "
               f"{{\"text\": \"...\", \"recheck\": \"yes|no\", \"reason\": \"one line\"}} to {f}.")
    out = {"do": "chief", "role": pend["role"], "file": f,
           "say": ask + " Use only numbers already in the case or the debate; otherwise words. Then call next with "
                        f"--chief-file {f}."}
    if probs:
        out["problems"] = probs
    return out


def _now(s: str | None) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if s else datetime.now(timezone.utc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.debate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("next")
    n.add_argument("--run", required=True)
    n.add_argument("--id", required=True)
    n.add_argument("--agent", action="append", default=[])
    n.add_argument("--chief-file")
    n.add_argument("--now")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", a.run) or not requests.ID_RE.fullmatch(a.id):
        print(json.dumps({"do": "failed", "error": "bad --run or --id"}))
        return 2
    agents = dict(x.split("=", 1) for x in a.agent if "=" in x)
    out = next_step(a.run, a.id, _now(a.now), agents=agents,
                    chief_file=(config.ROOT / a.chief_file) if a.chief_file else None)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("do") != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
