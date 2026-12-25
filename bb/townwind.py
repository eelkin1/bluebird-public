"""The chance of a 45 mph gust tomorrow at an open spot in a town with no airport (JC-FL-4; ops/prereg/town-gust-2.md)."""

from __future__ import annotations

import functools
import json
import math
from datetime import date, datetime, timedelta, timezone

from bb import config


def cfg() -> dict:
    return config.load("tripwires")["watch"]["town_wind"]


@functools.lru_cache(1)
def airports() -> dict[str, list]:
    """{id: [name, lat, lon]}: every inland airport of the test."""
    return json.loads((config.ROOT / cfg()["airports"]).read_text())


def neighbours(lat: float, lon: float) -> dict[str, tuple[float, float]]:
    """The inland airports around a town, the ones at 10 to 60 km as in the test; empty when there are too few."""
    from bb import anyplace
    lo, hi = cfg()["near_km"]
    got = {i: (a[1], a[2]) for i, a in airports().items() if abs(a[1] - lat) < 1 and lo <= anyplace.km(lat, lon, a[1], a[2]) <= hi}
    return got if len(got) >= cfg()["min_airports"] else {}


def inland(lat: float, lon: float) -> bool:
    """A tenth or less of the ground within 10 km is at sea level."""
    from bb import towntemp
    return float((towntemp.around(lat, lon, cfg()["sea_within_km"])[1] <= 0.5).mean()) <= cfg()["sea_share"]


def chance(blend: list[float], gust_ms: float) -> float:
    """The fitted chance (0-1) from the airports' Blend chances (0-1) and the Weather Service's top gust at the town."""
    c = cfg()
    q = min(max(sum(blend) / len(blend), c["clip"]), 1 - c["clip"])
    b0, b1, b2 = c["coef"]
    return 1 / (1 + math.exp(-(b0 + b1 * math.log(q / (1 - q)) + b2 * (gust_ms - 20) / 5)))


def blend(day: date, pts: dict[str, tuple[float, float]], now: datetime, session=None) -> dict[str, float]:
    """The Blend's chance of gusts over 47 mph at many points for one local day, from the newest 00Z or 12Z run that is out."""
    from bb import grib, net, towntemp, tripnbm
    s = session or net.default()
    end = datetime(day.year, day.month, day.day, tripnbm.cfg()["nbm"]["day_start_utc"], tzinfo=timezone.utc) + timedelta(days=1)
    err: Exception | None = None
    for run in dict.fromkeys(c["qmd"] for c in tripnbm.refresh_cycles(now)):
        f = int((end - run).total_seconds() // 3600)
        u = tripnbm.url("qmd", run, f)
        try:
            e = next(q for q in grib.parse_idx(s.get(u + ".idx", None, cache=False).decode()) if q.var == "GUST" and q.forecast == f"{f - 24}-{f} hour max fcst"
                     and tripnbm._same_extra(q.extra, tripnbm.cfg()["nbm"]["fields"]["gust"]["extra"]))
            m = grib.fetch_messages([(u, e)], 1, lambda a, r: s.get(a, r, cache=False))[0]
        except (OSError, StopIteration) as x:
            err = x
            continue
        lat, lon, fix = towntemp._grid(m)
        at = [fix(i) for i in towntemp.nearest(lat, lon, list(pts.values()))]
        return {i: float(v) / 100 for i, v in zip(pts, towntemp._values(m, at)) if v <= 100}
    raise OSError(f"no Blend run with a gust chance for {day}") from err


def rows(places: list[dict], gusts: dict[str, dict[str, float]], today: date, now: datetime, source) -> list[dict]:
    """[{place, date, p, blend, gust_ms, airports}] for tomorrow, at each town it was tested for. `source(day, pts)` gives the Blend."""
    day = today + timedelta(days=1)
    if day.month not in cfg()["months"]:
        return []
    near = {p["id"]: n for p in places if (gusts.get(p["id"]) or {}).get(day.isoformat()) is not None and (n := neighbours(p["lat"], p["lon"])) and inland(p["lat"], p["lon"])}
    if not near:
        return []
    got = source(day, {i: at for n in near.values() for i, at in n.items()})
    out = []
    for pid, n in near.items():
        ps = [got[i] for i in n if i in got]
        if len(ps) >= cfg()["min_airports"]:
            g = gusts[pid][day.isoformat()]
            out.append({"place": pid, "date": day.isoformat(), "p": round(chance(ps, g), 4), "blend": round(sum(ps) / len(ps), 4), "gust_ms": g, "airports": sorted(n)})
    return out


def event(ev, now: datetime, gusts=None, source=None) -> dict | None:
    """The same chance for a question's event: 45 mph gusts at a tested town, a window inside tomorrow. None for any other."""
    from bb import watch
    if not cfg()["shown"]:
        return None
    today, last = now.astimezone(watch.TZ).date(), (ev.end - timedelta(seconds=1)).astimezone(watch.TZ).date()
    day, line = today + timedelta(days=1), config.load("tripwires")["hazards"]["wind"]["event_gust_ms"]
    if ev.kind != "gust_max" or abs(float(ev.threshold) - line) > 0.25 or not (ev.start.astimezone(watch.TZ).date() == day == last) or watch.at_station(ev.lat, ev.lon):
        return None
    if (ev.end - ev.start) < timedelta(hours=cfg()["event_min_h"]) or not neighbours(ev.lat, ev.lon):
        return None
    got = rows([{"id": "ev", "lat": ev.lat, "lon": ev.lon}], {"ev": (gusts or watch.live_sources(now).gusts)(ev.lat, ev.lon)}, today, now,
               source or (lambda d, pts: blend(d, pts, now)))
    return got[0] if got else None
