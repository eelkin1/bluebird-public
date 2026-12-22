"""Tornado and Severe Thunderstorm Warnings whose own outline covers the spot (api.weather.gov, no key)."""

from __future__ import annotations

import datetime as dt
import json


def url(lat: float, lon: float) -> str:
    return f"https://api.weather.gov/alerts/active?point={lat:.4f},{lon:.4f}"


def inside(lat: float, lon: float, geom: dict | None) -> bool:
    """Point in a GeoJSON Polygon or MultiPolygon (outer rings)."""
    if not geom:
        return False
    polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"] if geom["type"] == "MultiPolygon" else []
    for poly in polys:
        ring, odd = poly[0], False
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                odd = not odd
        if odd:
            return True
    return False


def event_id(p: dict) -> str:
    """One id for a warning and its updates: office, kind, number and year from its VTEC line, else the message's id."""
    v = (p.get("parameters") or {}).get("VTEC") or []
    if v:
        x = v[0].strip("/").split(".")            # O.NEW.KRAH.TO.W.0012.260402T0650Z-260402T0730Z
        if len(x) >= 7:
            return ".".join(x[2:6]) + "." + str(p.get("sent", ""))[:4]
    return str(p.get("id"))


def warnings(blob: bytes, lat: float, lon: float, now: dt.datetime, events: list[str]) -> list[dict]:
    out = {}
    for f in json.loads(blob).get("features", []):
        p = f.get("properties") or {}
        if p.get("event") not in events or p.get("status") != "Actual" or p.get("messageType") == "Cancel":
            continue
        until = dt.datetime.fromisoformat(p.get("ends") or p["expires"])
        if until <= now or not inside(lat, lon, f.get("geometry")):
            continue
        out[event_id(p)] = {"id": event_id(p), "event": p["event"], "until": until}
    return sorted(out.values(), key=lambda w: events.index(w["event"]))
