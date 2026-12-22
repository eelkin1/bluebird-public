"""The HRRR's own 15-minute steps, for the part of the two hours the radar can't carry (beyond about an hour).

For each step: the share of grid points near the spot that are wet, and the likeliest type there. The steps are the
model's own; nothing is filled in between them.
"""

from __future__ import annotations

import datetime as dt
import re

import numpy as np

from bb.minute import radar as R

UTC = dt.timezone.utc
BUCKET = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
FIELDS = ("PRATE", "CSNOW", "CICEP", "CFRZR", "CRAIN")
TYPES = {"CSNOW": "snow", "CICEP": "sleet", "CFRZR": "freezing rain", "CRAIN": "rain"}


def url(run: dt.datetime, hour: int) -> str:
    return f"{BUCKET}/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsubhf{hour:02d}.grib2"


def ranges(idx: str, want: tuple[str, ...] = FIELDS) -> dict[tuple[int, str], tuple[int, int | None]]:
    """{(minutes ahead, field): byte range} for the instantaneous surface fields."""
    rows = [line.split(":") for line in idx.splitlines() if line.count(":") >= 5]
    out = {}
    for i, r in enumerate(rows):
        m = re.fullmatch(r"(\d+) (min|hour) fcst", r[5])
        if r[3] in want and r[4] == "surface" and m:
            out[(int(m[1]) * (60 if m[2] == "hour" else 1), r[3])] = \
                (int(r[1]), int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else None)
    return out


class Near:
    """Grid points within `km` of the spot; found once, since the HRRR's grid never moves."""

    def __init__(self, lat: float, lon: float, km: float):
        self.lat, self.lon, self.km, self.idx = lat, lon, km, None

    def take(self, blob: bytes) -> np.ndarray:
        import eccodes
        g = eccodes.codes_new_from_message(blob)
        try:
            if self.idx is None:
                la, lo = eccodes.codes_get_array(g, "latitudes"), eccodes.codes_get_array(g, "longitudes")
                lo = (lo + 180) % 360 - 180
                d = R.KM_PER_DEG * np.hypot(la - self.lat, (lo - self.lon) * np.cos(np.radians(self.lat)))
                self.idx = np.flatnonzero(d <= self.km)
                if not len(self.idx):
                    raise ValueError("the spot is outside the HRRR's area")
            return eccodes.codes_get_values(g)[self.idx].astype("f4")
        finally:
            eccodes.codes_release(g)


def steps(fields: dict[tuple[int, str], np.ndarray], run: dt.datetime, wet: dict) -> list[dict]:
    """[{at, wet_share, rate_mm_h, kind}] per 15-minute step."""
    out = []
    for m in sorted({k[0] for k in fields}):
        r = fields.get((m, "PRATE"))
        if r is None:
            continue
        mm = r * 3600.0
        snow = fields.get((m, "CSNOW"), np.zeros_like(r)) > 0.5
        on = mm >= np.where(snow, wet["rate_mm_h"]["snow"], wet["rate_mm_h"]["rain"])
        n = {TYPES[f]: float((fields[(m, f)][on] > 0.5).sum()) for f in TYPES if (m, f) in fields} if on.any() else {}
        kind = max(n, key=n.get) if n and max(n.values()) > 0 else None
        out.append({"at": run + dt.timedelta(minutes=m), "wet_share": round(float(on.mean()), 3),
                    "rate_mm_h": round(float(np.median(mm[on])), 2) if on.any() else 0.0, "kind": kind})
    return out


def fetch(run: dt.datetime, hours: list[int], near: Near, wet: dict, get_range) -> list[dict]:
    """get_range(url, "bytes=a-b" or None) -> bytes."""
    got = {}
    for h in hours:
        u = url(run, h)
        for key, (a, b) in ranges(get_range(u + ".idx", None).decode()).items():
            got[key] = near.take(get_range(u, f"bytes={a}-{'' if b is None else b}"))
    return steps(got, run, wet)
