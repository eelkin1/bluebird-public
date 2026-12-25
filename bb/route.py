"""An event on a route asks "does this happen anywhere along the drive?". Code counts it at the stop where it is likeliest,
so the number is a floor for the whole drive, and the briefing names that stop. `settle(q)` finds the stop:

1. the Weather Service's own hourly grid at every stop: the most rain, snow, ice or wind (or the extreme temperature)
   over the event's window;
2. where that can't say (past its reach, outside the US), the ensembles' share of futures at each stop;
3. where nothing answers, the middle stop.

The choice is written as `lat`/`lon` on the route's place in question.json, once, so the quick take, the full briefing and
the scoring all use the same stop. `events.point` reads it, and falls back to the middle stop itself, so a route never
goes without a number for want of a place.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config, events

GRID = {"precip_total": "precip_m", "snow_total": "snowfall_m", "ice_total": "ice_m", "gust_max": "wind_gust_ms",
        "temp_min": "min_temperature_k", "temp_max": "max_temperature_k"}
TOTALS = {"precip_total", "snow_total", "ice_total"}


def grid_value(series: dict, kind: str, start: datetime, end: datetime) -> float | None:
    """The grid's total or extreme from its own intervals that touch the window (never cut or spread)."""
    vals = []
    for s, hours, v in series.get(GRID.get(kind, "")) or []:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if v is not None and t < end and t + timedelta(hours=hours) > start:
            vals.append(v)
    if not vals:
        return None
    return sum(vals) if kind in TOTALS else min(vals) if kind == "temp_min" else max(vals)


def _grid(lat: float, lon: float) -> dict:   # pragma: no cover - network
    from bb import net, nwsapi, officiallog
    s = net.default()
    url = (nwsapi._get(f"{nwsapi.API}/points/{lat:.4f},{lon:.4f}", s).get("properties") or {}).get("forecastGridData")
    return officiallog.parse_grid(nwsapi._get(url, s), officiallog.cfg()["nws"]["grid_vars"])["series"]


def _share(ev, now: datetime) -> float | None:   # pragma: no cover - network
    from bb import snowfamilies
    got, _ = snowfamilies.event_entries(ev, now)
    ps = [e["p"] for e in got.values() if e.get("p") is not None]
    return sum(ps) / len(ps) if ps else None


def choose(ev: dict, now: datetime, grid_fn=None, share_fn=None) -> tuple[dict | None, str]:
    """(the stop, how it was chosen) for one route event."""
    ws = events.stops(ev["place"])
    if not ws:
        return None, "no stops with a position"
    middle = ws[len(ws) // 2]
    try:
        kind = events.classify(ev)
    except events.EventError:
        return middle, "the middle of the drive"
    sign = -1.0 if kind == "temp_min" or str(ev["threshold"]["op"]).startswith("<") else 1.0
    w = ev["window"]
    start, end = events._t(w["start_utc"]), events._t(w["end_utc"])

    def rank(read) -> dict | None:
        got = []
        for i, s in enumerate(ws):
            try:
                v = read(s)
            except Exception:  # noqa: BLE001 - one stop unread: the others still rank
                v = None
            if v is not None:
                got.append((v, -i, s))
        return max(got, key=lambda x: x[:2])[2] if len(got) >= max(1, (len(ws) + 1) // 2) else None

    def from_grid(s):
        v = grid_value((grid_fn or _grid)(float(s["lat"]), float(s["lon"])), kind, start, end)
        return None if v is None else sign * v

    def from_models(s):
        return (share_fn or _share)(events.parse({**ev, "place": {"kind": "point", **s}}), now)

    best = rank(from_grid)
    if best:
        return best, "the Weather Service forecasts the most there"
    best = rank(from_models)
    return (best, "the models see it as likeliest there") if best else (middle, "the middle of the drive")


def settle(q: dict, now: datetime | None = None, grid_fn=None, share_fn=None, limit_s: float | None = None) -> list[str]:
    """Set lat/lon on every route place that has none. -> one plain line per event settled. Never raises.
    `limit_s` (the quick take): no new request once that long has passed."""
    now = now or datetime.now(timezone.utc)
    until = None if limit_s is None else time.monotonic() + limit_s
    said, seen = [], {}

    def grid_once(lat, lon):
        if (lat, lon) not in seen:
            if until is not None and time.monotonic() > until:
                return {}
            try:
                seen[lat, lon] = (grid_fn or _grid)(lat, lon)
            except Exception:  # noqa: BLE001
                seen[lat, lon] = {}
        return seen[lat, lon]

    for ev in q.get("events") or []:
        pl = ev.get("place") or {}
        if pl.get("kind") != "route" or pl.get("lat") is not None:
            continue
        try:
            s, how = choose(ev, now, grid_once, share_fn)
        except Exception:  # noqa: BLE001 - events.point still has the middle stop
            continue
        if s:
            pl["lat"], pl["lon"] = float(s["lat"]), float(s["lon"])
            said.append(f"{ev.get('id')}: counted at {s.get('name')}, {how}")
    return said


def settle_case(case_id: str, root: Path | None = None, now: datetime | None = None, **kw) -> list[str]:
    """Settle the case's question.json in place."""
    from bb import case as bbcase
    from bb.output import atomic_write
    path = bbcase.case_path(case_id, root) / "question.json"
    q = json.loads(path.read_text())
    if not any((e.get("place") or {}).get("kind") == "route" for e in q.get("events") or []):
        return []
    said = settle(q, now, **kw)
    if said:
        atomic_write(path, (json.dumps(q, indent=1) + "\n").encode())
    return said


if __name__ == "__main__":  # pragma: no cover
    import sys
    config.load("events")
    print("\n".join(settle_case(sys.argv[1])) or "nothing to settle")
