"""NBM 2 m temperature percentiles at a point, from NOAA's AWS bucket (GRIB2 by byte range).

The qmd files carry 2 m temperature at percentile levels 0-100% by 5 for every forecast hour.
Each level is one GRIB2 message (about 5 MB, CONUS 2.5 km); we fetch only the levels in
config and read the nearest grid point. Kelvin in, kelvin out.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config, grib


@dataclass(frozen=True)
class Cycle:
    init: datetime  # UTC

    @property
    def ymd(self) -> str:
        return self.init.strftime("%Y%m%d")

    @property
    def hh(self) -> str:
        return self.init.strftime("%H")

    def label(self) -> str:
        return self.init.strftime("%Y%m%dT%HZ")


def qmd_url(cycle: Cycle, fhour: int, cfg: dict | None = None) -> str:
    cfg = cfg or config.load("models")["nbm"]
    path = cfg["qmd_path"].format(ymd=cycle.ymd, hh=cycle.hh, fff=f"{fhour:03d}")
    return f"{cfg['bucket']}/{path}"


def night_fhours(cycle: Cycle, tz: str, start_local: int, end_local: int,
                max_fhour: int = 60) -> list[int]:
    """Forecast hours whose valid time falls in the first coming night [start_local, end_local].

    Walks hourly valid times from f001 and takes the first run that starts at local hour
    `start_local` and ends at local hour `end_local` (next morning), both inclusive. Hourly
    steps only; S5b checks each model's native step before this is used past 36 hours.
    """
    zone = ZoneInfo(tz)
    hours: list[int] = []
    for f in range(1, max_fhour + 1):
        local_hour = (cycle.init + timedelta(hours=f)).astimezone(zone).hour
        if not hours and local_hour != start_local:
            continue
        hours.append(f)
        if local_hour == end_local and len(hours) > 1:
            return hours
    raise ValueError(f"night {start_local}-{end_local} not complete within f{max_fhour:03d}")


def percentile_entries(idx: list[grib.IdxEntry], fhour: int, percentiles: list[int]) -> list[grib.IdxEntry]:
    want = {f"{p}% level": p for p in percentiles}
    fc = f"{fhour} hour fcst"
    rows = [e for e in grib.select(idx, "TMP", "2 m above ground")
            if e.forecast == fc and e.extra in want]
    found = {e.extra for e in rows}
    missing = [p for p in percentiles if f"{p}% level" not in found]
    if missing:
        raise LookupError(f"f{fhour:03d}: percentiles {missing} not in idx")
    return sorted(rows, key=lambda e: want[e.extra])


@dataclass
class PullResult:
    cycle: str
    place: str
    fhours: list[int]
    percentiles: list[int]
    rows: list[dict]
    messages: int
    bytes: int
    seconds_idx: float
    seconds_messages: float
    seconds_decode: float
    seconds_total: float

    def to_dict(self) -> dict:
        return asdict(self)


def pull_percentiles(cycle: Cycle, place_key: str, fhours: list[int], percentiles: list[int],
                     workers: int = 8, getter=grib.http_get) -> PullResult:
    place = config.place(place_key)
    t0 = time.monotonic()
    urls = {f: qmd_url(cycle, f) for f in fhours}
    with_idx = grib.fetch_text_many([u + ".idx" for u in urls.values()], workers, getter)
    jobs: list[tuple[str, grib.IdxEntry]] = []
    for f, text in zip(fhours, with_idx):
        idx = grib.parse_idx(text)
        jobs += [(urls[f], e) for e in percentile_entries(idx, f, percentiles)]
    t1 = time.monotonic()
    messages = grib.fetch_messages(jobs, workers=workers, getter=getter)
    t2 = time.monotonic()
    rows = []
    for (url, e), msg in zip(jobs, messages):
        pv = grib.point_value(msg, place["lat"], place["lon"])
        f = int(e.forecast.split()[0])
        rows.append({"fhour": f, "percentile": int(e.extra.split("%")[0]), "value_k": round(pv.value, 2),
                     "valid_utc": pv.valid, "grid_lat": round(pv.grid_lat, 4),
                     "grid_lon": round(pv.grid_lon, 4), "distance_km": round(pv.distance_km, 2),
                     "units": pv.units})
    t3 = time.monotonic()
    return PullResult(cycle.label(), place_key, fhours, percentiles, rows, len(messages),
                      sum(len(m) for m in messages), round(t1 - t0, 2), round(t2 - t1, 2),
                      round(t3 - t2, 2), round(t3 - t0, 2))


def latest_cycle(now: datetime, getter=grib.http_get, max_back_h: int = 12) -> Cycle:
    """Newest hourly cycle whose f001 idx exists (NBM runs every hour)."""
    base = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for back in range(1, max_back_h + 1):
        c = Cycle(base - timedelta(hours=back))
        try:
            getter(qmd_url(c, 1) + ".idx", None)
            return c
        except OSError:
            continue
    raise LookupError(f"no NBM cycle found in the last {max_back_h} hours")
