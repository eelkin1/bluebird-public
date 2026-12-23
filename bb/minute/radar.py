"""The national radar mosaic (MRMS), cropped to a box round one spot.

Two products, both every 2 minutes on a 0.01 degree grid:
  SeamlessHSR   reflectivity (dBZ) nearest the ground, on S3 about a minute after the scan
  PrecipFlag    what reaches the ground there (0 nothing, 3 snow, 1/10 steady rain, 6 convective, 7 hail, 91/96 tropical)
MRMS's own PrecipRate file comes about 2 min 40 s after the scan, so the rate is computed here with MRMS's formulas.
Values are pixel values, never interpolated in time.
"""

from __future__ import annotations

import datetime as dt
import gzip
import math
import re
import urllib.request
from dataclasses import dataclass

import numpy as np

UTC = dt.timezone.utc
BUCKET = "https://noaa-mrms-pds.s3.amazonaws.com"
HSR, FLAG = "SeamlessHSR_00.00", "PrecipFlag_00.00"
NO_ECHO = -99.0
KM_PER_DEG = 111.195

SNOW, RAIN, STORM, HAIL, NONE, NO_COVER = 3, 1, 6, 7, 0, -3


def http_get(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "minute-weather/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https hosts)
        return r.read()


def list_url(product: str, after: dt.datetime) -> str:
    """Files of `product` on `after`'s UTC day, from that moment on."""
    p = f"CONUS/{product}/{after:%Y%m%d}/"
    return f"{BUCKET}/?list-type=2&prefix={p}&start-after={p}MRMS_{product}_{after:%Y%m%d-%H%M%S}"


def key_time(key: str) -> dt.datetime | None:
    m = re.search(r"_(\d{8}-\d{6})\.grib2\.gz$", key)
    return dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=UTC) if m else None


def parse_listing(xml: str) -> dict[dt.datetime, str]:
    out = {}
    for k in re.findall(r"<Key>([^<]+)</Key>", xml):
        t = key_time(k)
        if t:
            out[t] = k
    return out


def listing(product: str, since: dt.datetime, until: dt.datetime, getter=http_get) -> dict[dt.datetime, str]:
    """{scan time: key} for since <= t <= until, across midnight UTC."""
    out: dict[dt.datetime, str] = {}
    day = since
    while day.date() <= until.date():
        out.update(parse_listing(getter(list_url(product, day - dt.timedelta(seconds=1))).decode()))
        day = dt.datetime.combine(day.date() + dt.timedelta(days=1), dt.time(0, 0, 1), UTC)
    return {t: k for t, k in sorted(out.items()) if since <= t <= until}


@dataclass(frozen=True)
class Box:
    """Rows run north to south, columns west to east; (row, col) is the spot's own pixel in the crop."""
    lat: float
    lon: float
    half_rows: int
    half_cols: int

    @property
    def km(self) -> tuple[float, float]:
        """(km per row, km per column)."""
        return 0.01 * KM_PER_DEG, 0.01 * KM_PER_DEG * math.cos(math.radians(self.lat))


LAT1, LON1, NI, NJ, STEP = 54.995, -129.995, 7000, 3500, 0.01


def pixel(lat: float, lon: float) -> tuple[int, int]:
    return round((LAT1 - lat) / STEP), round((lon - LON1) / STEP)


def covered(lat: float, lon: float, margin: int = 0) -> bool:
    j, i = pixel(lat, lon)
    return margin <= j < NJ - margin and margin <= i < NI - margin


def decode(blob: bytes) -> np.ndarray:
    """The whole national grid, as the library gives it: a float32 copy beside it would cost the small server 98 MB more."""
    import eccodes
    g = eccodes.codes_new_from_message(gzip.decompress(blob))
    try:
        got = (eccodes.codes_get(g, "Ni"), eccodes.codes_get(g, "Nj"),
               round(eccodes.codes_get(g, "latitudeOfFirstGridPointInDegrees"), 3),
               round(eccodes.codes_get(g, "longitudeOfFirstGridPointInDegrees") - 360.0, 3))
        if got != (NI, NJ, LAT1, LON1):
            raise ValueError(f"MRMS grid changed: {got}")
        return eccodes.codes_get_values(g).reshape(NJ, NI)
    finally:
        eccodes.codes_release(g)


def crop(grid: np.ndarray, box: Box, fill: float) -> np.ndarray:
    """The box from the national grid; pixels off the edge are `fill`."""
    j, i = pixel(box.lat, box.lon)
    out = np.full((2 * box.half_rows + 1, 2 * box.half_cols + 1), fill, dtype="f4")
    j0, i0 = j - box.half_rows, i - box.half_cols
    js, je, is_, ie = max(0, j0), min(NJ, j + box.half_rows + 1), max(0, i0), min(NI, i + box.half_cols + 1)
    if js < je and is_ < ie:
        out[js - j0:je - j0, is_ - i0:ie - i0] = grid[js:je, is_:ie]
    return out


def echo(dbz: np.ndarray, flag: np.ndarray) -> np.ndarray:
    """dBZ that reaches the ground: NO_ECHO where the flag says nothing falls, NaN where radar doesn't see."""
    out = np.where((flag > 0) & (dbz > NO_ECHO), dbz, NO_ECHO).astype("f4")
    out[(flag <= NO_COVER) | (dbz <= -900)] = np.nan
    return out


def rate(dbz, flag) -> np.ndarray:
    """Liquid rate, mm/h, with MRMS's own relations (Zhang and others 2016): snow Z=75R^2, steady rain Z=200R^1.6,
    convective Z=300R^1.4, tropical Z=250R^1.2. Hail caps at 53 dBZ."""
    dbz, flag = np.asarray(dbz, "f8"), np.asarray(flag)
    z = 10.0 ** (np.minimum(dbz, 53.0) / 10.0)
    r = (z / 200.0) ** (1 / 1.6)
    r = np.where(flag == SNOW, np.sqrt(z / 75.0), r)
    r = np.where((flag == STORM) | (flag == HAIL), (z / 300.0) ** (1 / 1.4), r)
    r = np.where((flag == 91) | (flag == 96), (z / 250.0) ** (1 / 1.2), r)
    return np.where((flag > 0) & (dbz > NO_ECHO), r, 0.0)
