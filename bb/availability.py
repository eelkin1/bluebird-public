"""S6: when each model run actually becomes usable, from S3 LastModified times.

For each product in config `availability_files`, each sampled cycle over the last N days and
each marker forecast hour, list the exact key and take LastModified - cycle time. NOAA writes
files once, so LastModified is the moment the file appeared (a later re-upload would show as
an outlier, which the 90th percentile and max make visible).
"""

from __future__ import annotations

import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from bb import buckets, config, grib


def jobs(now: datetime, days: int, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or config.load("models")
    out = []
    today = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    for name, spec in cfg["availability_files"].items():
        for d in range(1, days + 1):
            day = today - timedelta(days=d)
            for hh in spec["cycles"]:
                cycle = day.replace(hour=int(hh))
                for f in spec["fhours"]:
                    key = spec["key"].format(ymd=day.strftime("%Y%m%d"), hh=hh, f2=f"{f:02d}", f3=f"{f:03d}", f=f)
                    out.append({"product": name, "cycle": cycle, "fhour": f,
                                "bucket": spec["bucket"], "key": key})
    return out


def delays(job_list: list[dict], workers: int = 16, getter=grib.http_get) -> list[dict]:
    def one(j: dict) -> dict:
        try:
            objs = [o for o in buckets.list_objects(j["bucket"], j["key"], getter=getter) if o.key == j["key"]]
        except Exception as exc:  # noqa: BLE001
            return {**j, "delay_min": None, "error": f"{type(exc).__name__}"}
        if not objs:
            return {**j, "delay_min": None, "error": "missing"}
        return {**j, "delay_min": round((objs[0].last_modified - j["cycle"]).total_seconds() / 60, 1)}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, job_list))


def summarize(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["product"], r["cycle"].strftime("%H"), r["fhour"]), []).append(r)
    out = []
    for (prod, hh, f), rs in sorted(groups.items()):
        vals = sorted(r["delay_min"] for r in rs if r["delay_min"] is not None)
        if vals:
            p90 = vals[min(len(vals) - 1, int(round(0.9 * (len(vals) - 1))))]
            row = {"median_min": statistics.median(vals), "p90_min": p90, "max_min": vals[-1]}
        else:
            row = {"median_min": None, "p90_min": None, "max_min": None}
        out.append({"product": prod, "cycle": f"{hh}Z", "fhour": f, "n": len(rs),
                    "missing": len(rs) - len(vals), **row})
    return out


def burst(urls: list[str], workers: int, getter=grib.http_get) -> dict:
    """S6 rate check: fetch each URL's first bytes in parallel; count throttling responses."""
    import time
    import urllib.error

    def one(u: str) -> tuple[str, float]:
        t0 = time.monotonic()
        try:
            getter(u, "bytes=0-63")
            return "ok", time.monotonic() - t0
        except urllib.error.HTTPError as exc:
            return f"http_{exc.code}", time.monotonic() - t0
        except OSError as exc:
            return type(exc).__name__, time.monotonic() - t0

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        res = list(pool.map(one, urls))
    outcomes: dict[str, int] = {}
    for o, _ in res:
        outcomes[o] = outcomes.get(o, 0) + 1
    secs = sorted(s for _, s in res)
    throttled = sum(n for o, n in outcomes.items() if o in ("http_429", "http_503", "http_403"))
    return {"requests": len(urls), "workers": workers, "outcomes": outcomes,
            "throttled": throttled, "seconds_total": round(time.monotonic() - t0, 2),
            "p50_s": round(secs[len(secs) // 2], 3) if secs else None,
            "p95_s": round(secs[int(0.95 * (len(secs) - 1))], 3) if secs else None}
