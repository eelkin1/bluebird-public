"""Both doors fire the `bluebird-desk` task with one line of text. The task saves it with `take`, does what it asks
(reading only the core card and the slices it needs), and finishes with `reply`, which checks the answer's
numbers, saves the reply, adds it to the Record and builds the app card and the push.

The fired line is JSON (the page and the chat door send this):

    {"v": 1, "id": "q-<6-40 a-z0-9>", "text": "...", "door": "app|chat", "mode": "known|quick|full",
     "sent_utc": "YYYY-MM-DDTHH:MM:SSZ", "action": "ask|undo|forget", "change_id": "...", "fact_id": "...",
     "target": {"case": "...", "run": "...", "seats": [...], "kind": "chat|argue|cross"}}

or plain text (treated as a chat-door ask), or the R1 spike line `spike:...` (handled by bb.deskspike).

    python -m bb.requests take --run RUN --file out/request-RUN.txt [--now UTC]
    python -m bb.requests slice --id ID TOPIC          a bb.pack slice, logged as evidence for the number check
    python -m bb.requests step --id ID --text TEXT          a progress line shown on the reply card
    python -m bb.requests reply --run RUN --id ID --answer-file F [--status done|failed|working] [--link tab:id ...]
                                [--undo CHANGE_ID --undo-label TEXT] [--case CASE] [--eta-utc UTC]
                                [--evidence PATH ...] [--usage] [--now UTC]
    python -m bb.requests settle --run RUN               working requests whose case has published -> done

Files: requests/<YYYY-MM>/<id>.json (the request and its reply, kept forever), out/req/<id>/evidence.txt (scratch).
Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, memory, pack, settings, watchspots

ROOT = Path(__file__).resolve().parents[1]
ID_RE = re.compile(r"q-[a-z0-9]{6,40}")
TEXT_CAP = 4000
ANSWER_CAP = 6000
PUSH_CAP = 150
MODES = ("known", "quick", "full", "live", "debate", "chat")   # live: seg 15 (bb.seatlive); debate: F1; chat: bb.chat
ACTIONS = ("ask", "undo", "forget", "confirm")
DOORS = ("app", "chat")
TARGET_KINDS = ("chat", "argue", "cross")
PLACE_TAP_RE = re.compile(r"(Stop watching this place|Watch this place again): .{1,80} \((place-[a-z0-9-]{1,40})\)")   # app/src/js/60-plans.js
THREAD_RE = re.compile(r"t-[a-z0-9]{6,40}")
HISTORY_TURNS, HISTORY_CHARS = 8, 600
NUM_RE = re.compile(r"\d+(?:[.:]\d+)*")
STALE_DAYS = 30


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def path_for(rid: str, at: str, root: Path | None = None) -> Path:
    return (root or ROOT) / "requests" / at[:7] / f"{rid}.json"


def find(rid: str, root: Path | None = None) -> Path | None:
    hits = sorted(((root or ROOT) / "requests").glob(f"*/{rid}.json"))
    return hits[-1] if hits else None


def evidence_path(rid: str, root: Path | None = None) -> Path:
    return (root or ROOT) / "out" / "req" / rid / "evidence.txt"


def parse(raw: str, now: datetime) -> dict:
    """The fired line as a request record."""
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("the request was empty")
    if raw.startswith("{"):
        try:
            d = json.loads(raw)
        except ValueError:
            raise ValueError("the request was not readable JSON") from None
        if not isinstance(d, dict):
            raise ValueError("the request was not an object")
    else:
        d = {"text": raw, "door": "chat"}
    action = d.get("action") or "ask"
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    text = " ".join(str(d.get("text") or "").split())[:TEXT_CAP]
    if action == "ask" and not text:
        raise ValueError("the request had no text")
    door = d.get("door") if d.get("door") in DOORS else "chat"
    mode = d.get("mode") if d.get("mode") in MODES else "known"
    sent = d.get("sent_utc") if memory.UTC_RE.fullmatch(str(d.get("sent_utc") or "")) else None
    rid = d.get("id")
    if not (isinstance(rid, str) and ID_RE.fullmatch(rid)):
        rid = "q-" + hashlib.sha256(f"{door}|{sent or _utc(now)}|{action}|{text}".encode()).hexdigest()[:16]
    rec = {"schema": "request.v1", "id": rid, "door": door, "action": action, "mode": mode, "text": text,
           "sent_utc": sent, "received_utc": _utc(now), "status": "received"}
    if action in ("undo", "confirm"):
        if not isinstance(d.get("change_id"), str) or not d["change_id"]:
            raise ValueError(f"{action} needs a change_id")
        rec["change_id"] = d["change_id"][:80]
    if action == "forget":
        if not isinstance(d.get("fact_id"), str) or not memory.FACT_ID_RE.fullmatch(d["fact_id"]):
            raise ValueError("forget needs a fact_id")
        rec["fact_id"] = d["fact_id"]
    t = d.get("target")
    if isinstance(t, dict):
        seats = [s for s in (t.get("seats") or []) if isinstance(s, str) and re.fullmatch(r"[a-z][a-z-]{1,40}", s)]
        rec["target"] = {"case": str(t.get("case") or "")[:80], "run": str(t.get("run") or "")[:80],
                         "seats": seats[:4], "kind": t.get("kind") if t.get("kind") in TARGET_KINDS else "chat"}
        if isinstance(t.get("rounds"), int) and 1 <= t["rounds"] <= 3:
            rec["target"]["rounds"] = t["rounds"]
    if rec["mode"] == "chat":
        # team chat (bb.chat): the page's conversation id, the last few turns and what the instant layer said to run
        c = d.get("chat") if isinstance(d.get("chat"), dict) else {}
        thread = c.get("thread") if isinstance(c.get("thread"), str) and THREAD_RE.fullmatch(c["thread"]) else \
            "t-" + hashlib.sha256(rid.encode()).hexdigest()[:12]
        hist = []
        for h in (c.get("history") or [])[-HISTORY_TURNS:]:
            if isinstance(h, dict) and isinstance(h.get("text"), str) and h["text"].strip():
                who = h.get("who") if isinstance(h.get("who"), str) and re.fullmatch(r"[a-z][a-z-]{1,40}", h["who"]) \
                    else "owner"
                hist.append({"who": who, "text": " ".join(h["text"].split())[:HISTORY_CHARS]})
        rec["chat_in"] = {"thread": thread, "history": hist, "need": " ".join(str(c.get("need") or "").split())[:300]}
        if isinstance(c.get("forecast"), list) and c["forecast"]:
            rec["chat_in"]["forecast"] = [x for x in c["forecast"][:4] if isinstance(x, dict)]
    if rec["mode"] in ("live", "debate") and not (rec.get("target") or {}).get("case"):
        # nothing to dig into: a live ask without a case is a full ask, a debate without one is answered from what's known
        rec["mode"] = "full" if rec["mode"] == "live" else "known"
    return rec


def _save(rec: dict, root: Path | None) -> Path:
    p = path_for(rec["id"], rec["received_utc"], root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return p


def _log_evidence(rid: str, text: str, root: Path | None) -> None:
    p = evidence_path(rid, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(text + "\n\n")


def _tapped(rec: dict, now: datetime) -> datetime:
    """"""
    try:
        t = datetime.fromisoformat(str(rec.get("sent_utc")).replace("Z", "+00:00"))
        return t if timedelta(0) <= now - t <= timedelta(hours=1) else now
    except (TypeError, ValueError):
        return now


def take(run: str, raw: str, now: datetime | None = None, root: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    if (raw or "").strip().startswith("spike:"):
        return {"do": "spike"}
    rec = parse(raw, now)
    old = find(rec["id"], root)
    if old:
        prev = json.loads(old.read_text())
        if prev.get("status") in ("done", "failed"):
            return {"do": "already", "id": rec["id"], "status": prev["status"],
                    "closing": "Already answered; nothing to do."}
    rec["run"] = run
    said_text = rec["text"] or f"({rec['action']} {rec.get('change_id') or rec.get('fact_id')})"
    memory.add_said(run, "tap" if rec["action"] != "ask" else rec["door"], said_text, at=rec["received_utc"],
                    kind=f"request_{rec['action']}", refs={"request": rec["id"]}, source=f"request|{rec['id']}",
                    root=root)
    _save(rec, root)
    if rec["action"] == "ask" and (m := PLACE_TAP_RE.fullmatch(rec["text"])):      # a button, not a question: code does it
        op = "stop" if m[1].startswith("Stop") else "watch"
        try:
            ch = watchspots.tap(run, op, m[2], _tapped(rec, now), root)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't do that: {exc}.", status="failed", now=now, root=root, check=False)
        res = reply(run, rec["id"], ch["words"], now=now, root=root, links=["plans:places"],
                    undo=(ch["change_id"], "Undo") if op == "stop" else None, check=False)
        res["commit_paths"] = ["plans"]
        return res
    if rec["action"] == "undo":
        try:
            if watchspots.CHANGE_RE.fullmatch(rec["change_id"]):      # step 4 V3: a watched place
                ch = watchspots.undo(run, rec["change_id"], now, root=root)
                res = reply(run, rec["id"], "Undone.", now=now, root=root, links=["plans:places"], extra={"undid": ch["undoes"]}, check=False)
                res["commit_paths"] = ["plans"]
                return res
            if rec["change_id"].startswith("s-"):
                ch = settings.undo(run, rec["change_id"], at=rec["received_utc"], root=root)
            else:
                ch = memory.undo_change(run, rec["change_id"], at=rec["received_utc"], root=root)
            return reply(run, rec["id"], "Undone.", now=now, root=root, links=["knows:prefs"],
                         extra={"undid": ch["undoes"]}, check=False)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't undo that: {exc}.", status="failed", now=now, root=root,
                         check=False)
    if rec["action"] == "confirm" and rec["change_id"].startswith("p-"):
        from bb import plans
        out = plans.chat_apply_staged(rec["change_id"], now, root)
        if not out.get("ok"):
            return reply(run, rec["id"], f"Couldn't make that plan change: {out['why']}.", status="failed", now=now,
                         root=root, check=False)
        res = reply(run, rec["id"], "Done. The plan change is saved; the 7:05 run and every briefing now use it.",
                    now=now, root=root, links=[f"plans:{out['id']}"], check=False)
        res["commit_paths"] = ["plans"]
        return res
    if rec["action"] == "confirm":
        try:
            settings.confirm(run, rec["change_id"], at=rec["received_utc"], root=root)
            return reply(run, rec["id"], "Done: the K-ville change is on. Undo turns it back.", now=now, root=root,
                         links=["knows:prefs"], undo=(rec["change_id"], "Undo"), check=False)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't apply that: {exc}.", status="failed", now=now, root=root,
                         check=False)
    if rec["action"] == "forget":
        try:
            ch = memory.forget_fact(run, rec["fact_id"], at=rec["received_utc"], root=root)
            return reply(run, rec["id"], "Forgotten. Undo brings it back.", now=now, root=root, links=["knows:prefs"],
                         undo=(ch["id"], "Bring it back"), check=False)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't forget that: {exc}.", status="failed", now=now, root=root,
                         check=False)
    core = pack.core(now, root)
    ev = evidence_path(rec["id"], root)
    if ev.exists():
        ev.unlink()
    _log_evidence(rec["id"], core + "\n\nRequest: " + rec["text"], root)
    return {"do": "answer", "id": rec["id"], "mode": rec["mode"],
            "request": {k: rec.get(k) for k in ("text", "door", "mode", "target", "chat_in")}, "pack": core}


def step(rid: str, text: str, now: datetime | None = None, root: Path | None = None) -> dict:
    """Add a progress line ("Pulling the latest models") to the request; the reply card shows them in order."""
    now = now or datetime.now(timezone.utc)
    p = find(rid, root)
    if not p:
        raise ValueError(f"no request {rid}")
    text = " ".join((text or "").split())[:160]
    if not text:
        raise ValueError("a step needs text")
    rec = json.loads(p.read_text())
    rec.setdefault("steps", []).append({"t": _utc(now), "text": text})
    rec["steps"] = rec["steps"][-12:]
    if rec.get("status") == "received":
        rec["status"] = "working"
    p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return {"ok": True, "steps": len(rec["steps"])}


EVIDENCE_DIRS = ("cases", "out")


def _evidence_text(paths: list[str] | None, root: Path) -> str:
    """Extra files a quick or full answer read (a rendered quick take): only under cases/ or out/."""
    out = []
    for p in paths or []:
        path = (root / p).resolve() if not Path(p).is_absolute() else Path(p).resolve()
        try:
            rel = path.relative_to(root.resolve())
        except ValueError:
            raise ValueError(f"evidence must be inside the repository: {p}") from None
        if rel.parts[:1] not in [(d,) for d in EVIDENCE_DIRS] or not path.is_file():
            raise ValueError(f"evidence must be a file under {', '.join(EVIDENCE_DIRS)}/: {p}")
        out.append(path.read_text()[:20000])
    return "\n".join(out)


def usage_cost() -> dict | None:
    """This session's tokens so far (bb.usage snapshot), or None outside a run."""
    try:
        from bb import usage
        t = usage.snapshot()["totals"]
    except Exception:
        return None
    equiv = (t["input_tokens"] + 1.25 * t["cache_creation_input_tokens"] + 0.1 * t["cache_read_input_tokens"]
             + 5 * t["output_tokens"])
    return {**t, "input_equiv_tokens": round(equiv)}


def slice_for(rid: str, topic: str, now: datetime | None = None, root: Path | None = None) -> str:
    text = pack.slice_text(topic, now, root)
    _log_evidence(rid, text, root)
    return text


def check_numbers(answer: str, evidence: str) -> list[str]:
    """Numbers in the answer that appear nowhere in what this request read (code makes every number)."""
    have = set(NUM_RE.findall(evidence))
    answer = re.sub(r"(?m)^\s*\d+[.)]\s", "", answer)   # list numbering is not a claim
    return sorted({n for n in NUM_RE.findall(answer) if n not in have})


def _card(rec: dict, run: str, now: datetime, version: str | None) -> dict:
    payload = {"request_id": rec["id"], "status": rec["status"], "door": rec["door"], "mode": rec.get("mode"),
               "action": rec["action"], "request_text": rec["text"], "received_utc": rec["received_utc"],
               "done_utc": rec.get("done_utc"), "answer_md": rec.get("answer_md", ""), "links": rec.get("links", []),
               "undo": rec.get("undo"), "error": rec.get("error"), "steps": rec.get("steps", []),
               "target": rec.get("target"), "case": rec.get("case"), "eta_utc": rec.get("eta_utc"),
               "cost": rec.get("cost"), "confirm": rec.get("confirm"), "debate": rec.get("debate"),
               "chat": rec.get("chat") or ({"thread": rec["chat_in"]["thread"], "turns": [], "ran": [], "recheck": None,
                                           "followup": None} if rec.get("chat_in") else None)}
    return cards.validate_card({
        "card_id": f"replies/{rec['id']}/reply", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(days=STALE_DAYS)), "desk_version": version or cards.desk_version(),
        "writer": run, "model_runs": [], "payload": payload})


def _links(items: list[str] | None) -> list[dict]:
    out = []
    for it in items or []:
        tab, _, ref = it.partition(":")
        if re.fullmatch(r"[a-z]{3,12}", tab) and ref and len(ref) <= 120:
            out.append({"tab": tab, "id": ref})
    return out


def place_cards(run: str, now: datetime, root: Path | None = None, version: str | None = None) -> list[dict]:
    """"""
    if not any(c["run"] == run for c in watchspots.changes(root)):
        return []
    from bb import nowrefresh, planpush, watchcards
    try:
        rec = planpush.newest(now, root or ROOT)
    except (OSError, ValueError):
        rec = None
    rec = rec or {"places": [], "trip_days": []}
    return watchcards.spot_cards(rec, run, now, nowrefresh.updated_text(now, {}), root, version)


def reply(run: str, rid: str, answer: str, status: str = "done", now: datetime | None = None,
          root: Path | None = None, links: list[str] | None = None, undo: tuple[str, str] | None = None,
          extra: dict | None = None, check: bool = True, batch: Path | None = None,
          version: str | None = None, case: str | None = None, eta_utc: str | None = None,
          evidence: list[str] | None = None, cost: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    p = find(rid, root)
    if not p:
        raise ValueError(f"no request {rid}")
    rec = json.loads(p.read_text())
    answer = (answer or "").strip()
    if not answer or len(answer) > ANSWER_CAP:
        raise ValueError(f"an answer is 1 to {ANSWER_CAP} characters")
    if status not in ("done", "failed", "working"):
        raise ValueError("status is done, failed or working")
    if status == "working" and not case:
        raise ValueError("a working reply names the case the team is on (--case)")
    if eta_utc and not memory.UTC_RE.fullmatch(eta_utc):
        raise ValueError("eta must be UTC YYYY-MM-DDTHH:MM:SSZ")
    if check:
        ev = evidence_path(rid, root)
        extra_ev = _evidence_text(evidence, root or ROOT)
        bad = check_numbers(answer, (ev.read_text() if ev.exists() else "") + " " + extra_ev + " " + rec["text"])
        if bad:
            return {"ok": False, "offending": bad,
                    "why": "These numbers aren't in anything this request read. Cite only numbers from the core "
                           "card or a slice (run bb.requests slice for more), or say it in words."}
    rec.update({"status": status, "answer_md": answer, "links": _links(links), "reply_run": run,
                "done_utc": None if status == "working" else _utc(now)})
    if case:
        rec["case"] = case
        if not any(x["tab"] == "briefings" for x in rec["links"]):
            rec["links"].append({"tab": "briefings", "id": case})
    if eta_utc:
        rec["eta_utc"] = eta_utc
    if cost:
        rec["cost"] = cost
    if status == "failed":
        rec["error"] = answer
    if undo:
        rec["undo"] = {"change_id": undo[0], "label": undo[1][:40]}
    rec.update(extra or {})
    p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    memory.add_event(run, "reply", f"Replied ({status}) \"{rec['text'][:120]}\": {answer[:300]}", at=rec["done_utc"],
                     refs={"request": rid}, source=f"reply|{rid}|{status}|{rec['done_utc'] or _utc(now)}", root=root)
    batch = batch or (root or ROOT) / cards.DEFAULT_BATCH
    batch.parent.mkdir(parents=True, exist_ok=True)
    cards.add_to_batch(batch, _card(rec, run, now, version))
    for c in pack.build_cards(run, now, root, version):   # Undo, Forget and new facts show at once
        cards.add_to_batch(batch, c)
    for c in place_cards(run, now, root, version):
        cards.add_to_batch(batch, c)
    first = answer.splitlines()[0].lstrip("#* ").strip()
    line = first if len(first) <= PUSH_CAP else first[:PUSH_CAP - 1].rsplit(" ", 1)[0] + "…"
    return {"ok": True, "do": "finish", "id": rid, "batch": str(batch),
            "push": {"status": "proactive", "message": f"<routine_summary>Bluebird: {line}</routine_summary>"}}


def settle(run: str, now: datetime | None = None, root: Path | None = None, batch: Path | None = None,
           version: str | None = None) -> dict:
    """Working requests whose case has published become done, pointing at the briefing. Idempotent."""
    now = now or datetime.now(timezone.utc)
    root_ = root or ROOT
    done, unreadable = [], []
    for p in sorted((root_ / "requests").glob("*/q-*.json")):
        try:
            rec = json.loads(p.read_text())
        except ValueError:      # step 1 F2 1.7: named, never silently skipped
            unreadable.append(str(p.relative_to(root_)))
            continue
        if rec.get("status") != "working" or not rec.get("case"):
            continue
        phase = root_ / "cases" / rec["case"] / "phase.json"
        try:
            ph = json.loads(phase.read_text()).get("phase")
        except (OSError, ValueError):
            continue
        fb = root_ / "cases" / rec["case"] / "fallback.json"
        if ph != "published" and not fb.is_file():
            continue
        if ph == "published":
            head = "The full briefing is ready."
            bl = pack.bottom_line(root_ / "cases" / rec["case"])
        else:   # level R1 seg 7: the team didn't finish; code published its own answer (bb.sweep)
            head = "The team didn't finish this one, so the Briefings tab has code's own answer."
            try:
                bl = json.loads(fb.read_text()).get("bottom_line")
            except ValueError:
                bl = None
        answer = head + ("\n\n" + bl if bl else "") + "\n\n" + (rec.get("answer_md") or "")
        r = reply(run, rec["id"], answer[:ANSWER_CAP], now=now, root=root, links=[f"briefings:{rec['case']}"],
                  check=False, batch=batch, version=version, case=rec["case"])
        done.append({"id": rec["id"], "case": rec["case"], "batch": r["batch"]})
    return {"ok": True, "settled": done, **({"unreadable": unreadable} if unreadable else {})}


def _now(s: str | None) -> datetime:
    return _parse(s) if s else datetime.now(timezone.utc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.requests")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("take")
    t.add_argument("--run", required=True)
    t.add_argument("--file", required=True)
    t.add_argument("--now")
    s = sub.add_parser("slice")
    s.add_argument("--id", required=True)
    s.add_argument("topic")
    s.add_argument("--now")
    r = sub.add_parser("reply")
    r.add_argument("--run", required=True)
    r.add_argument("--id", required=True)
    r.add_argument("--answer-file", required=True)
    r.add_argument("--status", default="done", choices=("done", "failed", "working"))
    r.add_argument("--case")
    r.add_argument("--eta-utc")
    r.add_argument("--evidence", action="append")
    r.add_argument("--usage", action="store_true")
    r.add_argument("--link", action="append")
    r.add_argument("--undo")
    r.add_argument("--undo-label", default="Undo")
    r.add_argument("--confirm")
    r.add_argument("--now")
    st = sub.add_parser("step")
    st.add_argument("--id", required=True)
    st.add_argument("--text", required=True)
    se = sub.add_parser("settle")
    se.add_argument("--run", required=True)
    se.add_argument("--now")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "step":
            out = step(a.id, a.text)
        elif a.cmd == "settle":
            out = settle(a.run, _now(a.now))
        elif a.cmd == "take":
            if not memory.RUN_RE.fullmatch(a.run):
                raise ValueError("bad run id")
            out = take(a.run, Path(a.file).read_text(), _now(a.now))
        elif a.cmd == "slice":
            if not ID_RE.fullmatch(a.id):
                raise ValueError("bad request id")
            print(slice_for(a.id, a.topic, _now(a.now)))
            return 0
        else:
            undo = (a.undo, a.undo_label) if a.undo else None
            if a.confirm and not a.confirm.startswith(("s-", "p-")):
                raise ValueError("--confirm takes a setting change id (s-...) or a staged plan change (p-...)")
            out = reply(a.run, a.id, Path(a.answer_file).read_text(), a.status, _now(a.now), links=a.link,
                        undo=undo, case=a.case, eta_utc=a.eta_utc, evidence=a.evidence,
                        cost=usage_cost() if a.usage else None,
                        extra={"confirm": {"change_id": a.confirm, "label": "Confirm"}} if a.confirm else None)
    except (ValueError, OSError, cards.Invalid) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok", True) else 3


if __name__ == "__main__":
    sys.exit(main())
