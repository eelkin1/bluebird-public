"""Where the sun is (level R1 segment 8): solar elevation, sunrise and sunset for a place and moment.

    python -m bb.sun --lat 36.0 --lon -78.94 [--at UTC]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone

RISE_ZENITH = 90.833
CIVIL_ZENITH = 96.0


def _jc(t: datetime) -> float:
    jd = t.timestamp() / 86400.0 + 2440587.5
    return (jd - 2451545.0) / 36525.0


def _decl_eqtime(t: datetime) -> tuple[float, float]:
    """(solar declination in degrees, equation of time in minutes) at UTC moment t."""
    c = _jc(t)
    l0 = (280.46646 + c * (36000.76983 + c * 0.0003032)) % 360
    m = 357.52911 + c * (35999.05029 - 0.0001537 * c)
    e = 0.016708634 - c * (0.000042037 + 0.0000001267 * c)
    mr = math.radians(m)
    ctr = (math.sin(mr) * (1.914602 - c * (0.004817 + 0.000014 * c)) + math.sin(2 * mr) * (0.019993 - 0.000101 * c)
           + math.sin(3 * mr) * 0.000289)
    true_long = l0 + ctr
    omega = 125.04 - 1934.136 * c
    app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(omega))
    eps0 = 23 + (26 + (21.448 - c * (46.815 + c * (0.00059 - c * 0.001813))) / 60) / 60
    eps = eps0 + 0.00256 * math.cos(math.radians(omega))
    decl = math.degrees(math.asin(math.sin(math.radians(eps)) * math.sin(math.radians(app_long))))
    y = math.tan(math.radians(eps / 2)) ** 2
    l0r = math.radians(l0)
    eqt = 4 * math.degrees(y * math.sin(2 * l0r) - 2 * e * math.sin(mr) + 4 * e * y * math.sin(mr) * math.cos(2 * l0r)
                           - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * mr))
    return decl, eqt


def elevation(lat: float, lon: float, t: datetime) -> float:
    """Solar elevation in degrees above the horizon (no refraction), at UTC moment t."""
    t = t.astimezone(timezone.utc)
    decl, eqt = _decl_eqtime(t)
    minutes = t.hour * 60 + t.minute + t.second / 60
    tst = (minutes + eqt + 4 * lon) % 1440
    ha = tst / 4 - 180
    latr, dr = math.radians(lat), math.radians(decl)
    cosz = math.sin(latr) * math.sin(dr) + math.cos(latr) * math.cos(dr) * math.cos(math.radians(ha))
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cosz))))


def _event(lat: float, lon: float, day: date, zenith: float, rising: bool) -> datetime | None:
    """UTC time of the crossing on this UTC date, iterated twice on the declination; None if it never happens."""
    t = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
    for _ in range(3):
        decl, eqt = _decl_eqtime(t)
        latr, dr = math.radians(lat), math.radians(decl)
        cos_ha = (math.cos(math.radians(zenith)) / (math.cos(latr) * math.cos(dr))) - math.tan(latr) * math.tan(dr)
        if cos_ha > 1 or cos_ha < -1:
            return None
        ha = math.degrees(math.acos(cos_ha))
        noon = 720 - 4 * lon - eqt
        mins = noon - 4 * ha if rising else noon + 4 * ha
        t = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(minutes=mins)
    return t.replace(microsecond=0)


def day_events(lat: float, lon: float, local_day: date, tz) -> dict:
    """Sun events for the local calendar day (tz is a ZoneInfo): rise, set, civil dawn, civil dusk (UTC or None)."""
    out = {}
    for key, zen, rising in (("sunrise", RISE_ZENITH, True), ("sunset", RISE_ZENITH, False),
                             ("dawn", CIVIL_ZENITH, True), ("dusk", CIVIL_ZENITH, False)):
        hit = None
        for d in (local_day - timedelta(days=1), local_day, local_day + timedelta(days=1)):
            e = _event(lat, lon, d, zen, rising)
            if e is not None and e.astimezone(tz).date() == local_day:
                hit = e
                break
        out[key] = hit
    return out


def summary(lat: float, lon: float, t: datetime, tz) -> dict:
    """Now: elevation, day or night, today's events (UTC text), the next rise and set, polar state."""
    t = t.astimezone(timezone.utc)
    el = elevation(lat, lon, t)
    local = t.astimezone(tz).date()
    ev = day_events(lat, lon, local, tz)
    polar = None
    if ev["sunrise"] is None and ev["sunset"] is None:
        polar = "night" if el < 0 else "day"
    nxt = {}
    for key in ("sunrise", "sunset"):
        for k in range(0, 3):
            e = day_events(lat, lon, local + timedelta(days=k), tz)[key]
            if e is not None and e > t:
                nxt[key] = e
                break
    txt = lambda x: x.strftime("%Y-%m-%dT%H:%M:%SZ") if x else None  # noqa: E731
    return {"elevation_deg": round(el, 1), "is_day": el > -0.833, "phase": _phase(el), "polar": polar,
            **{k: txt(v) for k, v in ev.items()},
            "next_sunrise": txt(nxt.get("sunrise")), "next_sunset": txt(nxt.get("sunset"))}


def _phase(el: float) -> str:
    if el > 6:
        return "day"
    if el > -0.833:
        return "golden"
    if el > -6:
        return "civil_twilight"
    if el > -12:
        return "nautical_twilight"
    if el > -18:
        return "astronomical_twilight"
    return "night"


def main(argv: list[str] | None = None) -> int:
    from zoneinfo import ZoneInfo
    ap = argparse.ArgumentParser(prog="python -m bb.sun")
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--at")
    a = ap.parse_args(argv)
    t = datetime.strptime(a.at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.at else datetime.now(timezone.utc)
    print(json.dumps(summary(a.lat, a.lon, t, ZoneInfo(a.tz)), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
