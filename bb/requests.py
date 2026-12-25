"""Both doors fire the `bluebird-desk` task with one line of text. The task saves it with `take`, does what it asks
(reading only the core card and the slices it needs), and finishes with `reply`, which checks the answer's
numbers, saves the reply, adds it to the Record and builds the app card and the push.

The fired line is JSON (the page and the chat door send this):

    {"v": 1, "id": "q-<6-40 a-z0-9>", "text": "...", "door": "app|chat", "mode": "known|quick|full",
     "sent_utc": "YYYY-MM-DDTHH:MM:SSZ", "action": "ask|undo|forget", "change_id": "...", "fact_id": "...",
     "target": {"case": "...", "run": "...", "seats": [...], "kind": "chat|argue|cross"}}

or plain text (treated as a chat-door ask).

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

from bb import cards, localcast, memory, nowwx, pack, planhours, planpage, settings, setwhere, watchspots, whereabouts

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
# a plan's buttons (app/src/js/60-plans.js): the button's words, then what bb.plans calls it. Code does them, no agent.
PLAN_TAP_RE = re.compile(r"(Yes, add this plan|No, skip this plan|Ask me again about this plan|Remove this plan|Drop this plan|Put this plan back): .{1,200} \(plan ([a-z]{2}-[a-z0-9-]{4,60})\)")
PLAN_SAY = {"Yes, add this plan": "yes", "No, skip this plan": "no", "Ask me again about this plan": "ask", "Remove this plan": "remove",
            "Drop this plan": "remove", "Put this plan back": "restore"}
PLAN_TIME_RE = re.compile(r"Change the time of this plan: .{1,200} \(plan ([a-z]{2}-[a-z0-9-]{4,60})\) to (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)/(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")
WHERE_TAP_RE = re.compile(r"(?:I'm here now: (.{1,80}) \(where ([a-z0-9-]{1,80})\)|(Follow my calendar again))")
# "Hour by hour" for a place with no chart yet (app/src/js/47-pictures.js). Code finds the town and draws it, no agent.
CHART_RE = re.compile(r"Hour by hour chart: (.{1,80})")
CHART = None                      # tests set a fake getter for the chart's model data (bb.pictures)
PLAN_PAGE = planpage.fetch        # tests set a fake: what the plan's own page reads
PLAN_HOURS = planhours.fetch      # tests set a fake: the hourly forecast for a plan's hours
WEATHER = None                    # tests set a fake getter for the weather card (bb.nowwx)
THREAD_RE = re.compile(r"t-[a-z0-9]{6,40}")
HISTORY_TURNS, HISTORY_CHARS = 8, 600
NUM_RE = re.compile(r"\d+(?:[.:]\d+)*")
STALE_DAYS = 30
UNDONE = {False: "Undone.", True: "Already undone."}
RESEND_MIN = (5, 130)             # a reply this many minutes old goes with the hourly cards again (`recent_cards`)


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
    if rec["mode"] == "chat" or (action == "ask" and isinstance(d.get("chat"), dict)):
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
        pl = c.get("place")
        if isinstance(pl, dict) and str(pl.get("name") or "").strip():    # the town it is about (bb.localcast)
            rec["chat_in"]["place"] = {"name": " ".join(str(pl["name"]).split())[:60],
                                       **{k: pl[k] for k in ("lat", "lon") if isinstance(pl.get(k), (int, float))}}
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


def _with_change(raw: str, root: Path | None) -> str:
    """"""
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(d, dict) or d.get("action") not in ("undo", "confirm") or d.get("change_id") or not d.get("text"):
        return raw
    text, hits = " ".join(str(d["text"]).split())[:TEXT_CAP], []
    for p in ((root or ROOT) / "requests").glob("*/q-*.json"):
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        if r.get("action") == d["action"] and r.get("text") == text and r.get("change_id"):
            hits.append((str(r.get("received_utc")), r["change_id"]))
    # the same words for two different changes: refused with a reason, never a guess
    return json.dumps(d | {"change_id": hits[0][1]}) if len({c for _, c in hits}) == 1 else raw


def _unreadable(raw: str, now: datetime) -> dict | None:
    """The record for a request `parse` refused, when it has an id the app is waiting on; else None."""
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(d, dict) or not ID_RE.fullmatch(str(d.get("id") or "")):
        return None
    return {"schema": "request.v1", "id": d["id"], "door": d.get("door") if d.get("door") in DOORS else "chat",
            "action": d.get("action") if d.get("action") in ACTIONS else "ask", "mode": "known",
            "text": " ".join(str(d.get("text") or "").split())[:TEXT_CAP], "received_utc": _utc(now), "status": "received",
            "sent_utc": d.get("sent_utc") if memory.UTC_RE.fullmatch(str(d.get("sent_utc") or "")) else None}


def take(run: str, raw: str, now: datetime | None = None, root: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    raw = _with_change(raw, root)
    try:
        rec = parse(raw, now)
    except ValueError as exc:      # it can't be done, but it still comes back: never a row that waits and then "didn't come back"
        rec = _unreadable(raw, now)
        if rec is None:
            raise
        if not find(rec["id"], root):
            _save(rec | {"run": run}, root)
        return reply(run, rec["id"], f"Couldn't do that: {exc}.", status="failed", now=now, root=root, check=False)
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
    if rec["action"] == "ask" and (m := PLAN_TAP_RE.fullmatch(rec["text"]) or PLAN_TIME_RE.fullmatch(rec["text"])):
        from bb import plans
        try:
            ch = plans.answer(run, m[2], PLAN_SAY[m[1]], _tapped(rec, now), root) if m.re is PLAN_TAP_RE else \
                plans.retime(run, m[1], m[2], m[3], _tapped(rec, now), root)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't do that: {exc}.", status="failed", now=now, root=root, check=False)
        res = reply(run, rec["id"], ch["words"], now=now, root=root, links=[f"plans:{ch['id']}"], check=False)
        res["commit_paths"] = ["plans"]
        return res
    if rec["action"] == "ask" and (m := WHERE_TAP_RE.fullmatch(rec["text"])):
        try:
            ch = setwhere.follow_calendar(run, _tapped(rec, now), root=root) if m[3] else \
                setwhere.set_place(run, _tapped(rec, now), pid=m[2], name=m[1], root=root)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't do that: {exc}.", status="failed", now=now, root=root, check=False)
        res = reply(run, rec["id"], ch["words"], now=now, root=root, undo=(ch["change_id"], "Undo"), check=False)
        res["commit_paths"] = ["plans"]
        return res
    if rec["action"] == "ask" and (m := CHART_RE.fullmatch(rec["text"])):
        from bb import pictures
        try:
            p = pictures.find(m[1], CHART)
            c = pictures.asked(p["name"], p["lat"], p["lon"], p["tz"], now, run, CHART)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't draw that: {exc}.", status="failed", now=now, root=root, check=False)
        return reply(run, rec["id"], f"The hour-by-hour chart for {p['name']} is ready.", now=now, root=root,
                     links=[f"hours:{c['payload']['place']}"], check=False) | {"files": pictures.write_files([c], root)}
    if rec["action"] == "undo":
        try:
            if setwhere.CHANGE_RE.fullmatch(rec["change_id"]):
                ch = setwhere.undo(run, rec["change_id"], now, root=root)
                res = reply(run, rec["id"], UNDONE[bool(ch.get("already"))], now=now, root=root, extra={"undid": ch["undoes"]}, check=False)
                res["commit_paths"] = ["plans"]
                return res
            if watchspots.CHANGE_RE.fullmatch(rec["change_id"]):      # step 4 V3: a watched place
                ch = watchspots.undo(run, rec["change_id"], now, root=root)
                res = reply(run, rec["id"], UNDONE[bool(ch.get("already"))], now=now, root=root, links=["plans:places"], extra={"undid": ch["undoes"]}, check=False)
                res["commit_paths"] = ["plans"]
                return res
            if rec["change_id"].startswith("p-"):
                from bb import plans
                ch = plans.undo(run, rec["change_id"], _tapped(rec, now), root)
                res = reply(run, rec["id"], ch["words"], now=now, root=root, links=[f"plans:{ch['id']}"], extra={"undid": rec["change_id"]}, check=False,
                            plan=ch["id"])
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
        res = reply(run, rec["id"], "Already done: that plan change is saved." if out.get("already") else
                    "Done. The plan change is saved; the 7:05 run and every briefing now use it.",
                    now=now, root=root, links=[f"plans:{out['id']}"] if out["id"] else [], check=False, plan=out["id"])
        res["commit_paths"] = ["plans"]
        return res
    if rec["action"] == "confirm":
        if settings.confirmed(rec["change_id"], root):
            return reply(run, rec["id"], "Already done: the K-ville change is on. Undo turns it back.", now=now, root=root,
                         links=["knows:prefs"], undo=(rec["change_id"], "Undo"), check=False)
        try:
            settings.confirm(run, rec["change_id"], at=rec["received_utc"], root=root)
            return reply(run, rec["id"], "Done: the K-ville change is on. Undo turns it back.", now=now, root=root,
                         links=["knows:prefs"], undo=(rec["change_id"], "Undo"), check=False)
        except ValueError as exc:
            return reply(run, rec["id"], f"Couldn't apply that: {exc}.", status="failed", now=now, root=root,
                         check=False)
    if rec["action"] == "forget":
        if memory.forgotten(rec["fact_id"], root):
            return reply(run, rec["id"], "Already forgotten.", now=now, root=root, links=["knows:prefs"], check=False)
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
    local = {}
    if pl := (rec.get("chat_in") or {}).get("place"):
        got = localcast.ask(run, rec["id"], pl["name"], pl.get("lat"), pl.get("lon"), now, root)
        local = {"local": got["text"] if got["ok"] else got["error"]}
        _log_evidence(rec["id"], got.get("text", ""), root)
    return {"do": "answer", **local, "id": rec["id"], "mode": rec["mode"],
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
    # "in the 40s" is backed by any number from 40 to 49 it read
    answer = re.sub(r"\b([1-9]\d?0)s\b", lambda m: "" if any(n.isdigit() and int(n) // 10 == int(m[1]) // 10 for n in have) else m[1], answer)
    return sorted({n for n in NUM_RE.findall(answer) if n not in have})


def _card(rec: dict, run: str, now: datetime, version: str | None) -> dict:
    payload = {"request_id": rec["id"], "status": rec["status"], "door": rec["door"], "mode": rec.get("mode"),
               "action": rec["action"], "request_text": rec["text"], "received_utc": rec["received_utc"],
               "done_utc": rec.get("done_utc"), "answer_md": rec.get("answer_md", ""), "links": rec.get("links", []),
               "undo": rec.get("undo"), "error": rec.get("error"), "steps": rec.get("steps", []),
               "target": rec.get("target"), "case": rec.get("case"), "eta_utc": rec.get("eta_utc"),
               "change_id": rec.get("change_id"), "fact_id": rec.get("fact_id"), "sent_utc": rec.get("sent_utc"),
               "cost": rec.get("cost"), "confirm": rec.get("confirm"), "plan_change": rec.get("plan_change"), "debate": rec.get("debate"),
               "chat": rec.get("chat") or ({"thread": rec["chat_in"]["thread"], "turns": [], "ran": [], "recheck": None} if rec.get("chat_in") else None)}
    return cards.validate_card({
        "card_id": f"replies/{rec['id']}/reply", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(days=STALE_DAYS)), "desk_version": version or cards.desk_version(),
        "writer": run, "model_runs": [], "payload": payload})


def recent_cards(run: str, now: datetime, root: Path | None = None, version: str | None = None) -> list[dict]:
    """The reply cards of requests answered since the last hourly run or so, written again by this one."""
    out, (young, old) = [], RESEND_MIN
    for month in {_utc(now)[:7], _utc(now - timedelta(minutes=old))[:7]}:
        for p in sorted(((root or ROOT) / "requests" / month).glob("q-*.json")):
            try:
                rec = json.loads(p.read_text())
                if rec.get("status") in ("done", "failed") and \
                        timedelta(minutes=young) <= now - _parse(rec["done_utc"]) <= timedelta(minutes=old):
                    out.append(_card(rec, run, now, version))
            except (ValueError, KeyError, TypeError):      # an unreadable record is named by `settle`
                continue
    return out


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


def where_cards(run: str, now: datetime, root: Path | None = None, version: str | None = None) -> list[dict]:
    """"""
    if not any(c["run"] == run for c in whereabouts.changes(root=root)):
        return []
    from bb import sweep
    out = [sweep.where_card(now, root or ROOT, version, writer=run)]
    try:
        wx = nowwx.card(now, root, WEATHER, version, writer=run)
    except Exception:  # noqa: BLE001 - no weather this minute: it comes with the hourly run
        wx = None
    return out + ([wx] if wx else [])


def local_cards(run: str, rid: str, now: datetime, root: Path | None = None, version: str | None = None) -> list[dict]:
    """"""
    from bb import plans
    near = [p[k] for p in plans.read_registry(root).values() if p.get("run_id") == run for k in ("place", "to") if isinstance(p.get(k), dict)]
    near += [c["place"] for c in watchspots.changes(root) if c["run"] == run and c["op"] == "watch"]
    if any(c["run"] == run for c in whereabouts.changes(root=root)):
        near.append(whereabouts.here(now, root=root))
    near = [p for p in near if p.get("lat") is not None]
    out = {c["card_id"]: c for c in localcast.saved(rid, root)}
    if near:
        out |= {c["card_id"]: c for c in localcast.build(now, run, root, version, only=near)}
    return list(out.values())


def plan_change_cards(run: str, now: datetime, root: Path | None = None, version: str | None = None,
                      plan: str | None = None) -> list[dict]:
    """"""
    from bb import plans, wants
    reg = plans.read_registry(root)
    ids = sorted({p["id"] for p in reg.values() if p.get("run_id") == run} | ({plan} if plan in reg else set()))
    if not ids:
        return []
    out = [plans.asks_card(run, now, root, version=version)]
    for i in ids:
        out += wants.plan_cards(now, root, version, writer=run, hours=PLAN_HOURS, only=i)
        out += planpage.page_cards(now, root, version, writer=run, fetch=PLAN_PAGE, only=i)
    return out


def reply(run: str, rid: str, answer: str, status: str = "done", now: datetime | None = None,
          root: Path | None = None, links: list[str] | None = None, undo: tuple[str, str] | None = None,
          extra: dict | None = None, check: bool = True, batch: Path | None = None,
          version: str | None = None, case: str | None = None, eta_utc: str | None = None,
          evidence: list[str] | None = None, cost: dict | None = None, plan: str | None = None) -> dict:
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
    if str((rec.get("confirm") or {}).get("change_id", "")).startswith("p-"):       # what Confirm will do, for the page to show at once
        from bb import plans
        rec["plan_change"] = plans.staged_change(rec["confirm"]["change_id"], root)
    p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    memory.add_event(run, "reply", f"Replied ({status}) \"{rec['text'][:120]}\": {answer[:300]}", at=rec["done_utc"],
                     refs={"request": rid}, source=f"reply|{rid}|{status}|{rec['done_utc'] or _utc(now)}", root=root)
    batch = batch or (root or ROOT) / cards.DEFAULT_BATCH
    batch.parent.mkdir(parents=True, exist_ok=True)
    cards.add_to_batch(batch, _card(rec, run, now, version))
    for c in pack.build_cards(run, now, root, version):   # Undo, Forget and new facts show at once
        cards.add_to_batch(batch, c)
    for c in place_cards(run, now, root, version) + where_cards(run, now, root, version):
        cards.add_to_batch(batch, c)
    try:
        for c in plan_change_cards(run, now, root, version, plan):
            cards.add_to_batch(batch, c)
    except Exception as e:  # noqa: BLE001 - the plan is saved; its cards come with the hourly run
        print(f"plan cards left for the hourly run: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
    try:
        for c in local_cards(run, rid, now, root, version):
            cards.add_to_batch(batch, c)
    except Exception as e:  # noqa: BLE001
        print(f"local forecasts left for the hourly run: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
    first = answer.splitlines()[0].lstrip("#* ").strip()
    line = first if len(first) <= PUSH_CAP else first[:PUSH_CAP - 1].rsplit(" ", 1)[0] + "…"
    draw = {}
    try:
        from bb import land
        draw = {"land": True} if land.missing(now, root) else {}
    except Exception as e:  # noqa: BLE001 - the hourly run draws it
        print(f"land left for the hourly run: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
    return {"ok": True, "do": "finish", "id": rid, "batch": str(batch), **draw,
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
        from bb import sweep
        if ph != "published" and not sweep.answered(fb.parent, str(rec.get("received_utc") or "")):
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
        quick = "" if bl and ph != "published" else rec.get("answer_md") or ""
        answer = head + ("\n\n" + bl if bl else "") + ("\n\n" + quick if quick else "")
        try:
            r = reply(run, rec["id"], answer[:ANSWER_CAP], now=now, root=root, links=[f"briefings:{rec['case']}"],
                      check=False, batch=batch, version=version, case=rec["case"])
        except (ValueError, KeyError, TypeError) as e:      # one bad record never holds up the others
            unreadable.append(f"{p.relative_to(root_)}: {type(e).__name__}")
            continue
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
