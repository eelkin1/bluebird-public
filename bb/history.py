"""A history-based starting number for any event window (level 3.5 long-range fix L2, JC-86).

For a framed event at a place with an official daily record (ACIS), the share of past years in
which the same calendar window met the event: snowfall summed over the window's local days for
snow totals, the lowest (highest) daily temperature for temperature events. The most recent
`years` complete years only (config/events.yaml `history`), so it tracks today's climate, not the
1950s. Whole local days only: the window's first and last local dates are both counted.

It is the baseline only when no model reaches the window (`basis: history`); otherwise it is shown
beside the model number as "in a typical year". Never fitted, never moved by code.

    entry, gaps = history.event_entry(ev_json, ev)    # {"p", "years", "hits", "first_year", ...}
"""
from __future__ import annotations

import json
import math
import statistics
from datetime import date, datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from bb import config, net

IN_TO_M = 0.0254
COUNT_DAYS = 7
KINDS = {"snow_total": "snow", "precip_total": "pcpn", "temp_min": "mint", "temp_max": "maxt"}


def _cfg() -> dict:
    return config.load("events")["history"]


def acis_id(ev_json: dict, lat: float, lon: float) -> str | None:
    """The ACIS id of the event's station (by ASOS id), else of the nearest listed place within
    `max_km`."""
    places = config.load("places")["places"]
    st = str(ev_json.get("place", {}).get("station", "")).upper()
    for key, p in places.items():
        if p.get("acis") and st and st in {str(p.get("asos", "")).upper(), "K" + str(p.get("asos", "")).upper(),
                                           key.upper()}:
            return p["acis"]
    best, best_km = None, float(_cfg()["max_km"])
    for p in places.values():
        if not p.get("acis"):
            continue
        km = 6371 * math.dist((math.radians(lat), math.radians(lon) * math.cos(math.radians(lat))),
                              (math.radians(p["lat"]), math.radians(p["lon"]) * math.cos(math.radians(lat))))
        if km <= best_km:
            best, best_km = p["acis"], km
    return best


def local_days(start: datetime, end: datetime, tz: str) -> tuple[date, date]:
    """First and last local calendar dates the window touches (an end exactly at midnight
    belongs to the day before)."""
    z = ZoneInfo(tz)
    a = start.astimezone(z)
    b = (end - timedelta(seconds=1)).astimezone(z)
    return a.date(), b.date()


def shifted(d0: date, d1: date, year_offset: int) -> tuple[date, date] | None:
    """The same calendar window `year_offset` years earlier"""
    def mv(d: date) -> date:
        y = d.year - year_offset
        try:
            return d.replace(year=y)
        except ValueError:
            return d.replace(year=y, day=28)
    return mv(d0), mv(d1)


def acis_url(sid: str, elem: str, start: date, end: date) -> str:
    params = json.dumps({"sid": sid, "sdate": start.isoformat(), "edate": end.isoformat(), "elems": elem},
                        separators=(",", ":"))
    return "https://data.rcc-acis.org/StnData?params=" + quote(params)


def parse(text: str, elem: str) -> dict[str, float | None]:
    """{date: value in SI} from an ACIS StnData reply; T (trace) is 0, M/S/blank missing."""
    out = {}
    for d, v in json.loads(text)["data"]:
        v = str(v).strip()
        if v in ("M", "", "S"):
            out[d] = None
            continue
        x = 0.0 if v == "T" else float(v.rstrip("AS"))
        out[d] = x * IN_TO_M if elem in ("snow", "pcpn") else round((x - 32) * 5 / 9 + 273.15, 3)
    return out


def score(daily: dict[str, float | None], ev, d0: date, d1: date, years: int, max_missing: int) -> dict:
    """Hits over the `years` most recent past windows (1, 2, ... years earlier; a window may be at
    most a year long, so every shifted window is already over)."""
    elem = KINDS[ev.kind]
    rows = []
    off = 1
    while len(rows) < years and off <= years + 10:
        a, b = shifted(d0, d1, off)
        off += 1
        vals = [daily.get((a + timedelta(days=i)).isoformat()) for i in range((b - a).days + 1)]
        miss = sum(1 for v in vals if v is None)
        if miss > max_missing or all(v is None for v in vals):
            continue
        got = [v for v in vals if v is not None]
        x = sum(got) if elem in ("snow", "pcpn") else (min(got) if elem == "mint" else max(got))
        rows.append({"start": a.isoformat(), "end": b.isoformat(), "value": round(x, 4), "hit": bool(ev.hit(x)),
                     "missing_days": miss} | ({"days_hit": sum(bool(ev.hit(v)) for v in got), "daily": got} if elem in ("mint", "maxt") else {}))
    hits = sum(r["hit"] for r in rows)
    return {"p": (hits / len(rows)) if rows else None, "years": len(rows), "hits": hits,
            "first_window": rows[-1]["start"] if rows else None, "last_window": rows[0]["end"] if rows else None,
            "rows": rows}


def days(rows: list[dict], n_days: int) -> dict | None:
    """How many days of the window met the line in past years, and the usual low (or high)"""
    got = [r for r in rows if "days_hit" in r]
    if n_days < COUNT_DAYS or not got:
        return None
    hit = [r["days_hit"] for r in got]
    marks = sorted({5 * round(n_days * f / 5) for f in (1 / 3, 1 / 2, 2 / 3)} - {0})
    return {"days": n_days, "years": len(got), "typical": int(statistics.median_low(hit)), "fewest": min(hit), "most": max(hit),
            "typical_k": round(statistics.median(v for r in got for v in r["daily"]), 2),
            "at_least": [{"days": k, "years": sum(h >= k for h in hit)} for k in marks]}


def event_entry(ev_json: dict, ev, getter=None) -> tuple[dict | None, list[str]]:
    if ev.kind not in KINDS:
        return None, [f"history: no daily record for {ev.kind}"]
    c = _cfg()
    sid = acis_id(ev_json, ev.lat, ev.lon)
    if sid is None:
        return None, ["history: no official daily record near this place"]
    tz = ev_json.get("window", {}).get("tz") or "America/New_York"
    d0, d1 = local_days(ev.start, ev.end, tz)
    if (d1 - d0).days > int(c["max_days"]):
        return None, [f"history: window longer than {c['max_days']} days"]
    years, elem = int(c["years"]), KINDS[ev.kind]
    span0 = shifted(d0, d1, years + 10)[0]
    url = acis_url(sid, elem, span0, d1)
    try:
        text = (getter or (lambda u: net.default().get(u, None, cache=True)))(url)
        daily = parse(text.decode() if isinstance(text, bytes) else text, elem)
    except Exception as x:  # noqa: BLE001 - history is context, never on the critical path
        return None, [f"history: {type(x).__name__}: {x}"[:140]]
    r = score(daily, ev, d0, d1, years, int(c["max_missing_days"]))
    if r["p"] is None:
        return None, ["history: no complete past window in the record"]
    if r["years"] < int(c["min_years"]):
        return None, [f"history: only {r['years']} complete past windows"]
    return {"p": r["p"], "years": r["years"], "hits": r["hits"], "station": sid,
            "first_window": r["first_window"], "last_window": r["last_window"],
            "local_days": [d0.isoformat(), d1.isoformat()], "days": days(r["rows"], (d1 - d0).days + 1),
            "product": f"ACIS official daily record ({sid}), same calendar window, {r['years']} most recent years"}, []
