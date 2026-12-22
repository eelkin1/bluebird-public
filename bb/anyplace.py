"""With no place named, the case's first event place is used (its config key when one lies within
0.1 degrees, else its point key).

A point place carries name, lat, lon and tz at once (tz from the case window, else the NWS points
lookup, else America/New_York). What only some tools need is looked up on demand and cached for
the container's life under out/places/ (gitignored):"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from bb import config

POINT = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
EVENT = re.compile(r"^E\d{1,2}$", re.I)
MATCH_DEG = 0.1
NEAR_DEG = 0.1               # offices(): the four neighbours this far N/S/E/W (~10 km)
DEFAULT_TZ = "America/New_York"
CACHE = config.ROOT / "out" / "places"
_MEM: dict = {}


class PlaceError(ValueError):
    pass


def point_key(lat: float, lon: float) -> str:
    return f"{float(lat):.4f},{float(lon):.4f}"


def is_point(key: str | None) -> bool:
    m = POINT.match(key or "")
    return bool(m) and -90 <= float(m.group(1)) <= 90 and -180 <= float(m.group(2)) <= 180


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


def known() -> dict:
    return config.load("places")["places"]


def _case_events(case: str | None) -> list[dict]:
    from bb import casewindow
    return casewindow.events(case)


def _known_near(lat: float, lon: float) -> str | None:
    for k, p in known().items():
        if abs(float(p["lat"]) - lat) <= MATCH_DEG / 10 and abs(float(p["lon"]) - lon) <= MATCH_DEG / 10:
            return k
    return None


def point(lat: float, lon: float, name: str | None = None, tz: str | None = None) -> dict:
    """A place dict for any lat/lon, in the same shape as a config/places.yaml entry."""
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or math.isnan(lat) or math.isnan(lon):
        raise PlaceError(f"lat/lon out of range: {lat},{lon}")
    key = point_key(lat, lon)
    return {"key": key, "name": name or f"the point {key}", "lat": lat, "lon": lon,
            "tz": tz or _tz(lat, lon), "on_the_fly": True}


def from_event(ev: dict) -> dict | None:
    pl = ev.get("place") or {}
    if pl.get("code") and str(pl["code"]).lower() in known():
        k = str(pl["code"]).lower()
        return dict(known()[k], key=k)
    if "lat" not in pl or "lon" not in pl:
        return None
    tz = (ev.get("window") or {}).get("tz")
    return point(pl["lat"], pl["lon"], pl.get("name"), tz)


def case_default(case: str | None) -> str | None:
    """The key for the case's first event place: its config key when close, else its point key."""
    from bb import casewindow
    for ev in _case_events(case):
        for key, p in known().items():
            if casewindow._matches(ev, key, p):
                return key
        p = from_event(ev)
        if p:
            return p["key"]
    return None


def resolve(key: str | None, case: str | None = None) -> dict:
    """A place dict (with "key") for any of the four ways of naming a place; see the module doc."""
    if not key:
        key = case_default(case)
        if not key:
            raise PlaceError("name a place: a known key, an event id, the place's name or LAT,LON")
    k = str(key).strip()
    if k.lower() in known():
        return dict(known()[k.lower()], key=k.lower())
    if is_point(k):
        m = POINT.match(k)
        lat, lon = float(m.group(1)), float(m.group(2))
        for ev in _case_events(case):         # keep the case's own name and time zone for its point
            p = from_event(ev)
            if p and p.get("on_the_fly") and p["key"] == point_key(lat, lon):
                return p
        return point(lat, lon)
    evs = _case_events(case)
    if EVENT.match(k):
        for ev in evs:
            if str(ev.get("id", "")).upper() == k.upper() and from_event(ev):
                return from_event(ev)
    n = _norm(k)
    if n:
        for ev in evs:
            name = _norm((ev.get("place") or {}).get("name", ""))
            if name and n in name:
                p = from_event(ev)
                if p:
                    return p
    raise PlaceError(f"unknown place {key!r}: use LAT,LON (e.g. 40.0000,-83.0000), a framed event id "
                     f"(E1), the name of a framed place, or a known key ({', '.join(sorted(known()))})")


def get(key: str, case: str | None = None) -> dict:
    """config.place's fallback: a point key or a case place, as a place dict (no "on demand" lookups)."""
    import os
    return resolve(key, case or os.environ.get("BLUEBIRD_CASE"))


# ---- looked up on demand, cached ------------------------------------------------------------

def _cache(name: str, key: str, fn):
    mk = (name, key)
    if mk in _MEM:
        return _MEM[mk]
    path = CACHE / f"{name}-{key.replace(',', '_')}.json"
    if path.is_file():
        try:
            _MEM[mk] = json.loads(path.read_text())
            return _MEM[mk]
        except ValueError:
            pass
    val = fn()
    if val is not None:
        _MEM[mk] = val
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(val))
        except OSError:
            pass
    return val


def _nws(url: str, session=None) -> dict:
    from bb import net
    s = session or net.default()
    return json.loads(s.get(url, cache=False))


def points_doc(lat: float, lon: float, session=None) -> dict:
    from bb import nwsapi
    return _cache("points", point_key(lat, lon),
                  lambda: (_nws(f"{nwsapi.API}/points/{lat:.4f},{lon:.4f}", session).get("properties") or {}))


def _tz(lat: float, lon: float) -> str:
    try:
        return points_doc(lat, lon).get("timeZone") or DEFAULT_TZ
    except Exception:  # noqa: BLE001 - outside the NWS area or offline: Eastern, said in the place name
        return DEFAULT_TZ


def offices(lat: float, lon: float, session=None) -> list[str]:
    """NWS offices for the point and four spots ~10 km away, the point's own first."""
    out: list[str] = []
    spots = [(lat, lon)] + [(lat + a, lon + b) for a, b in
                            ((NEAR_DEG, 0), (-NEAR_DEG, 0), (0, NEAR_DEG), (0, -NEAR_DEG))]
    for la, lo in spots:
        try:
            cwa = points_doc(round(la, 4), round(lo, 4), session).get("cwa")
        except Exception:  # noqa: BLE001 - a neighbour offshore or outside the NWS area
            continue
        if cwa and cwa not in out:
            out.append(cwa)
    return out


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def stations(lat: float, lon: float, session=None) -> list[dict]:
    """The NWS observation stations for the point's grid cell, nearest first: {id, lat, lon, km, elev_m}."""
    def fetch():
        url = points_doc(lat, lon, session).get("observationStations")
        if not url:
            return None
        rows = []
        for f in (_nws(url, session).get("features") or []):
            sid = (f.get("properties") or {}).get("stationIdentifier")
            c = (f.get("geometry") or {}).get("coordinates") or []
            if sid and len(c) >= 2:
                up = ((f.get("properties") or {}).get("elevation") or {}).get("value")
                rows.append({"id": sid, "lat": c[1], "lon": c[0], "km": round(km(lat, lon, c[1], c[0]), 1),
                             **({"elev_m": round(float(up), 1)} if up is not None else {})})
        return sorted(rows, key=lambda r: r["km"])
    return _cache("stations", point_key(lat, lon), fetch) or []


def height_m(lat: float, lon: float, session=None) -> float | None:
    """The height of the ground the NWS forecasts for at this point"""
    def fetch():
        url = points_doc(lat, lon, session).get("forecastGridData")
        up = ((_nws(url, session).get("properties") or {}).get("elevation") or {}).get("value") if url else None
        return None if up is None else round(float(up), 1)
    return _cache("height", point_key(lat, lon), fetch)


def iem_id(icao: str) -> str:
    """IEM names US airports without the K (KBOS -> BOS)."""
    return icao[1:] if len(icao) == 4 and icao.startswith("K") else icao


FULL_ICAO = re.compile(r"K[A-Z]{3}")     # letters-only K ids: mostly full ASOS sites (precip, type, gusts)
PREFER_FACTOR, PREFER_EXTRA_KM = 1.5, 25.0


def nearest_asos(lat: float, lon: float, session=None) -> dict | None:
    """"""
    rows = [r for r in stations(lat, lon, session) if re.fullmatch(r"[A-Z][A-Z0-9]{3}", r["id"])]
    if not rows:
        return None
    first = rows[0]
    full = next((r for r in rows if FULL_ICAO.fullmatch(r["id"])), None)
    pick = first
    if full is not None and full is not first and \
            full["km"] <= max(first["km"] * PREFER_FACTOR, first["km"]) and full["km"] - first["km"] <= PREFER_EXTRA_KM:
        pick = dict(full, nearest_id=first["id"], nearest_km=first["km"])
    elif full is not None and full is not first:
        pick = dict(first, full_id=full["id"], full_km=full["km"], full_lat=full["lat"], full_lon=full["lon"])     # a full ASOS farther away, for the seats
    return dict(pick, asos=iem_id(pick["id"]))


def bufkit_sites(now=None, getter=None) -> set[str]:
    """Stations with IEM BUFKIT HRRR soundings, from the newest listing that answers."""
    from datetime import datetime, timedelta, timezone

    from bb import grib
    getter = getter or grib.http_get
    bk = config.load("models")["bufkit"]
    t = (now or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    for back in range(0, 12):
        c = t - timedelta(hours=back + 2)
        url = f"{bk['base']}/{c:%Y/%m/%d}/bufkit/{c:%H}/hrrr/"
        try:
            text = getter(url, None).decode("latin-1")
        except Exception:  # noqa: BLE001
            continue
        found = set(re.findall(r"hrrr_([a-z0-9]{3,5})\.buf", text))
        if found:
            return found
    return set()


def nearest_bufkit(lat: float, lon: float, session=None, getter=None, max_km: float = 120.0) -> dict | None:
    """The nearest station with BUFKIT soundings within max_km: {station, km, name?}."""
    def fetch():
        sites = bufkit_sites(getter=getter)
        if not sites:
            return None
        for r in stations(lat, lon, session):
            sid = r["id"].lower()
            if sid in sites and r["km"] <= max_km:
                return {"station": sid, "km": r["km"]}
        return {"station": None, "km": None}
    got = _cache("bufkit", point_key(lat, lon), fetch)
    return got if got and got.get("station") else None
