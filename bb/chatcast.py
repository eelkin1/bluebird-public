"""Two ways in:
- the desk's chat answer: `python -m bb.chat frame --id ID --run RUN [--file LINES.json]` (bb.chat);
- a question the page answered at once, from the cards: the page saves it in the app's `requests` collection (mode
  `instant`, with its lines) and the hourly watchdog frames it (`from_docs`).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config

PREFIX = "chat-"
RID = re.compile(r"q-[a-z0-9]{6,40}")


def is_chat(case: str) -> bool:
    return str(case).startswith(PREFIX)


def case_id(rid: str) -> str:
    return PREFIX + rid.removeprefix("q-")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _edge(text: str, tz: ZoneInfo, end: bool) -> datetime:
    """A local day (its midnight; the next one for an end) or a local time, as an aware time."""
    text = str(text)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        d = datetime.strptime(text, "%Y-%m-%d").date()
        return datetime.combine(d + timedelta(days=1) if end else d, time(0), tzinfo=tz)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", text):
        return datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=tz)
    raise ValueError(f"{'to' if end else 'from'} must be a local day (2026-12-22) or time (2026-12-22T18:00), not {text!r}")


def _day(t: datetime) -> str:
    return f"{t:%a} {t.day} {t:%b}"


def _clock(t: datetime) -> str:
    return f"{(t.hour % 12) or 12}{'' if not t.minute else f':{t.minute:02d}'} {'am' if t.hour < 12 else 'pm'}"


def _span(start: datetime, end: datetime, now_starts: bool) -> str:
    midnight = end.time() == time(0)
    last = end - timedelta(minutes=1)
    until = _day(last) if midnight else f"{_clock(end)} {_day(end)}"
    if now_starts:
        return f"from now through {until}"
    if start.time() == time(0) and midnight:
        return _day(start) if start.date() == last.date() else f"{_day(start)} to {until}"
    return f"{_clock(start)} {_day(start)} to {until}"


def _wording(what: str, over: float, place: str, span: str, cfg: dict) -> str:
    n = f"{over:g}"
    if what in ("snow", "rain"):
        if over == cfg["any_words"].get(what):
            return f"Any measurable {what} ({n} inch or more) in {place}, {span}"
        return f"{n} inch{'' if over == 1 else 'es'} of {what} or more in {place}, {span}"
    return {"low": f"A low of {n}°F or colder in {place}, {span}", "high": f"A high of {n}°F or warmer in {place}, {span}",
            "gust": f"A gust of {n} mph or more in {place}, {span}", "thunder": f"A thunderstorm in {place}, {span}"}[what]


def event(line: dict, n: int, now: datetime) -> dict:
    """One line as a framed event (schemas/question.json). Raises ValueError with what to fix."""
    from bb import units
    cfg = config.load("chatcast")
    if not isinstance(line, dict):
        raise ValueError("a line is an object with what, place, lat, lon, from and to")
    what = line.get("what")
    k = cfg["kinds"].get(what) if isinstance(what, str) else None
    if k is None:
        raise ValueError(f"what is one of {', '.join(cfg['kinds'])}, not {what!r}")
    over = line.get("over")
    over = cfg["default_over"].get(what) if over is None else over
    if what == "thunder":
        over = 1
    if isinstance(over, bool) or not isinstance(over, (int, float)):
        raise ValueError(f"{what} needs a number in `over` ({k['unit']})")
    if k["kind"] in ("length", "speed") and over <= 0:
        raise ValueError(f"`over` for {what} must be more than zero")
    place = " ".join(str(line.get("place") or "").split())[:60]
    try:
        lat, lon = float(line["lat"]), float(line["lon"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("a line needs the place's lat and lon") from None
    if not place or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("a line needs a place name and a real lat and lon")
    zone = str(line.get("tz") or cfg["tz"])
    try:
        tz = ZoneInfo(zone)
    except Exception:  # noqa: BLE001 - zoneinfo raises several kinds
        raise ValueError(f"unknown time zone {zone!r}") from None
    start, end = _edge(line.get("from"), tz, False), _edge(line.get("to"), tz, True)
    if end <= now:
        raise ValueError("those days are already over, so there is nothing to forecast")
    if end - now > timedelta(days=float(cfg["max_days"])):
        raise ValueError(f"those days are more than {cfg['max_days']} days away")
    began = start < now
    start = max(start, now.replace(second=0, microsecond=0))
    if end <= start:
        raise ValueError("`to` is before `from`")
    value = 1.0 if k["kind"] == "count" else float(units.to_si(over, k["unit"], k["kind"]))
    si = {"length": "m", "temperature": "K", "speed": "m s-1", "count": "1"}[k["kind"]]
    return {"id": f"E{n}", "place": {"kind": "point", "name": place, "lat": lat, "lon": lon},
            "variable": k["variable"], "statistic": k["statistic"],
            "threshold": {"op": k["op"], "units": si, "value": round(value, 6)}, "verifying_source": k["source"],
            "window": {"start_utc": _utc(start), "end_utc": _utc(end), "tz": zone},
            "wording": _wording(what, over, place, _span(start.astimezone(tz), end.astimezone(tz), began), cfg)}


def town(lat: float, lon: float) -> tuple[str, str] | None:
    """(town, state) the National Weather Service gives for the point; None outside the US or when it doesn't answer."""
    from bb import anyplace
    try:
        r = (anyplace.points_doc(lat, lon).get("relativeLocation") or {}).get("properties") or {}
        return (str(r["city"]), str(r["state"])) if r.get("city") and r.get("state") else None
    except Exception:  # noqa: BLE001 - no answer never stops a forecast
        return None


def checked(line: dict, where=None) -> dict:
    """"""
    if not isinstance(line, dict):
        return line
    name = " ".join(str(line.get("place") or "").split())
    try:
        got = (where or town)(float(line["lat"]), float(line["lon"]))
    except (KeyError, TypeError, ValueError):
        return line                    # `event` says what is wrong
    if not name or not got:
        return line
    city, state = got
    said = re.search(r",\s*([A-Z]{2})$", name)
    if said and said[1] != state:
        raise ValueError(f"those coordinates are near {city}, {state}, not in {name}: fix lat and lon")
    if city.lower() in name.lower():
        return line
    return {**line, "place": f"{re.sub(r',\s*[A-Z]{2}$', '', name)[:36]} (near {city}, {state})"[:60]}


def frame(rid: str, text: str, asked_utc: str, lines: list, run: str, now: datetime, root: Path | None = None) -> str:
    """Write the chat question's case (closed at once: no team convenes on it). Returns the case id. Framing the same
    request twice keeps the first. Raises ValueError with what to fix."""
    from bb import answers, case as bbcase
    root = root or config.ROOT
    if not RID.fullmatch(rid):
        raise ValueError(f"bad request id {rid!r}")
    cid = case_id(rid)
    cases = root / "cases"
    if (cases / cid / "question.json").is_file():
        return cid
    cfg = config.load("chatcast")
    if not isinstance(lines, list) or not lines:
        raise ValueError("no lines: name at least one thing he asked about")
    evs = [event(checked(x), i + 1, now) for i, x in enumerate(lines[: int(cfg["max_lines"])])]
    q = {"schema": "question.v1", "case": cid, "asked_utc": asked_utc, "question": text[:1000],
         "playbook": cfg["kinds"][lines[0]["what"]]["playbook"], "tier": "quick", "events": evs, "seat_questions": {}}
    answers.snap(q, now, root)
    try:
        bbcase.new_case(q, run, cases, now)
        bbcase.acquire(cid, run, cases, now)
        bbcase.set_phase(cid, "published", run, cases, now)
        bbcase.release(cid, run, cases, now)
    except bbcase.CaseError as e:
        raise ValueError(str(e)) from None
    return cid


def has_odds(case: str, root: Path) -> bool:
    for f in (root / "cases" / case / "data").glob("*.json"):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if d.get("command") == "bb pull --quick" and any(e.get("p") is not None for e in (d.get("data") or {}).get("events") or []):
            return True
    return False


def retry(now: datetime, root: Path, pull) -> list[dict]:
    """A saved question whose odds never loaded gets them in the next hourly run, for a day and only while its days
    aren't over (it used to stay at "no odds" for good"""
    out = []
    for q in sorted((root / "cases").glob(f"{PREFIX}*/question.json")):
        doc = json.loads(q.read_text())
        asked = datetime.fromisoformat(doc["asked_utc"].replace("Z", "+00:00"))
        ends = max(datetime.fromisoformat(e["window"]["end_utc"].replace("Z", "+00:00")) for e in doc["events"])
        if not timedelta(minutes=30) <= now - asked <= timedelta(days=1) or ends <= now or has_odds(doc["case"], root):
            continue
        if len(out) >= int(config.load("chatcast")["instant_per_hour"]):
            break
        try:
            pull(doc["case"])
            out.append({"id": "", "case": doc["case"], "retried": True})
        except Exception as e:  # noqa: BLE001 - next hour again
            out.append({"id": "", "case": doc["case"], "retried": True, "gap": f"{type(e).__name__}: {e}"[:160]})
    return out


def from_docs(docs: list[dict], run: str, now: datetime, root: Path | None = None, pull=None) -> list[dict]:
    """The page's instantly answered questions (mode `instant`) that aren't saved yet: frame each and pull its odds.
    One that can't be framed is saved with the reason, so the Scorecard can say why."""
    from bb import requests as bbreq
    root = root or config.ROOT
    if pull is None:
        from bb import quickpull
        def pull(cid):  # noqa: E306
            quickpull.run(cid)
    out = retry(now, root, pull)
    todo = [d for d in docs if d.get("mode") == "instant" and str(d.get("text") or "").strip()
            and RID.fullmatch(str(d.get("request_id"))) and not bbreq.find(d["request_id"], root)]
    for d in sorted(todo, key=lambda d: str(d.get("sent_utc")))[: int(config.load("chatcast")["instant_per_hour"])]:
        rid, text = d["request_id"], " ".join(str(d["text"]).split())[:bbreq.TEXT_CAP]
        sent = str(d.get("sent_utc") or "")
        sent = sent if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", sent) else _utc(now)
        try:
            cid = frame(rid, text, sent, d.get("forecast"), "r" + run[1:], now, root)
            fc = {"case": cid}
        except ValueError as e:
            fc = {"why": "Bluebird couldn't turn this into a forecast it can check.", "gap": str(e)[:200]}
        if "case" in fc:
            try:
                pull(fc["case"])
            except Exception as e:  # noqa: BLE001 - no odds: the Scorecard says so
                fc["gap"] = f"{type(e).__name__}: {e}"[:160]
        rec = {"schema": "request.v1", "id": rid, "door": "app", "action": "ask", "mode": "instant", "text": text,
               "sent_utc": sent, "received_utc": _utc(now), "done_utc": _utc(now), "status": "done", "run": run, "forecast": fc}
        p = bbreq.path_for(rid, sent, root)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        out.append({"id": rid, **fc})
    return out
