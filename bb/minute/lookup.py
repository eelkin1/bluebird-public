"""    python -m bb.minute.lookup LAT LON TZ GLOW [DAYS]     the coming nights whose shower would be worth it, clouds aside

Northern lights are never told from a forecast: NOAA's afternoon forecasts of a big storm came true too seldom. Rainbows and
sunsets are not here: one was right 4 times in 10, the other isn't proven. The sun, moon and radiants are worked out here
(good to half a degree), because the server holds no other part of Bluebird.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import statistics
import sys
from zoneinfo import ZoneInfo

import numpy as np

from bb.minute import hrrr as H
from bb.minute import sky as K
from bb.minute import words

UTC = dt.timezone.utc
HOUR = dt.timedelta(hours=1)
sin, cos, rad = math.sin, math.cos, math.radians


def _days(t: dt.datetime) -> float:
    return t.timestamp() / 86400 + 2440587.5 - 2451545.0


def _equator(lam: float, beta: float) -> tuple[float, float]:
    e = rad(23.4393)
    l, b = rad(lam), rad(beta)
    ra = math.degrees(math.atan2(sin(l) * cos(e) - math.tan(b) * sin(e), cos(l))) % 360
    return ra, math.degrees(math.asin(sin(b) * cos(e) + cos(b) * sin(e) * sin(l)))


def sun_long(t: dt.datetime) -> float:
    """The sun's longitude, degrees, of the date."""
    n = _days(t)
    g = rad((357.528 + 0.9856003 * n) % 360)
    return (280.460 + 0.9856474 * n + 1.915 * sin(g) + 0.020 * sin(2 * g)) % 360


def moon_at(t: dt.datetime) -> tuple[float, float]:
    """The moon's longitude and latitude, degrees."""
    c = _days(t) / 36525
    f = lambda a, b: rad((a + b * c) % 360)  # noqa: E731
    lam = (218.32 + 481267.881 * c + 6.29 * sin(f(135.0, 477198.87)) - 1.27 * sin(f(259.3, -413335.36)) + 0.66 * sin(f(235.7, 890534.22))
           + 0.21 * sin(f(269.9, 954397.74)) - 0.19 * sin(f(357.5, 35999.05)) - 0.11 * sin(f(186.5, 966404.03)))
    beta = 5.13 * sin(f(93.3, 483202.02)) + 0.28 * sin(f(228.2, 960400.89)) - 0.28 * sin(f(318.3, 6003.15)) - 0.17 * sin(f(217.6, -407332.21))
    return lam % 360, beta


def height(ra: float, dec: float, lat: float, lon: float, t: dt.datetime) -> float:
    """Degrees above the horizon."""
    st = (280.46062 + 360.98564737 * _days(t) + lon) % 360
    return math.degrees(math.asin(sin(rad(lat)) * sin(rad(dec)) + cos(rad(lat)) * cos(rad(dec)) * cos(rad(st - ra))))


def sun_height(lat: float, lon: float, t: dt.datetime) -> float:
    return height(*_equator(sun_long(t), 0.0), lat, lon, t)


def moonlight(lat: float, lon: float, t: dt.datetime) -> float:
    """What the moon adds to the sky, in natural dark skies: about 40 for a full moon overhead."""
    lam, beta = moon_at(t)
    up = height(*_equator(lam, beta), lat, lon, t)
    if up <= 0:
        return 0.0
    phase = 180 - math.degrees(math.acos(max(-1.0, min(1.0, cos(rad(beta)) * cos(rad(lam - sun_long(t)))))))     # 0 when full
    return 40 * 10 ** (-0.4 * (0.026 * phase + 4e-9 * phase ** 4)) * sin(rad(up))


def faintest(glow: float) -> float:
    """The faintest star an eye makes out under a sky `glow` natural skies brighter than a dark one."""
    sqm = 21.9 - 2.5 * math.log10(1 + glow)
    return 7.93 - 5 * math.log10(10 ** (4.316 - sqm / 5) + 1)


# meteor showers -----------------------------------------------------------------------------------------------------
def rate(s: dict, lat: float, lon: float, t: dt.datetime, glow: float) -> float:
    """Meteors an hour one person would see from there under a clear sky."""
    up = height(s["ra"], s["dec"], lat, lon, t)
    if up <= 0:
        return 0.0
    off = abs((sun_long(t) - 0.0139 * (t.year + t.timetuple().tm_yday / 365 - 2000) - s["peak"] + 180) % 360 - 180)    # the table is for the sky of 2000
    return s["zhr"] * 10 ** (-s["fade"] * off) * sin(rad(up)) * s["r"] ** (faintest(glow + moonlight(lat, lon, t)) - 6.5)


def night(s: dict, lat: float, lon: float, at: dt.datetime, glow: float, m: dict) -> list[tuple[dt.datetime, float]]:
    """The whole hours of darkness of the night that is coming or has begun, with a shower's rate at each."""
    t, out = at.replace(minute=0, second=0, microsecond=0) + HOUR, []
    for x in (t + i * HOUR for i in range(m["ahead_h"])):
        if sun_height(lat, lon, x) <= m["dark_deg"]:
            out.append((x, rate(s, lat, lon, x, glow)))
        elif out:
            break
    return out


def tonight(lat: float, lon: float, at: dt.datetime, glow: float, c: dict) -> dict | None:
    """The best shower of the night that is coming or has begun, clouds aside: {shower, year, hours: [(time, rate)]}, or None. The
    hours are whole ones, as the model has them, and those within `near_best` of the best."""
    m, best = c["meteors"], None
    share, days = m["better_soon"]
    for name, s in m["showers"].items():
        r = night(s, lat, lon, at, glow, m)
        top = max((v for _, v in r), default=0)
        if top < m["least"] or (best and top <= best["top"]):
            continue
        if top >= share * max(v for i in range(1, days + 1) for _, v in night(s, lat, lon, at + i * 24 * HOUR, glow, m)):
            best = {"shower": name, "year": at.year, "top": top, "hours": [(x, v) for x, v in r if v >= m["near_best"] * top and v >= m["least"] * m["near_best"]]}
    return best


def cloud(lat: float, lon: float, hours: list[dt.datetime], at: dt.datetime, c: dict, ready_min: int, get_range) -> dict[dt.datetime, float]:
    """The newest HRRR run's total cloud, percent, within `near_km` at each of its own hours."""
    run = (at - dt.timedelta(minutes=ready_min)).replace(minute=0, second=0, microsecond=0)
    near, out = H.Near(lat, lon, c["meteors"]["near_km"]), {}
    for t in hours:
        h = round((t - run) / HOUR)
        u = f"{H.BUCKET}/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsfcf{h:02d}.grib2"
        rows = [x.split(":") for x in get_range(u + ".idx", None).decode().splitlines() if x.count(":") >= 5]
        i = next((i for i, r in enumerate(rows) if r[3] == "TCDC" and r[4] == "entire atmosphere" and re.fullmatch(r"\d+ hour fcst", r[5])), None)
        if i is None:
            raise LookupError("no cloud field in the HRRR file")
        end = int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else ""
        out[t] = float(near.take(get_range(u, f"bytes={rows[i][1]}-{end}")).mean())
    return out


def clear_run(hours: list[tuple[dt.datetime, float]], cover: dict[dt.datetime, float], c: dict) -> list[tuple[dt.datetime, float]]:
    """The run of clear hours in a row with the most meteors; empty when none lasts long enough."""
    runs, cur = [], []
    for t, r in hours:
        if cover.get(t, 100.0) <= c["meteors"]["clear_pct"]:
            cur = [*cur, (t, r)] if cur and t - cur[-1][0] == HOUR else [(t, r)]
            runs.append(cur)
        else:
            cur = []
    return max((r for r in runs if len(r) >= c["meteors"]["least_h"]), key=lambda r: sum(v for _, v in r), default=[])


def due(at: dt.datetime, tz: str, c: dict) -> bool:
    """The evening hours in which tonight's shower may be told."""
    return c["meteors"]["tell"][0] <= at.astimezone(ZoneInfo(tz)).strftime("%H:%M") < c["meteors"]["tell"][1]


def meteors(w: dict, at: dt.datetime, c: dict, ready_min: int, get_range) -> dict | None:
    """Tonight's push, or None. Only a night with a shower worth it reads any file."""
    if not due(at, w["tz"], c):
        return None
    glow = c["glow"]["unknown"] if w.get("glow") is None else w["glow"]
    n = tonight(w["lat"], w["lon"], at, glow, c)
    if n is None:
        return None
    run = clear_run(n["hours"], cloud(w["lat"], w["lon"], [t for t, _ in n["hours"]], at, c, ready_min, get_range), c)
    if not run:
        return None
    a, b, r = run[0][0], run[-1][0], sum(v for _, v in run) / len(run)
    return {"what": "lookup", "id": f"{n['shower']} {n['year']}",
            "text": words.meteors(c["meteors"]["showers"][n["shower"]]["name"], w["place"], w["tz"], a, b, r, c["meteors"]["came_clear"])}


# northern lights ----------------------------------------------------------------------------------------------------
def magnetic(lat: float, lon: float) -> float:
    """Geomagnetic latitude in the lower 48, fitted to 35,000 places (within 1.4 degrees)."""
    a, o = lat - 42, lon + 85
    return 51.24513 + 0.97563 * a - 0.0399 * o - 0.00071 * a * o - 0.0041 * o * o + 0.00085 * a * a


def needed(lat: float, lon: float, c: dict) -> float:
    a = c["aurora"]
    return max(a["least_kp"], a["kp_at_51"] + (51 - magnetic(lat, lon)) * a["kp_per_deg"])


def storm_now(blob: bytes, at: dt.datetime, c: dict) -> float | None:
    """NOAA's measured Kp over the last minutes, the middle value; None when the feed is behind."""
    a = c["aurora"]
    rows = [(dt.datetime.fromisoformat(r["time_tag"]).replace(tzinfo=UTC), float(r["estimated_kp"])) for r in json.loads(blob) if r.get("estimated_kp") is not None]
    v = [k for t, k in rows if dt.timedelta(minutes=-5) <= at - t <= dt.timedelta(minutes=a["fresh_min"])]
    return statistics.median(v) if len(v) >= a["least_rows"] else None


def clear_north(look: dict | None, at: dt.datetime, c: dict) -> float | None:
    """The clear share of the sky low to the north, where the lights stand from here, on the newest satellite look; None with no fresh one."""
    a = c["aurora"]
    if not look or not look.get("near") or at - dt.datetime.fromisoformat(look["at"].replace("Z", "+00:00")) > dt.timedelta(minutes=a["look_min"]):
        return None
    top = K.unpack(look["near"])["top"]
    n = (top.shape[0] - 1) // 2
    y, x = np.mgrid[n:-n - 1:-1, -n:n + 1] * (look["near"]["half_km"] / n)             # rows run from the north down
    d = np.hypot(x, y)
    want = (d <= a["north_km"][0]) | ((d <= a["north_km"][1]) & (y >= abs(x)))
    return float((top[want] == 0).mean())


def aurora(w: dict, at: dt.datetime, c: dict, get, look) -> dict | None:
    """The push while it is happening, or None. `look()` gives the newest satellite look, asked for only in a storm."""
    if sun_height(w["lat"], w["lon"], at) > c["aurora"]["dark_deg"]:
        return None
    kp = storm_now(get(c["aurora"]["url"]), at, c)
    if kp is None:
        raise LookupError("NOAA's storm index is behind")
    if kp + 0.05 < needed(w["lat"], w["lon"], c):
        return None
    clear = clear_north(look(), at, c)
    if clear is None or clear < c["aurora"]["clear"]:
        return None
    night = (at.astimezone(ZoneInfo(w["tz"])) - dt.timedelta(hours=12)).date()
    return {"what": "lookup", "id": f"aurora {night}", "text": words.aurora(w["place"], w["tz"], at)}


def in_reach(w: dict) -> bool:
    """The lower 48: where the satellite look, the HRRR and the past cases are."""
    return 24 <= w["lat"] <= 50 and -125 <= w["lon"] <= -66


def coming(lat: float, lon: float, tz: str, glow: float, c: dict, start: dt.datetime, days: int) -> list[dict]:
    z, out = ZoneInfo(tz), []
    for i in range(days):
        d = start.astimezone(z).date() + dt.timedelta(days=i)
        n = tonight(lat, lon, dt.datetime(d.year, d.month, d.day, 20, tzinfo=z).astimezone(UTC), glow, c)
        if n:
            out.append({"evening": str(d), "shower": n["shower"], "an_hour": round(n["top"]), "from": words.clock(n["hours"][0][0], tz), "to": words.clock(n["hours"][-1][0], tz)})
    return out


if __name__ == "__main__":
    from pathlib import Path

    import yaml
    cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "minute.yaml").read_text())["lookup"]
    a = sys.argv[1:]
    print(json.dumps(coming(float(a[0]), float(a[1]), a[2], float(a[3]), cfg, dt.datetime.now(UTC), int(a[4]) if len(a) > 4 else 400), indent=1))
