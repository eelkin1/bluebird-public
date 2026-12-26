"""    python -m bb.asktest offline
    python -m bb.asktest start --run RUN [--force]
    python -m bb.asktest check --run RUN --n N
    python -m bb.asktest finish --run RUN
    python -m bb.asktest add --id REQUEST_ID       # drafts an entry from a new question, for a person to read and complete
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import askcheck, chat, config, requests

BANK = "evals/asked/questions.json"
RECORDS = "ops/asktest"


def bank(root: Path | None = None) -> list[dict]:
    p = (root or config.ROOT) / BANK
    return json.loads(p.read_text())["questions"] if p.is_file() else []


def evidence(q: dict) -> str:
    """What the desk's tools would have printed for the question, in today's code's words."""
    rows = [r | {"gaps": r.get("gaps") or []} for r in q.get("rows") or []]
    return "\n".join((chat.odds_lines(rows) if rows else []) + ([q["text"]] if q.get("text") else []))


def supplied(p: dict, q: dict) -> bool:
    """Does the evidence hold what this part of the question needs?"""
    text = evidence(q)
    rows = [x for x in text.splitlines() if p.get("kind") is None or askcheck.kinds(x) and p["kind"] in askcheck.kinds(x)]
    want = p["want"]
    if want in ("advice", "about"):                 # a call is the writer's to make; the weather it rests on must be there
        return want == "advice" or bool(rows)
    if want == "general":
        return askcheck._covered(p, askcheck._sentences(text))
    if want == "chance":
        return any(askcheck.ODDS.search(x) and (not p.get("line") or askcheck._says_line(p["line"], x)) for x in rows)
    need = {"amount": r"amount: |" + askcheck.INCHES.pattern, "daily": "day by day: ", "change": "; since ", "timing": askcheck.CLOCK.pattern}
    return any(re.search(need[want], x, re.I) for x in rows)


def offline(qs: list[dict]) -> list[str]:
    out = []
    def key(ps): return sorted(json.dumps(p, sort_keys=True) for p in ps)
    for q in qs:
        got = askcheck.parts(q["question"], q.get("said") or "")
        if key(got) != key(q["parts"]):
            out.append(f"{q['id']}: read as asking for {got}, a person reads {q['parts']}")
        was = q.get("was")
        if was:
            ok = askcheck.check(q["question"], was["answer"], q.get("said") or "", want=q["parts"])["ok"]
            if ok != was["ok"]:
                out.append(f"{q['id']}: the answer he got is graded {'a pass' if ok else 'a miss'}, a person said the opposite ({was['why']})")
        for p in q["parts"]:
            if not supplied(p, q):
                out.append(f"{q['id']}: code gives the writer nothing for {askcheck.ask_words(p)}")
    return out


# ----- the replay -----------------------------------------------------------------------------------------------------

def fingerprint(root: Path | None = None) -> str | None:
    """One hash over the committed files that shape an answer; None when git can't say."""
    paths = config.load("askcheck")["replay"]["files"]
    try:
        r = subprocess.run(["git", "-C", str(root or config.ROOT), "ls-tree", "-r", "HEAD", "--", *paths],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return hashlib.sha256(r.stdout.encode()).hexdigest()[:16] if r.returncode == 0 and r.stdout else None


def due(now: datetime, root: Path | None = None) -> str | None:
    """Why the replay should run now, or None. Unsure means run."""
    recs = []
    for p in ((root or config.ROOT) / RECORDS).glob("*.json"):
        try:
            recs.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            continue
    if not recs:
        return "never replayed"
    last = max(recs, key=lambda r: str(r.get("finished_utc") or ""))
    fp = fingerprint(root)
    if fp is None or fp != last.get("fingerprint"):
        return "a file that shapes his answers changed since the last replay"
    days = float(config.load("askcheck")["replay"]["every_days"])
    done = datetime.fromisoformat(last["finished_utc"].replace("Z", "+00:00"))
    return "it has been a while" if now - done >= timedelta(days=days - 0.5) else None


def folder(run: str, root: Path | None = None) -> Path:
    if not re.fullmatch(r"[a-z]\d{8}T\d{6}Z", run):
        raise ValueError(f"bad run id {run!r}")
    return (root or config.ROOT) / "out" / "asktest" / run


def page(q: dict) -> str:
    said = f"\nHis words earlier in this talk: {q['said']}\n" if q.get("said") else ""
    return f"Today is {q['asked']}. All times are his local time.\n{said}\nOwner asks: {q['question']}\n\n--- what the tools printed ---\n{evidence(q)}\n"


def start(run: str, force: bool = False, now: datetime | None = None, root: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    qs = bank(root)
    why = "asked for" if force else due(now, root)
    if not qs or not why:
        return {"ok": True, "skip": True, "closing": "Question replay not due: " + ("nothing that shapes an answer changed" if qs else "no questions here")}
    d = folder(run, root)
    d.mkdir(parents=True, exist_ok=True)
    for i, q in enumerate(qs, 1):
        (d / f"{i}.md").write_text(page(q))
    return {"ok": True, "why": why, "questions": len(qs), "pages": f"out/asktest/{run}/1.md to {len(qs)}.md",
            "answers": f"out/asktest/{run}/1.answer.md and so on"}


def _grade(q: dict, raw: str) -> dict:
    """{ok, why, answer}: the same gates a live chat answer meets."""
    try:
        turns, _ = chat.parse_answer(chat.not_scored(raw)[0])
    except ValueError as e:
        return {"ok": False, "why": str(e), "answer": raw[:2000]}
    text = "\n".join(t["text"] for t in turns)
    odd = requests.check_numbers(text, page(q))
    c = askcheck.check(q["question"], text, q.get("said") or "", want=q["parts"])
    why = ([f"these numbers appear nowhere in what the tools printed: {', '.join(odd)}"] if odd else []) + ([askcheck.why(c)] if not c["ok"] else [])
    return {"ok": not why, "why": ". ".join(why), "answer": text}


def check(run: str, n: int, root: Path | None = None) -> dict:
    """Grade answer N. A first miss says what to fix; the second try is final, as on the live desk."""
    qs, d = bank(root), folder(run, root)
    if not 1 <= n <= len(qs):
        return {"ok": False, "why": f"questions run from 1 to {len(qs)}"}
    f = d / f"{n}.answer.md"
    if not f.is_file():
        return {"ok": False, "why": f"no answer at {f.name}"}
    keep = d / f"{n}.tries.json"
    tries = json.loads(keep.read_text()) if keep.is_file() else []
    if len(tries) >= 2 or (tries and tries[-1]["ok"]):
        return {"ok": True, "why": "already graded"}
    tries.append(_grade(qs[n - 1], f.read_text()))
    keep.write_text(json.dumps(tries, ensure_ascii=False))
    last = tries[-1]
    if last["ok"] or len(tries) == 2:
        return {"ok": True, "graded": "pass" if last["ok"] else "miss"}
    return {"ok": False, "why": last["why"]}


def finish(run: str, now: datetime | None = None, root: Path | None = None) -> dict:
    qs, d = bank(root), folder(run, root)
    res = []
    for i, q in enumerate(qs, 1):
        f = d / f"{i}.tries.json"
        t = json.loads(f.read_text()) if f.is_file() else []
        res.append({"id": q["id"], "question": q["question"], "ok": bool(t and t[-1]["ok"]), "first_ok": bool(t and t[0]["ok"]),
                    "why": t[-1]["why"] if t else "never answered", "first_why": t[0]["why"] if t else "", "first_answer": t[0]["answer"] if t and not t[0]["ok"] else "", "answer": t[-1]["answer"] if t else ""})
    good = sum(r["ok"] for r in res)
    rec = {"schema": "asktest.v1", "run": run, "pass": bool(res) and good == len(res), "good": good, "total": len(res),
           "first_try": sum(r["first_ok"] for r in res), "fingerprint": fingerprint(root), "results": res,
           "finished_utc": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    out = (root or config.ROOT) / RECORDS / f"{run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1, ensure_ascii=False) + "\n")
    return {"ok": True, "pass": rec["pass"], "record": f"{RECORDS}/{run}.json",
            "closing": f"Question replay {'passed' if rec['pass'] else 'FAILED'}: {good} of {len(res)} answers gave what was asked, "
                       f"{rec['first_try']} on the first try"}


def add(rid: str, root: Path | None = None) -> dict:
    """An entry drafted from a request on file. A person (or a fix thread) checks `parts`, `was` and the evidence."""
    root = root or config.ROOT
    p = requests.find(rid, root)
    if not p:
        return {"ok": False, "why": f"no request {rid}"}
    r = json.loads(p.read_text())
    said = next((h["text"] for h in reversed((r.get("chat_in") or {}).get("history") or []) if h.get("who") == "owner"), "")
    case = (r.get("forecast") or {}).get("case") or r.get("case")
    rows = []
    for f in sorted((root / "cases" / str(case) / "data").glob("*.json")) if case else []:
        d = json.loads(f.read_text())
        if d.get("command") == "bb pull --quick":
            rows = d["data"]["events"]
    c = askcheck.check(r["text"], r.get("answer_md") or "", said)
    ps = c["parts"]
    return {"id": rid, "asked": str(r.get("sent_utc"))[:10], "question": r["text"], "said": "" if ps == askcheck.parts(r["text"]) else said, "parts": ps,
            "rows": [{k: x[k] for k in ("event", "wording", "p", "basis", "votes", "members", "amounts", "source", "by_day", "before", "gusts", "water") if x.get(k)} for x in rows],
            "text": "", "was": {"ok": c["ok"], "why": askcheck.why(c), "answer": r.get("answer_md") or ""}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.asktest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("offline")
    for name in ("start", "check", "finish"):
        s = sub.add_parser(name)
        s.add_argument("--run", required=True)
        if name == "start":
            s.add_argument("--force", action="store_true")
        if name == "check":
            s.add_argument("--n", type=int, required=True)
    sub.add_parser("add").add_argument("--id", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "offline":
        bad = offline(bank())
        print("\n".join(bad) or f"{len(bank())} questions: all read right, graded right, and supplied with what they ask for")
        return 1 if bad else 0
    out = {"start": lambda: start(a.run, a.force), "check": lambda: check(a.run, a.n), "finish": lambda: finish(a.run), "add": lambda: add(a.id)}[a.cmd]()
    print(json.dumps(out, ensure_ascii=False, indent=1 if a.cmd == "add" else None))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
