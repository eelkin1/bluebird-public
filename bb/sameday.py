"""- high   the day's high as its 10, 50 and 90% points, kelvin
- rest   the chance of 0.01 inch or more from the next full hour to 00Z (7 pm in New York in winter, 8 pm in summer)
- next3  the same for the next three full hours; never more than `rest`

    python -m bb.sameday "42.36,-71.06"      what it says there now, switched on or not
"""

from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime, timedelta, timezone

from bb import config, engine, usmap

UTC = timezone.utc
KINDS = ("high", "rest", "next3")
_KEPT: dict = {}


def cfg() -> dict:
    return config.load("sameday")


def on(what: str) -> bool:
    """what: "high" or "rain"."""
    return cfg()["switches"].get(what) is True


def name(day: date, moment: int) -> str:
    return f"today/{day:%Y%m%d}-{moment}.json"


def newest(now: datetime, store=None) -> tuple[dict | None, str | None]:
    """(the newest numbers made today by `now`, why not). Fetched once in the engine's `keep_s`; a failure is remembered as long."""
    k = _KEPT.get("file")
    if store is None and k and time.monotonic() - k[0] < float(engine.cfg()["keep_s"]):
        return engine._young(k[1], now, k[2])
    doc, why = None, None
    try:
        from bb.enginestore import Store, aside
        s = store or Store(aside("read"))
        t = s.tip()
        files = sorted(s.names(f"today/{now.astimezone(UTC) - timedelta(hours=6):%Y%m%d}-", t)) if t else []       # the day ends at 06Z
        doc = json.loads(s.read(files[-1:], t)[files[-1]]) if files else None
        why = None if doc else "nothing made yet today"
    except Exception as e:  # noqa: BLE001 - the simpler number stands
        why = f"its file couldn't be read ({type(e).__name__})"
    if store is None:
        _KEPT["file"] = (time.monotonic(), doc, why)
    return engine._young(doc, now, why)


def until(doc: dict, kind: str) -> datetime:
    """When a number is too old to stand: the next moment's is due, or the hours it speaks of are over."""
    d0, n, M = datetime.fromisoformat(doc["day"]).replace(tzinfo=UTC), int(doc["moment"]), cfg()["moments"]
    if n == len(M) - 1:
        return d0 + timedelta(hours=30 if kind == "high" else 24)
    h, m = map(int, M[n + 1].split(":"))
    end = d0 + timedelta(hours=h, minutes=m + int(cfg()["stands_min"]))
    return min(end, engine._t(doc["hours"]["next3"][0]) + timedelta(hours=1)) if kind == "next3" else end


def look(kind: str, lat: float, lon: float, now: datetime, doc: dict | None = None) -> tuple[object, str | None]:
    """(today's number for one place, None) or (None, why not). Kelvin and shares."""
    from bb import townlive
    if townlive.kville(lat, lon):
        return None, "K-ville has its own number"
    if usmap.state(lat, lon) is None:
        return None, "outside the lower 48"
    if doc is None:
        doc, why = newest(now)
        if doc is None:
            return None, why
    if now >= until(doc, kind):
        return None, "its newest number is too old"
    p = min(doc["places"], key=lambda p: engine._km(lat, lon, p["lat"], p["lon"]), default=None)
    if p is None or engine._km(lat, lon, p["lat"], p["lon"]) > float(cfg()["match_km"]):
        return None, "this place wasn't among today's"
    if kind != "high" and p["ground"] == "valley":
        return None, "its chance of rain is unproven in valleys"
    v = p.get(kind)
    return (v, None) if v is not None else (None, doc.get("why", {}).get(kind) or (p.get("why") or {}).get(kind) or "no number")


def high(lat: float, lon: float, day: date, now: datetime) -> tuple[list | None, str | None]:
    """Today's high there, when `day` is today. (None, None): switched off, or another day."""
    if not on("high") or day != (now.astimezone(UTC) - timedelta(hours=6)).date():
        return None, None
    return look("high", lat, lon, now)


def hours(doc: dict, kind: str) -> tuple[datetime, datetime]:
    a, b = doc["hours"][kind]
    return engine._t(a), engine._t(b)


def rest_of(lat: float, lon: float, day: date, now: datetime) -> tuple[float | None, tuple[datetime, datetime] | None]:
    """(the chance for the rest of today, its hours), for the day list; (None, None) where today's number stands."""
    if not on("rain") or day != (now.astimezone(UTC) - timedelta(hours=6)).date():
        return None, None
    doc = newest(now)[0]
    p = look("rest", lat, lon, now, doc)[0] if doc else None
    return (None, None) if p is None else (p, hours(doc, "rest"))


def rain(ev, now: datetime) -> dict | None:
    """What the pull keeps for a question about any rain in the rest of today or the next three hours: {"p", "day", "hours"}. None: not its question,
    switched off, or no number, and then today's rule stands."""
    if not on("rain") or ev.kind != "precip_total" or ev.op not in (">=", ">") or abs(ev.threshold - engine.cfg()["rain_in"]["rain"] * 0.0254) >= 2e-5:
        return None
    doc, slack = newest(now)[0], timedelta(hours=float(cfg()["window_slack_h"]))
    if doc is None:
        return None
    fits = [(abs(ev.end - b) + abs(ev.start - a), k) for k in ("rest", "next3") for a, b in [hours(doc, k)] if abs(ev.end - b) <= slack and abs(max(ev.start, now) - max(a, now)) <= slack]
    if not fits:
        return None
    k = min(fits)[1]
    p, _ = look(k, ev.lat, ev.lon, now, doc)
    return None if p is None else {"p": p, "day": doc["day"], "hours": doc["hours"][k]}


def main(argv: list[str] | None = None) -> int:
    lat, lon = (float(v) for v in (argv or sys.argv[1:])[0].split(","))
    now = datetime.now(UTC)
    doc, why = newest(now)
    print(f"Switches: {cfg()['switches']}. " + (why or f"Moment {doc['moment']} of {doc['day']}, made {doc['made']}."))
    for k in KINDS if doc else ():
        v, why = look(k, lat, lon, now, doc)
        print(f"{k:5}", why or (" / ".join(f"{(q - 273.15) * 1.8 + 32:.0f}" for q in v) + " °F" if k == "high" else f"{100 * v:.0f}% from {doc['hours'][k][0]} to {doc['hours'][k][1]}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
