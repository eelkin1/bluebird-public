"""Run once an hour by the watchdog, after its own checks (bb.watchdog step `sweep`):

Every action is logged to ops/runs/sweep/<run>.jsonl (run-unique). Nothing here pushes.

    python -m bb.sweep run --run wYYYYMMDDTHHMMSSZ [--now UTC] [--no-commit] [--no-fire] [--batch PATH]
    python -m bb.sweep plan [--now UTC]          (what it would do; changes nothing)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, planhours, planpage  # noqa: E402

WRITER = "sweep"   # default only; a run writes every card under its own run id (one writer per batch)
LOG_DIR = "ops/runs/sweep"
FIRE = None        # tests set a fake: fn(task, text) -> dict; None = bb.fire.fire
COMMIT = None      # tests set a fake: fn(paths, message, run) -> bool; None = git commit + push via bb.dispatchnext
SKIP_CASE = re.compile(r"^(test-|smoke-|chat-)")


def settings() -> dict:
    return config.load("sweep")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime | None:
    try:
        return datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _read(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


# ---------------------------------------------------------------- reading the record

def history(root: Path) -> list[dict]:
    out = []
    for p in sorted((root / LOG_DIR).glob("*.jsonl")):
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return sorted(out, key=lambda r: r.get("at_utc", ""))


def asks(root: Path) -> dict[str, str]:
    """{case"""
    out: dict[str, str] = {}
    for p in (root / "requests").glob("*/q-*.json"):
        r = _read(p) or {}
        if r.get("case") and r.get("mode") in ("full", "live") and _parse(r.get("received_utc")):
            out[r["case"]] = max(out.get(r["case"], ""), r["received_utc"])
    return out


def answered(case_dir: Path, asked: str) -> bool:
    """Code has given its own answer on this case since `asked`."""
    fb = _read(case_dir / "fallback.json")
    return fb is not None and str(fb.get("at_utc") or "9") >= asked


def cases(root: Path) -> list[dict]:
    out, asked = [], asks(root)
    for q in sorted((root / "cases").glob("*/question.json")):
        cid = q.parent.name
        d, ph = _read(q), _read(q.parent / "phase.json") or {}
        if not d or SKIP_CASE.match(cid) or not _parse(d.get("asked_utc")):
            continue
        if d.get("night_desk"):   # K-ville night desk: ends at `assembled` by design, its number on the K-ville card,
            continue
        updated, ask = ph.get("updated_utc") or d["asked_utc"], asked.get(cid, "")
        out.append({"case": cid, "question": str(d.get("question") or ""), "asked_utc": d["asked_utc"], "ask_utc": ask,
                    "tier": ph.get("tier") or d.get("tier") or "", "phase": ph.get("phase") or "framed",
                    "updated_utc": updated if ph.get("phase") == "published" else max(updated, ask),
                    "fallback": answered(q.parent, ask)})
    return out


def stopped(root: Path, case: str) -> dict | None:
    """The case's newest desk run, when it is on record as having stopped: {at, reason}. A run that says it stopped needs
    no hour of waiting; one that vanished leaves nothing here and waits `stuck_minutes`."""
    p = _newest(root / "cases" / case, "runs/d*/desk_state.json")
    st = (_read(p) or {}) if p else {}
    if st.get("status") != "failed":
        return None
    try:
        at = datetime.strptime(p.parent.name, "d%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return {"at": at, "reason": str(st.get("reason") or "")}


def waited_on(root: Path) -> set[str]:
    """"""
    recs = (_read(p) or {} for p in (root / "requests").glob("*/q-*.json"))
    return {str(r["case"]) for r in recs if r.get("status") == "working" and r.get("case")}


def delivered(c: dict) -> bool:
    return c["phase"] == "published" or c["fallback"]


# ---------------------------------------------------------------- deciding

def plan(now: datetime, root: Path | None = None) -> list[dict]:
    """What to do this hour, in order: [{action: morning|rerun|fallback, case?, text?}]. Changes nothing."""
    root = root or config.ROOT
    cfg = settings()
    hist = history(root)
    acts = []
    tz = ZoneInfo(cfg["tz"])
    local = now.astimezone(tz)
    m = cfg.get("morning") or {}
    after, until = (time(*map(int, m.get(k, d).split(":"))) for k, d in (("after", "08:30"), ("until", "11:00")))
    from bb import morningbrief, triage
    brief = (triage.settings().get("runs") or {}).get("brief") or {}
    start = brief.get("from_date")
    mcase = morningbrief.case_id(now)
    if (start and local.date() >= date.fromisoformat(str(start)) and after <= local.time() <= until
            and not (root / "cases" / mcase / "question.json").is_file()
            and not any(h.get("action") == "morning" and h.get("case") == mcase for h in hist)):
        acts.append({"action": "morning", "case": mcase})
    stuck = timedelta(minutes=int(cfg["stuck_minutes"]))
    window = timedelta(hours=int(cfg["window_hours"]))
    waiting = waited_on(root)
    for c in cases(root):
        if delivered(c):
            continue
        last = _parse(c["updated_utc"]) or _parse(c["asked_utc"])
        old = now - last > window
        if old and c["case"] not in waiting:
            continue
        since = [h for h in hist if h.get("case") == c["case"] and h.get("at_utc", "") >= c["ask_utc"]]
        mine = [h for h in since if h.get("action") in ("rerun", "morning")]
        if any(h.get("action") == "fallback" and h.get("ok") for h in since):
            continue
        tried = (_parse(mine[-1].get("at_utc")) or now) if mine else None
        stop = stopped(root, c["case"])
        if stop and (tried and stop["at"] < tried or _utc(stop["at"]) < c["ask_utc"]):
            stop = None
        if not stop and now - last < stuck:
            continue
        if not old and not mine and c["tier"] in cfg["retry_tiers"] and not (stop and stop["reason"] in cfg["no_retry"]):
            acts.append({"action": "rerun", "case": c["case"], "text": f"case:{c['case']};tier:{c['tier']}"})
            continue
        if tried and not stop and mine[-1].get("ok") and now - tried < stuck:
            continue              # the re-run still has time
        acts.append({"action": "fallback", "case": c["case"]})
    return acts


# ---------------------------------------------------------------- the fallback briefing

def _newest(case_dir: Path, pattern: str) -> Path | None:
    hits = sorted(case_dir.glob(pattern), key=lambda p: p.parent.name[1:])
    return hits[-1] if hits else None


_PROMISE = re.compile(r"\bfull (?:team )?briefing\b|\bthe (?:full )?team(?: will\b|'ll\b| is\b)", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")                  # a mark with a space after it: "1.5 inches" is one sentence
_CLAUSE = re.compile(r"(; |, (?:and|so|but|while) | — )")


def _unpromised(sentence: str) -> str:
    """The sentence without the clauses that promise the team's work; "" when nothing else was in it."""
    if not _PROMISE.search(sentence):
        return sentence
    bits = _CLAUSE.split(sentence)                         # clause, joiner, clause, joiner, ...
    out = ""
    for i in range(0, len(bits), 2):
        if not _PROMISE.search(bits[i]):
            out += (bits[i - 1] if out else "") + bits[i]
    out = out.strip()
    return out and out[0].upper() + out[1:] + ("" if out[-1] in ".!?" else ".")


def _quick_text(p: Path) -> str:
    """"""
    text = p.read_text().replace(", the same start the full briefing uses", "")
    return "\n".join(" ".join(filter(None, map(_unpromised, _SENTENCE.split(ln)))) for ln in text.splitlines()).strip()


def fallback_card(case: str, now: datetime, root: Path, version: str | None = None, writer: str = WRITER
                  ) -> tuple[dict, dict]:
    """(card, fallback record): the case's Briefings card from what code already has."""
    from bb import briefing, render, subjects
    cfg = settings()["fallback"]
    cdir = root / "cases" / case
    q = _read(cdir / "question.json") or {}
    quick = _newest(cdir, "runs/i*/quick_take.md")      # the rendered one: `quick.md` still has {{ref}} codes for numbers
    if quick and ("{{" in quick.read_text() or not _quick_text(quick)):
        quick = None
    base_p = None
    for p in sorted(cdir.glob("runs/*/baseline.json"), key=lambda p: p.parent.name[1:], reverse=True):
        b = _read(p) or {}
        if any(e.get("p_base") is not None for e in b.get("events") or []):
            base_p = p
            break
    base = _read(base_p) if base_p else {}
    by = {e.get("event"): e for e in (base or {}).get("events") or []}
    evs = []
    for e in q.get("events") or []:
        pb = (by.get(e.get("id")) or {}).get("p_base")
        shown = None if pb is None else render.display_pct(pb)
        evs.append({"event": e.get("id"), "wording": e.get("wording"), "p_base": pb, "display_pct": shown,
                    "word": None if shown is None else render.word(shown), "basis": (by.get(e.get("id")) or {}).get("basis"),
                    "p_team": None, "scenarios": [], "sigma_move": None})
    if quick:
        source, body = "quick_take", _quick_text(quick)
    elif base_p:
        source = "baseline"
        lines = [f"- {e['wording']}: {e['word']} ({e['display_pct']}%)" for e in evs if e["display_pct"] is not None]
        body = "Code's baseline numbers (models only, no forecaster review):\n" + "\n".join(lines)
    else:
        source, body = "none", cfg["no_number"]
    label = cfg["label"] if source != "none" else cfg["no_number"]
    md = f"# {q.get('question', case)}\n\n*{label}*\n\n{body}\n"
    payload = {"case": case, "run_id": None, "question": q.get("question"), "playbook": q.get("playbook"),
               "tier": q.get("tier"), "status": "team_unfinished", "label": label, "words_only": source == "none",
               "bottom_line": briefing.bottom_line(md), "events": evs, "briefing_md": md, "fallback_source": source,
               "retry": {"text": q.get("question"), "mode": "quick"}, **subjects.safe({"case": case, **q}, root)}
    card = cards.validate_card({
        "card_id": f"briefings/{case}/latest", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=briefing.STALE_H)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": payload})
    rec = {"schema": "fallback.v1", "case": case, "at_utc": _utc(now), "source": source,
           "from": str((quick or base_p).relative_to(root)) if (quick or base_p) else None, "bottom_line": payload["bottom_line"]}
    return card, rec


def recent_fallbacks(now: datetime, root: Path, version: str | None = None, writer: str = WRITER) -> list[dict]:
    """Code's own answers published by the last hourly runs, written again"""
    from bb.requests import RESEND_MIN
    out, (young, old) = [], RESEND_MIN
    for c in cases(root):
        at = _parse((_read(root / "cases" / c["case"] / "fallback.json") or {}).get("at_utc")) if c["fallback"] else None
        if at and c["phase"] != "published" and timedelta(minutes=young) <= now - at <= timedelta(minutes=old):
            card, _ = fallback_card(c["case"], at, root, version, writer=writer)
            out.append(card)
    return out


# ---------------------------------------------------------------- app cards every hour

def unsent_briefings(now: datetime, root: Path) -> list[dict]:
    """"""
    from bb import briefing
    out = []
    for p in sorted((root / "cases").glob("*/runs/d*/desk_state.json")):
        try:
            at = datetime.strptime(p.parent.name, "d%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if now - at > timedelta(hours=float(settings()["resend_h"])) or (_read(p) or {}).get("card") != "failed":
            continue
        case, run = p.parts[-4], p.parent.name
        if _newest(root / "cases" / case, "runs/d*/desk_state.json") != p or not (p.parent / "briefing.md").is_file():
            continue
        try:
            out.append(briefing.card(case, run, now))
        except Exception:  # noqa: BLE001
            out.append(briefing.simple_card(case, run, now))
    return out


def schedule_card(now: datetime, root: Path, version: str | None = None, writer: str = WRITER) -> dict:
    from bb import morningbrief
    tz = ZoneInfo(settings()["tz"])
    local = now.astimezone(tz)
    nxt = datetime.combine(local.date(), time(7, 0), tzinfo=tz)
    if nxt <= now or (root / "cases" / morningbrief.case_id(now) / "question.json").is_file():
        nxt = datetime.combine(local.date() + timedelta(days=1), time(7, 0), tzinfo=tz)
    going = [{"case": c["case"], "question": c["question"][:160], "phase": c["phase"], "since_utc": c["updated_utc"]}
             for c in cases(root) if not delivered(c) and now - (_parse(c["updated_utc"]) or now)
             <= timedelta(hours=int(settings()["window_hours"]))]
    payload = {"next": [{"what": "Morning briefing", "at_utc": _utc(nxt)}], "in_progress": going}
    return cards.validate_card({
        "card_id": "ops/schedule/next", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": payload})


def landed_utc(case: str, root: Path) -> str | None:
    """When the case's briefing was first published (phase history), else None."""
    ph = _read(root / "cases" / case / "phase.json") or {}
    for h in ph.get("history") or []:
        if h.get("phase") == "published" and _parse(h.get("at_utc")):
            return h["at_utc"]
    return ph.get("updated_utc") if ph.get("phase") == "published" and _parse(ph.get("updated_utc")) else None


def promise_utc(c: dict) -> datetime | None:
    """Step 1 F2 1.10: when the briefing was promised. The morning briefing by `promise.morning` local time on its
    day; an asked briefing `promise.minutes[tier]` after asking; any other tier promises nothing."""
    from bb import morningbrief
    pr = settings().get("promise") or {}
    if c["case"].startswith("morning-"):
        tz = ZoneInfo(settings()["tz"])
        try:
            day = datetime.strptime(c["case"][len("morning-"):], "%Y%m%d").date()
        except ValueError:
            return None
        return datetime.combine(day, time(*map(int, str(pr.get("morning", "07:00")).split(":"))), tzinfo=tz)
    mins = (pr.get("minutes") or {}).get(c["tier"])
    asked = _parse(c["asked_utc"])
    return asked + timedelta(minutes=int(mins)) if mins and asked else None


def late_minutes(promised: datetime, landed: datetime) -> int:
    """"""
    tz = ZoneInfo(settings()["tz"])
    a = promised.astimezone(tz).replace(second=0, microsecond=0)
    b = landed.astimezone(tz).replace(second=0, microsecond=0)
    return max(0, int((b - a).total_seconds() // 60))


def clock(t: datetime) -> str:
    t = t.astimezone(ZoneInfo(settings()["tz"]))
    return f"{t.hour % 12 or 12}:{t.minute:02d}"


def reliability(now: datetime, root: Path, days: int | None = None) -> dict:
    """Delivered, and on time against the promise (step 1 F2 1.10: "9 of 9 delivered" on a week when one morning
    briefing in four met 7:00 overstated). Only the team's published briefing counts as on time; code's own answer
    after the team didn't finish is delivered, never on time."""
    days = days or int(settings()["reliability_days"])
    since = now - timedelta(days=days)
    stuck = timedelta(minutes=int(settings()["stuck_minutes"]))
    due = [c for c in cases(root) if since <= (_parse(c["asked_utc"]) or now) and
           (delivered(c) or now - (_parse(c["updated_utc"]) or now) >= stuck)]
    ok = [c for c in due if c["phase"] == "published"]
    fb = [c for c in due if c["fallback"] and c["phase"] != "published"]
    n, m = len(ok) + len(fb), len(due)
    promised, late = [], []
    for c in due:
        p = promise_utc(c)
        if p is None:
            continue
        promised.append(c["case"])
        landed = _parse(landed_utc(c["case"], root) or "") if c["phase"] == "published" else None
        mins = late_minutes(p, landed) if landed else None
        if mins is None or mins > 0:
            late.append({"case": c["case"], "promise_utc": _utc(p), "landed_utc": _utc(landed) if landed else None,
                         "late_min": mins})
    on_time = len(promised) - len(late)
    line = f"Briefings delivered: {n} of {m} in the last {days} days" + (
        f" ({len(fb)} by code after the team didn't finish)" if fb else "")
    if promised:
        line += "; all on time" if not late else f"; {on_time} of {len(promised)} on time"
    line += "."
    return {"days": days, "delivered": n, "due": m, "team": len(ok), "fallback": len(fb), "line": line,
            "promised": len(promised), "on_time": on_time, "late": late,
            "missed": [c["case"] for c in due if not delivered(c)]}


def late_words(late: list[dict], root: Path, shown: int = 3) -> str:
    """"""
    rows = []
    for x in sorted(late, key=lambda x: x["promise_utc"], reverse=True):
        q = _read(root / "cases" / x["case"] / "question.json") or {}
        day = _parse(x["promise_utc"]).astimezone(ZoneInfo(settings()["tz"]))
        name = "Morning briefing" if x["case"].startswith("morning-") else f"“{str(q.get('question') or 'A briefing')[:60]}”"
        rows.append(f"{name}, {day:%a} {day.day} {day:%b}: " + (f"{_mins(x['late_min'])} late" if x["late_min"] else "the team didn't finish"))
    return ". ".join(rows[:shown] + ([f"And {len(rows) - shown} more"] if len(rows) > shown else [])) + ("." if rows else "")


def reliability_card(now: datetime, root: Path, version: str | None = None, writer: str = WRITER) -> dict:
    return cards.validate_card({
        "card_id": "ops/reliability/week", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": reliability(now, root)})


def where_card(now: datetime, root: Path, version: str | None = None, writer: str = WRITER) -> dict:
    """`now/where/here` (level R1 seg 8)"""
    from bb import setwhere
    return cards.validate_card({
        "card_id": "now/where/here", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": setwhere.payload(now, root=root)})


DIGEST_KINDS = ("briefing", "briefing_fallback", "push", "plan_added", "reply", "setting")
DIGEST_HOURS = 48
DIGEST_MAX = 30


_PLAN_RE = re.compile(r"^Plan saved \((\w+), from ([\w,]+)\): (.*), (\S+) to (\S+)$")
_PUSH_RE = re.compile(r"^Push \((\w+), (\w+)\): (.*)$", re.S)
_REPLY_RE = re.compile(r'^Replied \((\w+)\) "(.*?)": (.*)$', re.S)


def _day(iso: str) -> str:
    t = _parse(iso)
    if not t:
        return iso
    t = t.astimezone(ZoneInfo(settings()["tz"]))
    return f"{t:%a} {t.day} {t:%b}"


def _first_line(md: str) -> str:
    """The answer's first sentence-bearing line, without markdown marks."""
    for ln in md.splitlines():
        ln = re.sub(r"[*_`#>]+", "", ln).strip()
        if ln and ln.lower() != "the full briefing is ready.":
            return ln
    return ""


def plain_event(r: dict) -> str:
    """Step 1 F2 1.2: the Recent list in plain words. The Record keeps its own wording; this only rewords what the
    page shows. Anything that doesn't match a known shape is shown as recorded."""
    kind, text = r.get("kind"), str(r.get("text", ""))
    if kind == "briefing" and text.startswith("Briefing published: "):
        return "Briefing ready: " + text[len("Briefing published: "):]
    if kind == "briefing_fallback" and ": " in text:
        return "Short answer ready (models only, no forecasters): " + text.split(": ", 1)[1]
    if kind == "plan_added" and (m := _PLAN_RE.match(text)):
        typ, src, where, a, b = m.groups()
        frm = "your calendar" if "calendar" in src else "chat" if "chat" in src else src
        days = _day(a) if _day(a) == _day(b) else f"{_day(a)} to {_day(b)}"
        return f"New {typ} from {frm}: {where}, {days}"
    if kind == "push" and (m := _PUSH_RE.match(text)):
        return ("Push sent: " if m[2] == "sent" else f"Push not sent ({m[2]}): ") + m[3]
    if kind == "reply" and (m := _REPLY_RE.match(text)):
        head = "Answered" if m[1] == "done" else "Working on" if m[1] == "working" else f"Reply ({m[1]}) to"
        first = _first_line(m[3])
        return f"{head} “{m[2]}”" + (f": {first}" if first else "")
    return text


def _overtaken(r: dict, root: Path) -> bool:
    """A note that a briefing had trouble, when that briefing is in the app"""
    refs = r.get("refs") or {}
    trouble = r["kind"] == "briefing_fallback" or (r["kind"] == "push" and (
        str(r.get("text")).startswith("Push (briefing_failed,") or
        re.match(r"Push \(briefing_ready, (?!sent)", str(r.get("text")))))
    if not trouble or not refs.get("case"):
        return False
    return (_read(root / "cases" / refs["case"] / "phase.json") or {}).get("phase") == "published"


def digest_card(now: datetime, root: Path, version: str | None = None, writer: str = WRITER) -> dict:
    """`now/digest/latest` (level R1 seg 9): what Bluebird did in the last two days, newest first. The page
    shows "since you last looked" by filtering on at_utc against its own last visit; `since_hour` counts the last
    hour for the Dashboard Editor."""
    from bb import memory
    since = _utc(now - timedelta(hours=DIGEST_HOURS))
    rows = sorted((r for r in memory.iter_records("events", root)
                   if r.get("kind") in DIGEST_KINDS and since <= r.get("at_utc", "") <= _utc(now) and not _overtaken(r, root)),
                  key=lambda r: r["at_utc"], reverse=True)
    hour = _utc(now - timedelta(hours=1))
    items = [{"at_utc": r["at_utc"], "kind": r["kind"], "text": plain_event(r)[:300], "refs": r.get("refs") or {}}
             for r in rows[:DIGEST_MAX]]
    payload = {"hours": DIGEST_HOURS, "items": items, "since_hour": sum(r["at_utc"] > hour for r in rows),
               "more": max(0, len(rows) - DIGEST_MAX)}
    return cards.validate_card({
        "card_id": "now/digest/latest", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": payload})


def _last_fire(root: Path) -> dict | None:
    best = None
    for p in sorted((root / "ops" / "runs" / "fires").glob("*.jsonl")):
        for line in p.read_text().splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("task") == "desk-briefing" and (best is None or d.get("utc", "") >= best.get("utc", "")):
                best = d
    for h in history(root):
        if h.get("action") in ("rerun", "morning") and h.get("text") and (best is None or h["at_utc"] >= best.get("utc", "")):
            best = {"utc": h["at_utc"], "ok": h.get("ok"), "status": h.get("status"), "error": h.get("error")}
    return best


def _brief_due(day: date) -> bool:
    from bb import triage
    start = ((triage.settings().get("runs") or {}).get("brief") or {}).get("from_date")
    return bool(start) and day >= date.fromisoformat(str(start))


def _mins(n: int) -> str:
    return f"{n} minute{'s' if n != 1 else ''}" if n < 90 else f"{n // 60} h {n % 60:02d} min"


def health(now: datetime, root: Path, findings: list[dict] | None = None, weather_ok: bool | None = None,
           lock: dict | None = None) -> dict:
    """`ops/health/now` (level R1 seg 9): the desk's state in a few plain items, and one pill: "Desk OK" or
    "Desk: N issues". Code words every item; nothing here pushes."""
    from bb import morningbrief
    items = []

    def add(key, ok, title, detail=""):
        items.append({"key": key, "ok": bool(ok), "title": title, "detail": detail})
    paused = (root / "ops" / "PAUSE").exists()
    add("paused", not paused, "Bluebird is paused" if paused else "Running", "ops/PAUSE is in the repository" if paused else "")
    f = [d for d in findings or []]
    add("runs", not f, "No scheduled run missed or failed" if not f else f"{len(f)} scheduled run{'s' if len(f) != 1 else ''} missed, failed or had a problem",
        "; ".join(str(d.get("what") or d.get("run")) for d in f)[:200])
    mc = root / "cases" / morningbrief.case_id(now)
    local = now.astimezone(ZoneInfo(settings()["tz"]))
    ph = (_read(mc / "phase.json") or {}).get("phase")
    promised = promise_utc({"case": mc.name, "tier": "", "asked_utc": ""})
    if (mc / "fallback.json").is_file() and ph != "published":
        add("morning", False, "This morning's briefing: the team didn't finish; code's answer is up")
    elif ph == "published":
        landed = _parse(landed_utc(mc.name, root) or "")
        mins = late_minutes(promised, landed) if landed and promised else None
        if mins is None:
            add("morning", True, "This morning's briefing is out")
        elif mins == 0:
            add("morning", True, f"This morning's briefing landed {clock(landed)}, on time")
        else:
            add("morning", False, f"This morning's briefing landed {clock(landed)}, {_mins(mins)} late",
                f"promised by {clock(promised)}")
    elif ph:
        if promised and now > promised:
            add("morning", False, f"This morning's briefing is late: still being written at {clock(now)}",
                f"promised by {clock(promised)}; at {ph}")
        else:
            add("morning", True, "This morning's briefing is being written", f"at {ph}")
    elif local.hour >= 9 and _brief_due(local.date()):
        why = [h for h in history(root) if h.get("action") == "morning" and h.get("case") == mc.name]
        if why and why[-1].get("why"):
            add("morning", True, "No morning briefing today", str(why[-1]["why"])[:160])
        elif why:
            add("morning", False, "This morning's briefing couldn't start", str(why[-1].get("error"))[:160])
        elif local.time() > time(*map(int, (settings().get("morning") or {}).get("until", "11:00").split(":"))):
            add("morning", False, "This morning's briefing is missing")
    r = reliability(now, root)
    recent = {c["case"] for c in cases(root) if (_parse(c["asked_utc"]) or now) >= now - timedelta(hours=24)} - {mc.name}
    add("delivered", not recent & set(r["missed"]), r["line"], late_words(r["late"], root))
    fire = _last_fire(root)
    if fire and not fire.get("ok"):
        add("start", False, "The last full briefing couldn't start",
            f"HTTP {fire.get('status')}: {fire.get('error')}" if fire.get("status") else str(fire.get("error")))
    if lock:     # the lock (step 2 L1): "K-ville locked", or what changed
        add("lock", not (lock.get("blocked") or lock.get("night_desk_blocked")), lock.get("say", ""))
    if weather_ok is not None:
        add("weather", weather_ok, "Weather now is current" if weather_ok else "Weather now has no next hours: the forecast sources didn't answer")
    bad = [i for i in items if not i["ok"]]
    return {"ok": not bad, "pill": "Desk OK" if not bad else f"Desk: {len(bad)} issue{'s' if len(bad) > 1 else ''}",
            "items": items}


def health_card(now: datetime, root: Path, findings=None, weather_ok=None, version: str | None = None,
                writer: str = WRITER, lock: dict | None = None) -> dict:
    return cards.validate_card({
        "card_id": "ops/health/now", "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": health(now, root, findings, weather_ok, lock)})


PLAN_PAGE = planpage.fetch        # tests set a fake: the Weather Service's days and warnings for a plan's own page
PLAN_HOURS = planhours.fetch      # tests set a fake: the National Weather Service hourly forecast for a plan's hours
WEATHER = None     # tests set a fake getter; None = bb.nowwx.http_get (live runs only)


# ---------------------------------------------------------------- doing it

def _fire(text: str) -> dict:
    if FIRE is not None:
        return FIRE("desk-briefing", text)
    from bb import fire
    try:
        return fire.fire("desk-briefing", text)
    except Exception as e:  # noqa: BLE001 - a refused fire becomes a logged failure, then the fallback
        return {"ok": False, "status": None, "error": f"{type(e).__name__}: {str(e)[:160]}"}


def _commit(paths: list[str], message: str, run: str) -> bool:
    if COMMIT is not None:
        return COMMIT(paths, message, run)
    from bb.dispatchnext import _run as run_mod
    code, _ = run_mod("commit", ["-m", message, "--branch", "main", "--run", run, "--slot", run, *paths])
    return code == 0


def run(now: datetime, run_id: str, root: Path | None = None, batch: Path | None = None, *,
        no_commit: bool = False, no_fire: bool = False, version: str | None = None,
        findings: list[dict] | None = None, weather: bool = True, act: bool = True) -> dict:
    root = root or config.ROOT
    batch = batch or root / "out" / "sweep_batch.json"
    batch.unlink(missing_ok=True)
    log = root / LOG_DIR / f"{run_id}.jsonl"
    done: list[dict] = []

    def note(rec: dict) -> None:
        rec = {"at_utc": _utc(now), "run": run_id, **rec}
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        done.append(rec)

    def do(act: dict) -> None:
        if act["action"] == "morning":
            from bb import morningbrief
            code, out = morningbrief.start(now, root)
            if not out.get("fire"):
                note({"action": "morning", "case": act["case"], "ok": False, "why": out.get("why")})
                return
            committed = no_commit or _commit([f"cases/{act['case']}/"], f"Sweep {run_id}: frame {act['case']}", run_id)
            res = _fire(out["fire"]) if committed and not no_fire else {"ok": False, "error": "not fired"}
            note({"action": "morning", "case": act["case"], "text": out["fire"], "ok": bool(res.get("ok")),
                  "status": res.get("status"), "error": res.get("error"), "session_url": res.get("session_url")})
        elif act["action"] == "rerun":
            res = {"ok": False, "error": "not fired"} if no_fire else _fire(act["text"])
            note({"action": "rerun", "case": act["case"], "text": act["text"], "ok": bool(res.get("ok")),
                  "status": res.get("status"), "error": res.get("error"), "session_url": res.get("session_url")})
        else:
            card, rec = fallback_card(act["case"], now, root, version, writer=run_id)
            cards.write_json(root / "cases" / act["case"] / "fallback.json", rec | {"run": run_id})
            cards.add_to_batch(batch, card)
            note({"action": "fallback", "case": act["case"], "ok": True, "source": rec["source"]})

    for a in plan(now, root) if act else []:         # an early run (bb.earlyrun) leaves briefings to the scheduled one
        try:
            do(a)
        except Exception as e:  # noqa: BLE001 - one bad case never stops the others, or the hour's cards
            note({"action": a["action"], "case": a["case"], "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    from bb import requests as bbreq
    try:
        for c in recent_fallbacks(now, root, version, writer=run_id):
            cards.add_to_batch(batch, c)
    except Exception as e:  # noqa: BLE001
        done.append({"action": "fallback_again", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    for c in unsent_briefings(now, root):                     # finished, but its card never reached the app
        cards.add_to_batch(batch, c)
    settled = bbreq.settle(run_id, now, root, batch=batch, version=version)["settled"]
    for c in bbreq.recent_cards(run_id, now, root, version):      # an answer whose card never reached the app
        cards.add_to_batch(batch, c)
    cards.add_to_batch(batch, schedule_card(now, root, version, writer=run_id))   # one batch, one writer:
    cards.add_to_batch(batch, reliability_card(now, root, version, writer=run_id))  # the run (as bb.requests)
    from bb import subjects
    try:                                                 # step 4 Q4: one row a subject on Briefings
        cards.add_to_batch(batch, subjects.card(now, root, version, writer=run_id))
    except Exception as e:  # noqa: BLE001 - the list then shows each briefing on its own
        done.append({"action": "subjects", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    cards.add_to_batch(batch, where_card(now, root, version, writer=run_id))
    from bb import memory, nowwx
    try:
        memory.backfill(run_id, root)        # keep the Record's events current (idempotent)
    except Exception as e:  # noqa: BLE001 - the digest is shown from what's there
        done.append({"action": "backfill", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    cards.add_to_batch(batch, digest_card(now, root, version, writer=run_id))
    wok = None
    if weather:
        try:
            wc = nowwx.card(now, root, WEATHER, version, writer=run_id)
        except Exception:  # noqa: BLE001
            wc = None
        wok = bool(wc and wc["payload"].get("model"))    # the reading alone has no next hours
        if wc:
            cards.add_to_batch(batch, wc)
        from bb import localcast
        try:
            for c in localcast.build(now, run_id, root, version):
                cards.add_to_batch(batch, c)
        except Exception as e:  # noqa: BLE001 - tried again next hour
            done.append({"action": "local", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    from bb import lockstate
    cards.add_to_batch(batch, health_card(now, root, findings, wok, version, writer=run_id, lock=lockstate.state(root)))
    from bb import datastatus
    try:                                                 # level RD: model runs held vs published, desk last ran
        cards.add_to_batch(batch, datastatus.card(now, root, version, writer=run_id))
    except Exception as e:  # noqa: BLE001 - the status card never stops the sweep
        done.append({"action": "datastatus", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    from bb import wants
    try:
        # segment 11: plans against wants, with the hourly forecast for each plan's own hours
        for c in wants.plan_cards(now, root, version, writer=run_id, hours=PLAN_HOURS if weather else None):
            cards.add_to_batch(batch, c)
    except Exception as e:  # noqa: BLE001 - plan cards never stop the sweep
        done.append({"action": "plans", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    try:
        for c in planpage.page_cards(now, root, version, writer=run_id, fetch=PLAN_PAGE if weather else None):
            cards.add_to_batch(batch, c)
    except Exception as e:  # noqa: BLE001
        done.append({"action": "plan_pages", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    from bb import plans
    try:
        cards.add_to_batch(batch, plans.asks_card(run_id, now, root, version=version))
    except Exception as e:  # noqa: BLE001
        done.append({"action": "plan_asks", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    from bb import pack
    try:                                                # segment 17: the core card and "What Bluebird knows",
        for c in pack.build_cards(run_id, now, root, version):
            cards.add_to_batch(batch, c)
    except Exception as e:  # noqa: BLE001
        done.append({"action": "pack", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    from bb import deskroom, scoretab
    for case, drun in deskroom.due(root, now):         # segment 12: desk rooms the publish step didn't write
        try:
            cards.add_to_batch(batch, deskroom.card(case, drun, now, root, version, writer=run_id))
            note({"action": "desk_room", "case": case, "desk_run": drun, "ok": True})
        except Exception as e:  # noqa: BLE001 - one bad run never stops the sweep
            note({"action": "desk_room", "case": case, "desk_run": drun, "ok": False,
                  "error": f"{type(e).__name__}: {str(e)[:120]}"})
    if scoretab.due(now, root):                         # segment 12: the Scorecard tab, once a day
        try:
            for c in scoretab.all_cards(now, root, version, writer=run_id):
                cards.add_to_batch(batch, c)
            note({"action": "scorecard", "ok": True})
        except Exception as e:  # noqa: BLE001
            done.append({"action": "scorecard", "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    return {"actions": done, "settled": [s["id"] for s in settled], "batch": str(batch),
            "reliability": reliability(now, root)["line"], "log": str(log.relative_to(root)) if log.exists() else None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.sweep", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--run", required=True)
    r.add_argument("--now")
    r.add_argument("--batch")
    r.add_argument("--no-commit", action="store_true")
    r.add_argument("--no-fire", action="store_true")
    p = sub.add_parser("plan")
    p.add_argument("--now")
    a = ap.parse_args(argv)
    now = _parse(a.now) if a.now else datetime.now(timezone.utc)
    if a.cmd == "plan":
        print(json.dumps({"plan": plan(now), "reliability": reliability(now, config.ROOT)["line"]}, indent=1))
        return 0
    out = run(now, a.run, batch=Path(a.batch) if a.batch else None, no_commit=a.no_commit, no_fire=a.no_fire)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
