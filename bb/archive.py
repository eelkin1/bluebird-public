"""Which model runs Bluebird would have had at each past issuance, and whether AWS still has them.

For each past tenting night and each K-ville issuance time (16:22 and 21:34 local), pick the
newest cycle that would have been usable then (cycle time + availability guess from config),
and check that the files covering the night (18:00 to 08:00 local) still exist on NOAA's AWS
buckets: NBM percentiles (00/06/12/18Z only), NBM core, and HRRR (synoptic cycles run to 48 h,
others to 18 h). Existence is checked with a 4-byte range read of each .idx file.
"""

from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config, grib


def issuance_utc(night: date, hhmm: str, tz: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(night.year, night.month, night.day, h, m, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def night_window_utc(night: date, tz: str, start_h: int, end_h: int) -> tuple[datetime, datetime]:
    z = ZoneInfo(tz)
    a = datetime(night.year, night.month, night.day, start_h, tzinfo=z)
    nxt = night + timedelta(days=1)
    b = datetime(nxt.year, nxt.month, nxt.day, end_h, tzinfo=z)
    return a.astimezone(timezone.utc), b.astimezone(timezone.utc)


def pick_cycle(issue: datetime, every_h: int, latency_h, need_until: datetime,
               max_fhour_for=lambda c: 10**6) -> datetime | None:
    """Newest cycle (multiple of every_h) usable at `issue` whose range reaches need_until.

    `latency_h` is hours from cycle time to usable: a number, or a dict keyed by cycle hour
    ("18") with a "default" (NBM's 18Z percentiles land about an hour later than the rest).
    """
    def lat(c: datetime) -> float:
        if isinstance(latency_h, dict):
            return float(latency_h.get(c.strftime("%H"), latency_h["default"]))
        return float(latency_h)

    c = issue.replace(minute=0, second=0, microsecond=0)
    c -= timedelta(hours=c.hour % every_h)
    for _ in range(72 // every_h + 1):
        if c + timedelta(hours=lat(c)) <= issue and \
                (need_until - c).total_seconds() / 3600 <= max_fhour_for(c):
            return c
        c -= timedelta(hours=every_h)
    return None


def hrrr_max_fhour(c: datetime) -> int:
    return 48 if c.hour % 6 == 0 else 18


def fhours(cycle: datetime, a: datetime, b: datetime) -> tuple[int, int]:
    return int((a - cycle).total_seconds() // 3600), int((b - cycle).total_seconds() // 3600)


def plan(nights: list[date], cfg: dict | None = None) -> list[dict]:
    """The files each (night, issuance, product) needs: first and last forecast hour of the night."""
    cfg = cfg or config.load("models")
    sp = cfg["spikes"]["archive"]
    lat = cfg["availability_guess_h"]
    tz = "America/New_York"
    rows = []
    for night in nights:
        a, b = night_window_utc(night, tz, *sp["night_local_hours"])
        for hhmm in cfg["kville_issuances_local"]:
            iss = issuance_utc(night, hhmm, tz)
            choices = {
                "nbm_qmd": pick_cycle(iss, 6, lat["nbm_qmd"], b),
                "nbm_core": pick_cycle(iss, 1, lat["nbm_core"], b),
                "hrrr": pick_cycle(iss, 1, {"default": lat["hrrr_hourly"], **{h: lat["hrrr_synoptic"] for h in ("00", "06", "12", "18")}},
                                   b, hrrr_max_fhour),
            }
            for prod, c in choices.items():
                f0, f1 = fhours(c, max(a, c + timedelta(hours=1)), b) if c else (None, None)
                urls = []
                if c:
                    ymd, hh = c.strftime("%Y%m%d"), c.strftime("%H")
                    for f in sorted({max(f0, 1 if prod != "hrrr" else 0), f1}):
                        if prod == "nbm_qmd":
                            urls.append(f"{cfg['nbm']['bucket']}/" + cfg["nbm"]["qmd_path"].format(ymd=ymd, hh=hh, fff=f"{f:03d}"))
                        elif prod == "nbm_core":
                            urls.append(f"{cfg['nbm']['bucket']}/" + cfg["nbm_core_path"].format(ymd=ymd, hh=hh, fff=f"{f:03d}"))
                        else:
                            urls.append(f"{cfg['hrrr']['bucket']}/" + cfg["hrrr"]["sfc_path"].format(ymd=ymd, hh=hh, ff=f"{f:02d}"))
                rows.append({"night": night.isoformat(), "issuance": hhmm, "product": prod,
                             "cycle": c.strftime("%Y%m%dT%HZ") if c else None,
                             "fhours": [f0, f1], "urls": urls})
    return rows


def exists(url: str, getter=grib.http_get) -> bool:
    try:
        return len(getter(url + ".idx", "bytes=0-3")) > 0
    except OSError:
        return False


def check(rows: list[dict], workers: int = 16, getter=grib.http_get) -> list[dict]:
    urls = sorted({u for r in rows for u in r["urls"]})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        ok = dict(zip(urls, pool.map(lambda u: exists(u, getter), urls)))
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if k != "urls"}
        r["available"] = bool(r["cycle"]) and all(ok[u] for u in rows_urls(r, rows))
        out.append(r)
    return out


def rows_urls(r: dict, rows: list[dict]) -> list[str]:
    for x in rows:
        if (x["night"], x["issuance"], x["product"]) == (r["night"], r["issuance"], r["product"]):
            return x["urls"]
    return []


def nights_from_csv(path: str, seasons: dict[str, tuple[str, str]]) -> list[date]:
    """Nights in the label table, limited per season to [first, last] month-day strings."""
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = date.fromisoformat(row["night_ET"])
            lo, hi = seasons.get(row["season"], (None, None))
            if lo and lo <= d.isoformat() <= hi:
                out.append(d)
    return sorted(set(out))


def qmd_contents(cycle_label: str, getter=grib.http_get, cfg: dict | None = None) -> dict:
    """What 2 m temperature percentiles an NBM qmd cycle carries.

    hourly_levels: % levels of instantaneous TMP at f012 (21 since NBM v5, 0 before).
    min_windows: overnight-minimum windows with % levels, from f018..f042 every 6 h.
    """
    cfg = cfg or config.load("models")
    c = datetime.strptime(cycle_label, "%Y%m%dT%HZ")
    ymd, hh = c.strftime("%Y%m%d"), c.strftime("%H")

    def idx(f: int) -> list[grib.IdxEntry]:
        url = f"{cfg['nbm']['bucket']}/" + cfg["nbm"]["qmd_path"].format(ymd=ymd, hh=hh, fff=f"{f:03d}")
        try:
            return grib.parse_idx(getter(url + ".idx", None).decode())
        except OSError:
            return []

    tmp = [e for e in grib.select(idx(12), "TMP", "2 m above ground")
           if e.forecast == "12 hour fcst" and e.extra.endswith("% level")]
    windows = {}
    for f in (18, 24, 30, 36, 42):
        for e in grib.select(idx(f), "TMP", "2 m above ground"):
            if e.forecast.endswith("hour min fcst") and e.extra.endswith("% level"):
                windows.setdefault(e.forecast, 0)
                windows[e.forecast] += 1
    return {"cycle": cycle_label, "hourly_levels": len(tmp), "min_windows": windows}
