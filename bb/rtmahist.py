"""RTMA 2 m temperature history at named points (level 2.2: the Weather Channel proxy).

For each night in config (`rtma_history`), the hourly RTMA analyses from start_h to end_h local
are read by byte range from NOAA's AWS archive: the .idx says where the 2 m temperature message
sits, one ranged GET fetches it (about 6 MB), and the field is decoded once for all points
(nearest grid point, 2.5 km grid). Messages are never written to disk. One CSV per winter;
a missing hour is a row with empty values and is listed as a gap.
"""

from __future__ import annotations

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import analysis, config, grib, net


def _cfg() -> dict:
    return config.load("climo")


def nights(winter: int, cfg: dict | None = None) -> list[date]:
    r = (cfg or _cfg())["rtma_history"]
    a = date(winter, *map(int, r["first_mmdd"].split("-")))
    b = date(winter, *map(int, r["last_mmdd"].split("-")))
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def valid_times(winter: int, cfg: dict | None = None) -> list[datetime]:
    """UTC top-of-hour times covering start_h..end_h local of every night (no duplicates;
    across a clock change the local clock hours that exist are used)."""
    cfg = cfg or _cfg()
    r = cfg["rtma_history"]
    z = ZoneInfo(cfg["night"]["tz"])
    out = set()
    for d in nights(winter, cfg):
        a = datetime(d.year, d.month, d.day, r["start_h"], tzinfo=z).astimezone(timezone.utc)
        nxt = d + timedelta(days=1)
        b = datetime(nxt.year, nxt.month, nxt.day, r["end_h"], tzinfo=z).astimezone(timezone.utc)
        t = a
        while t <= b:
            out.add(t)
            t += timedelta(hours=1)
    return sorted(out)


def _nocache_get(url: str, rng: str | None) -> bytes:
    return net.default().get(url, rng, cache=False)


def values_at(message: bytes, points: list[tuple[float, float]]) -> tuple[str, list[tuple[float, float]]]:
    """Decode one GRIB message once; (valid YYYYMMDDHHMM, [(value, km to grid point)])."""
    import eccodes

    gid = eccodes.codes_new_from_message(message)
    try:
        vals = eccodes.codes_get_values(gid)
        out = []
        for lat, lon in points:
            idx, _, _, km = grib._nearest(eccodes, gid, lat, lon)
            out.append((float(vals[idx]), km))
        valid = f"{eccodes.codes_get(gid, 'validityDate'):08d}{eccodes.codes_get(gid, 'validityTime'):04d}"
        return valid, out
    finally:
        eccodes.codes_release(gid)


def one_hour(valid: datetime, cfg: dict, idx_getter=grib.http_get, msg_getter=_nocache_get) -> dict:
    r = cfg["rtma_history"]
    places = [config.place(p) for p in r["points"]]
    u = analysis.url(r["kind"], valid)
    row = {"valid_utc": valid.strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        idx = grib.parse_idx(idx_getter(u + ".idx", None).decode())
    except Exception as exc:  # noqa: BLE001  (a missing hour is a gap, not a failure)
        row["gap"] = f"idx: {type(exc).__name__}"
        return row
    hit = [e for e in grib.select(idx, "TMP", "2 m above ground") if e.forecast == "anl"]
    if len(hit) != 1:
        row["gap"] = f"TMP 2 m found {len(hit)} times"
        return row
    msg = msg_getter(u, hit[0].range_header())
    v, vals = values_at(msg, [(p["lat"], p["lon"]) for p in places])
    if v != valid.strftime("%Y%m%d%H00"):
        raise ValueError(f"RTMA message valid {v}, wanted {valid:%Y%m%d%H00}")
    for name, (val, km) in zip(r["points"], vals):
        row[f"t_{name}_k"] = round(val, 2)
        row[f"km_{name}"] = round(km, 2)
    return row


def fetch_winter(winter: int, cfg: dict | None = None, hour_fn=one_hour) -> list[dict]:
    cfg = cfg or _cfg()
    times = valid_times(winter, cfg)
    with ThreadPoolExecutor(max_workers=cfg["rtma_history"]["workers"]) as pool:
        return list(pool.map(lambda t: hour_fn(t, cfg), times))


def columns(cfg: dict | None = None) -> list[str]:
    pts = (cfg or _cfg())["rtma_history"]["points"]
    return ["valid_utc"] + [f"t_{p}_k" for p in pts] + [f"km_{p}" for p in pts] + ["gap"]


def winter_path(winter: int, cfg: dict | None = None):
    return config.ROOT / (cfg or _cfg())["rtma_history"]["dir"] / f"rtma_t2m_{winter}.csv"


def write_winter(winter: int, rows: list[dict], cfg: dict | None = None):
    p = winter_path(winter, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns(cfg), lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in columns(cfg)})
    p.write_text(buf.getvalue())
    return p


def load_winter(winter: int, cfg: dict | None = None) -> list[dict]:
    """Rows with floats (K) or None, keyed by the CSV columns."""
    out = []
    with open(winter_path(winter, cfg), newline="") as f:
        for r in csv.DictReader(f):
            out.append({k: (r[k] if k in ("valid_utc", "gap") else (float(r[k]) if r[k] else None))
                        for k in r})
    return out
