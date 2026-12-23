"""What a briefing is about, so the Briefings tab shows one row a subject (step 4 Q4, item 2.8): `subject` gives {id, title}
from the framed question. In order: the briefing it follows up, the plan it was asked for, K-ville's nights, else the place,
the kind of weather and the day it ends. Asking again in other words lands on the same row, because nothing reads the words.

A briefing's card carries it, and `card` (`ops/briefings/subjects`, hourly) lists every case's, for cards written before."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config

CARD = "ops/briefings/subjects"
WHAT = {"snow_depth_new": "snow", "ice_accretion": "ice", "precip_amount": "rain", "precip_type": "rain or snow", "wind_gust": "wind",
        "wind_speed": "wind", "visibility": "fog", "thunderstorm": "storms"}


def _at(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def short_place(name: str) -> str:
    """"Raleigh-Durham airport (KRDU)" -> "Raleigh-Durham", "Denver, CO" -> "Denver"."""
    return re.sub(r"\s+airport$", "", re.sub(r"\s*\(.*?\)", "", str(name or "")).split(",")[0].strip(), flags=re.I)


def span(start: datetime, end: datetime, tz: str) -> str:
    """"""
    z = ZoneInfo(tz)
    a, b = start.astimezone(z), (end - timedelta(seconds=1)).astimezone(z)
    if b.date() == a.date() or (b.date() - a.date()).days == 1 and a.hour >= 12 and end - start <= timedelta(hours=20):
        return f"{a:%a} {a.day} {a:%b}"
    return f"{a:%a} {a.day}" + ("" if a.month == b.month else f" {a:%b}") + f" to {b:%a} {b.day} {b:%b}"


def _what(ev: dict) -> str:
    if ev.get("variable") == "air_temperature":
        return "heat" if ev.get("statistic") == "max" else "cold"
    return WHAT.get(ev.get("variable"), "weather")


def _plan(p: dict) -> dict:
    name, kind = short_place((p.get("place") or {}).get("name") or p.get("name")), p.get("type")
    title = f"Flight to {short_place(p['to'].get('name'))}" if kind == "flight" and p.get("to") else \
        f"{name} flight" if kind == "flight" else f"{name} trip" if kind == "trip" else f"{str(p.get('what') or 'plan').capitalize()}, {name}"
    return {"id": p["id"], "title": f"{title} · {span(_at(p['start']), _at(p['end']), p.get('tz') or 'America/New_York')}"}


def subject(q: dict, root: Path | None = None, reg: dict | None = None, _seen: tuple = ()) -> dict | None:
    """{id, title} for one framed question (question.json); None when it has no event."""
    from bb import plans, seatlive
    root = root or config.ROOT
    evs, case = q.get("events") or [], str(q.get("case") or "")
    before = (seatlive.follows_of(case, root) or {}).get("case")
    if before and before not in _seen:
        try:
            return subject(json.loads((root / "cases" / before / "question.json").read_text()), root, reg, (*_seen, case))
        except (OSError, ValueError):
            pass
    if q.get("plan_id"):
        p = (plans.read_registry(root) if reg is None else reg).get(q["plan_id"])
        if p:
            return _plan(p)
    if not evs:
        return None
    place = short_place((evs[0].get("place") or {}).get("name"))
    if place.lower() == "k-ville":
        return {"id": "kville", "title": "K-ville nights"}
    tz = evs[0]["window"].get("tz") or "America/New_York"
    start, end = min(_at(e["window"]["start_utc"]) for e in evs), max(_at(e["window"]["end_utc"]) for e in evs)
    last, what = (end - timedelta(seconds=1)).astimezone(ZoneInfo(tz)).date(), _what(evs[0])
    slug = re.sub(r"[^a-z0-9]+", "-", f"{place} {what}".lower()).strip("-")
    return {"id": f"{slug}-{last:%Y%m%d}", "title": f"{place} {what} · {span(start, end, tz)}"}


_NAMED = re.compile(r"\s*(?:about|change) my plan (.+)", re.I | re.S)


def _titles(p: dict) -> list[str]:
    """How the app writes a plan's title into the Ask bar (planTitle in app/src/js/35-parts.js)."""
    def name(x):
        return re.sub(r" airport$", "", re.sub(r"\s*\([A-Z]{4}\)\s*", "", str((x or {}).get("name") or "")), flags=re.I).strip()
    a, b = name(p.get("place")), name(p.get("to"))
    what = str(p.get("what") or "").capitalize()
    return [t.lower() for t in ([f"{a} \u2192 {b}", f"To {b}"] if b else [a, f"To {a}", f"{what}: {a}", f"Outing: {a}", f"Event: {a}"]) if t]


def _named_plan(q: dict, reg: dict) -> str | None:
    """A question typed from a plan's own button starts "About my plan <title>:". Of two plans with one title, the first not over."""
    m = _NAMED.match(str(q.get("question") or ""))
    if not m:
        return None
    said, asked = m[1].lower(), _at(q["asked_utc"]) if q.get("asked_utc") else None
    hits = [p for p in reg.values() if p.get("status") == "active" and any(said.startswith(t + ":") for t in _titles(p))]
    hits.sort(key=lambda p: (bool(asked and _at(p["end"]) < asked), _at(p["start"])))
    return hits[0]["id"] if hits else None


def plans_of(q: dict, root: Path | None = None, reg: dict | None = None, _seen: tuple = ()) -> list[str]:
    """The plans this question is about, the best fit first: the one it was asked for or asked from, else every plan whose spot and
    dates it matches (a dinner during a trip is both), else those of the briefing it follows up. Its row on Briefings keeps
    its own title; each plan's page lists it."""
    from bb import plans, seatlive
    root = root or config.ROOT
    reg = plans.read_registry(root) if reg is None else reg
    if q.get("plan_id") in reg:
        return [q["plan_id"]]
    named = _named_plan(q, reg)
    c, fit = config.load("planpage")["attach"], {}
    for e in q.get("events") or []:
        at = e.get("place") or {}
        if at.get("lat") is None or at.get("lon") is None or short_place(at.get("name")).lower() == "k-ville":
            continue
        a, b = _at(e["window"]["start_utc"]), _at(e["window"]["end_utc"])
        for p in reg.values():
            if p.get("status") != "active":
                continue
            s, t = _at(p["start"]), _at(p["end"])
            shared, asked, long = (min(b, t) - max(a, s)).total_seconds(), (b - a).total_seconds(), (t - s).total_seconds()
            if shared <= 0 or asked <= 0 or long <= 0:
                continue
            if not any(x and x.get("lat") is not None and plans.distance_m(at, x) <= float(c["km"]) * 1000 for x in (p.get("place"), p.get("to"))):
                continue
            wide = asked > max(float(c["span_x"]) * long, 36 * 3600)
            if shared >= float(c["overlap"]) * asked or (shared >= float(c["overlap"]) * long and not wide):
                fit[p["id"]] = max(fit.get(p["id"], 0.0), shared / max(asked, long))
    out = sorted(fit, key=lambda i: -fit[i])
    if named:
        return [named, *(i for i in out if i != named)]
    if out:
        return out
    case = str(q.get("case") or "")
    before = (seatlive.follows_of(case, root) or {}).get("case")
    if before and before not in _seen:
        try:
            return plans_of(json.loads((root / "cases" / before / "question.json").read_text()), root, reg, (*_seen, case))
        except (OSError, ValueError):
            pass
    return []


def plan_of(q: dict, root: Path | None = None, reg: dict | None = None) -> str | None:
    return next(iter(plans_of(q, root, reg)), None)


def with_plan(q: dict, root: Path | None = None, reg: dict | None = None) -> dict | None:
    """"""
    s = subject(q, root, reg)
    try:
        ids = plans_of(q, root, reg)
    except Exception:  # noqa: BLE001 - an odd window leaves it off the plan's page, never off Briefings
        ids = []
    return dict(s, plan=ids[0], **({"plans": ids} if len(ids) > 1 else {})) if s and ids else s


def safe(q: dict, root: Path | None = None) -> dict:
    """{"subject": ...} for a card's payload, or {}: a briefing never waits on its row title."""
    try:
        s = with_plan(q, root)
    except Exception:  # noqa: BLE001
        s = None
    return {"subject": s} if s else {}


def card(now: datetime, root: Path, version: str | None = None, writer: str = "sweep") -> dict:
    """Every case's subject, for briefings whose own card has none."""
    from bb import plans
    reg, out = plans.read_registry(root), {}
    for f in sorted((root / "cases").glob("*/question.json")):
        try:
            s = with_plan(json.loads(f.read_text()), root, reg)
        except Exception:  # noqa: BLE001 - one odd case keeps its own row
            continue
        if s:
            out[f.parent.name] = s
    return cards.validate_card({
        "card_id": CARD, "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(days=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": {"subjects": out}})
