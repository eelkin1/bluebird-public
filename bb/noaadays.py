"""Every number is the model's own at its own hours, at the nearest grid point; nothing is interpolated in time:
- rain is each hour's own total. GFS gives totals since its last six-hour mark, so an hour is the difference of two.
- snow is the hour's snow water at 10:1. HRRR gives that water; for GFS it is the hour's water times the share the model says
  is frozen at the hour's end (CPOFP).
An hour or a field that is missing makes the whole run a gap, never a day with a hole in it.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


def file_url(spec: dict, init: datetime, f: int) -> str:
    return spec["files"].format(ymd=f"{init:%Y%m%d}", hh=f"{init:%H}", f2=f"{f:02d}", f3=f"{f:03d}")


def reach(spec: dict, init: datetime) -> int:
    """How many hours of this run are read: HRRR's 00, 06, 12 and 18Z runs go further than the others."""
    long_ = init.hour % 6 == 0
    return int(spec["to_h"]["synoptic" if long_ else "other"])


def newest(spec: dict, now: datetime, get) -> datetime | None:
    """The newest run whose last hour is on NOAA's bucket: the whole run is there."""
    from bb import point
    base = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for back in range(1, int(spec["back_h"]) + 1):
        init = base - timedelta(hours=back)
        if spec["cycles"] != "all" and f"{init:%H}" not in spec["cycles"]:
            continue
        if point.idx_exists(file_url(spec, init, reach(spec, init)) + ".idx", get):
            return init
    return None


def wanted(kind: str, f: int) -> str:
    """The index's own words for a field at hour `f`: a value at the hour, that hour's total, or the total since the last
    six-hour mark."""
    if kind == "instant":
        return f"{f} hour fcst"
    since = f - 1 if kind == "hour_acc" else (f - 1) // 6 * 6
    return f"{since}-{f} hour acc fcst"


def values(message: bytes, points: list[tuple[float, float]]) -> list[float]:
    """The nearest grid point's value for each place, reading the message once."""
    import eccodes
    from bb import grib
    gid = eccodes.codes_new_from_message(message)
    try:
        at = [grib._nearest(eccodes, gid, lat, lon)[0] for lat, lon in points]
        got = eccodes.codes_get_values(gid)
        return [float(got[i]) for i in at]
    finally:
        eccodes.codes_release(gid)


def hourly_of(rows: dict[int, dict], bucketed: bool) -> dict:
    """The run's hours in the units and names `modelcheck.blocks` reads (Open-Meteo's: C, mm, cm at 7:1, km/h)."""
    out: dict[str, list] = {"temperature_2m": [], "precipitation": [], "snowfall": [], "wind_gusts_10m": []}
    for f in sorted(rows):
        v = rows[f]
        water = v["water_mm"]
        if bucketed and (f - 1) % 6:
            water = max(0.0, water - rows[f - 1]["water_mm"])
        snow = v["snow_water_mm"] if "snow_water_mm" in v else water * min(max(v["frozen_pct"], 0.0), 100.0) / 100.0
        out["temperature_2m"].append(v["t_k"] - 273.15)
        out["precipitation"].append(water)
        out["snowfall"].append(0.7 * snow)                 # mm of water -> cm at 7:1; blocks() turns it into depth at 10:1
        out["wind_gusts_10m"].append(v["gust_ms"] * 3.6)
    return out


def pull(spec: dict, places: list[dict], now: datetime, get, cfg: dict, decode=None) -> dict:
    """{run, places: [{id, days}]} as `modelcheck.pull_open_meteo` gives, or {gap}."""
    from zoneinfo import ZoneInfo
    from bb import grib, modelcheck, watch
    decode = decode or values
    run = newest(spec, now, get)
    if run is None:
        return {"gap": "no whole run on NOAA's bucket"}
    inside = [p for p in places if spec.get("map") == "globe" or watch._in_box(p["lat"], p["lon"])]
    out = [{"id": p["id"], "gap": "outside the model's map"} for p in places if p not in inside]
    if not inside:
        return {"run": run, "places": out}
    fhs = range(1, reach(spec, run) + 1)
    urls = [file_url(spec, run, f) for f in fhs]
    jobs, keys = [], []
    for f, u, text in zip(fhs, urls, grib.fetch_text_many([u + ".idx" for u in urls], getter=get)):
        idx = grib.parse_idx(text)
        for name, (var, level, kind) in spec["fields"].items():
            e = next((e for e in idx if e.var == var and e.level == level and e.forecast == wanted(kind, f)), None)
            if e is None:
                return {"gap": f"hour {f} has no {name}"}
            jobs.append((u, e))
            keys.append((f, name))
    points = [(p["lat"], p["lon"]) for p in inside]
    with ThreadPoolExecutor(max_workers=int(spec["workers"])) as pool:         # each file is dropped once its places are read
        got = list(pool.map(lambda j: decode(grib.fetch_one(j, get), points), jobs))
    times = [run + timedelta(hours=f) for f in fhs]
    bucketed = spec["fields"]["water_mm"][2] == "six_acc"
    for n, p in enumerate(inside):
        rows: dict[int, dict] = {}
        for (f, name), v in zip(keys, got):
            rows.setdefault(f, {})[name] = v[n]
        tz = ZoneInfo(p.get("tz") or cfg.get("tz", "America/New_York"))
        out.append({"id": p["id"], "days": modelcheck.det_summary(
            times, hourly_of(rows, bucketed), run, [[1, len(times)]], tz, int(cfg["summary_days"]),
            now.astimezone(tz).date().isoformat())})
    return {"run": run, "places": out}
