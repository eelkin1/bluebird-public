"""RTMA and URMA surface analyses at a point (NOAA AWS, 2.5 km CONUS, hourly).

RTMA is the real-time analysis (about 45 minutes after the hour); URMA is the same analysis
re-run about 6 hours later with more observations, so the backtest scores against URMA and
live runs read RTMA. Nearest grid point; kelvin and m/s as published.
"""

from __future__ import annotations

from datetime import datetime

from bb import config, grib

FIELDS = {  # name -> (idx var, idx level)
    "t2m_k": ("TMP", "2 m above ground"),
    "td2m_k": ("DPT", "2 m above ground"),
    "wind10m_ms": ("WIND", "10 m above ground"),
    "gust10m_ms": ("GUST", "10 m above ground"),
    "tcdc_pct": ("TCDC", "entire atmosphere (considered as a single layer)"),
}


def url(kind: str, valid: datetime, cfg: dict | None = None) -> str:
    cfg = cfg or config.load("models")[kind]
    path = cfg["anl_path"].format(ymd=valid.strftime("%Y%m%d"), hh=valid.strftime("%H"))
    return f"{cfg['bucket']}/{path}"


def point(kind: str, valid: datetime, lat: float, lon: float, fields=tuple(FIELDS),
          getter=grib.http_get, workers: int = 5) -> dict:
    u = url(kind, valid)
    idx = grib.parse_idx(getter(u + ".idx", None).decode())
    jobs = []
    for name in fields:
        var, level = FIELDS[name]
        hit = [e for e in grib.select(idx, var, level) if e.forecast == "anl"]
        if len(hit) != 1:
            raise LookupError(f"{kind} {valid:%Y%m%d%H}: {name} found {len(hit)} times")
        jobs.append((u, hit[0]))
    msgs = grib.fetch_messages(jobs, workers=workers, getter=getter)
    out: dict = {"kind": kind, "valid_utc": valid.strftime("%Y%m%d%H00")}
    for name, msg in zip(fields, msgs):
        pv = grib.point_value(msg, lat, lon)
        if pv.valid != out["valid_utc"]:
            raise ValueError(f"{name}: message valid {pv.valid}, wanted {out['valid_utc']}")
        out[name] = round(pv.value, 2)
        out["grid_km"] = round(pv.distance_km, 2)
    return out
