"""- Issuances: the Mondays in data/tripwire/gefs_<winter>.csv; the 00Z ECMWF ENS run of that day (control +
  50 members, 0.25 deg open data; Google's mirror, then ECMWF's AWS copy).
- Day k (3..7) is the local day D + k - 1, taken as 06Z to 06Z: forecast hours 24(k-1)+6 to 24k+6, four
  native 6-hour buckets (ENS steps are 3-hourly to 144 h and 6-hourly after; only the 6-hour ones are read).
- Per member and bucket (f-6, f]: liquid (m) = tp(f) - tp(f-6) (tp accumulates from the start);
  snow fraction = mean of the precipitation-type flags at f-6 and f, where snow (5) and wet snow (6) count 1,
  mixed rain and snow (7) 0.5, and everything else 0 (GEFS CSNOW is also snow only, no sleet);
  snowfall (m) = liquid x fraction x 10 (config tripwires gefs.snow_ratio).
- Odds = share of members with the day's snowfall at or above 1 in (snow_lo) and 4 in (snow_hi). Nearest point.

    python -m bb.btecsnow fetch [--winter 2024-25] [--limit N] [--workers 16]

Writes data/tripwire/ecmwf_<winter>.csv with the GEFS table's columns; a rerun resumes after the last issuance
written. Each message is decoded once for all four places. Labelled a derived recipe: the live European vote
comes from Open-Meteo's own snowfall, which may differ.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import config, grib, tripgefs, tripnbm, tripreplay

COLS = tripnbm.COLS
BASES = ["https://storage.googleapis.com/ecmwf-open-data", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"]
SNOW_FLAG = {5: 1.0, 6: 1.0, 7: 0.5}
DAYS = range(3, 8)


def out_path(winter: str) -> Path:
    return Path("data/tripwire") / f"ecmwf_{winter}.csv"


def issuances(winter: str) -> list[date]:
    with open(Path("data/tripwire") / f"gefs_{winter}.csv") as f:
        return sorted({date.fromisoformat(r["issued"]) for r in csv.DictReader(f)})


def fhours() -> list[int]:
    return list(range(24 * (DAYS[0] - 1), 24 * DAYS[-1] + 7, 6))       # 48 .. 174: bucket starts and ends


def key(c: datetime, f: int) -> str:
    return f"{c:%Y%m%d}/{c:%H}z/ifs/0p25/enfo/{c:%Y%m%d%H}0000-{f}h-enfo-ef"


def entries(index_text: str) -> dict[tuple[str, str], grib.IdxEntry]:
    """ECMWF's JSON index -> {(param, member): entry}; member "cf" or "pf01".."pf50"."""
    out = {}
    for i, line in enumerate(index_text.splitlines()):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("param") not in ("tp", "ptype"):
            continue
        m = "cf" if r.get("type") == "cf" else f"pf{int(r['number']):02d}"
        off, n = int(r["_offset"]), int(r["_length"])
        out[(r["param"], m)] = grib.IdxEntry(i, off, off + n - 1, r.get("date", ""), r["param"], "sfc",
                                             r.get("step", ""), m)
    return out


def snow_fraction(a: float | None, b: float | None) -> float:
    return (SNOW_FLAG.get(int(round(a or 0)), 0.0) + SNOW_FLAG.get(int(round(b or 0)), 0.0)) / 2.0


def day_totals(vals: dict, place: str) -> dict[int, dict[str, float]]:
    """vals[(param, member, f)][place] -> {day k: {member: snowfall m}} (members complete for every bucket)."""
    ratio = float(tripgefs.cfg()["snow_ratio"])
    mems = sorted({m for (_, m, _) in vals})
    out: dict[int, dict[str, float]] = {}
    for k in DAYS:
        ends = [24 * (k - 1) + 6 + 6 * j for j in range(1, 5)]
        for m in mems:
            tot = 0.0
            for f in ends:
                need = [("tp", m, f), ("tp", m, f - 6), ("ptype", m, f), ("ptype", m, f - 6)]
                if any(n not in vals or vals[n].get(place) is None for n in need):
                    tot = None
                    break
                liq = max(vals[("tp", m, f)][place] - vals[("tp", m, f - 6)][place], 0.0)
                tot += liq * snow_fraction(vals[("ptype", m, f - 6)][place], vals[("ptype", m, f)][place]) * ratio
            if tot is not None:
                out.setdefault(k, {})[m] = tot
    return out


def rows_for(issued: date, c: datetime, vals: dict, places: dict) -> list[dict]:
    thr = config.load("tripwires")["gefs"]["hazards"]
    rows = []
    for p in places:
        for k, by_m in sorted(day_totals(vals, p).items()):
            n = len(by_m)
            if n < 40:                                   # most of the 51 members, or no row
                continue
            for hz, t in thr.items():
                share = sum(1 for v in by_m.values() if v >= t - 1e-9) / n
                rows.append({"issued": issued.isoformat(), "day": k, "date": (issued + timedelta(days=k - 1)).isoformat(),
                             "place": p, "hazard": hz, "p": round(share, 4), "cycle": f"ecmwf {c:%Y%m%dT%HZ} n={n}"})
    return rows


def _point_values(msg: bytes, places: dict, cache: dict) -> dict[str, float]:
    import eccodes
    gid = eccodes.codes_new_from_message(msg)
    try:
        g = str(eccodes.codes_get(gid, "md5GridSection"))
        if g not in cache:
            cache[g] = {p: grib._nearest(eccodes, gid, v["lat"], v["lon"])[0] for p, v in places.items()}
        idx = cache[g]
        vals = eccodes.codes_get_double_elements(gid, "values", [idx[p] for p in places])
        return {p: float(v) for p, v in zip(places, vals)}
    finally:
        eccodes.codes_release(gid)


def fetch_issuance(issued: date, places: dict, workers: int = 16, getter=grib.http_get) -> tuple[datetime, dict]:
    c = datetime(issued.year, issued.month, issued.day, 0, tzinfo=timezone.utc)
    last = None
    for base in BASES:
        try:
            jobs, keys = [], []
            for f in fhours():
                ent = entries(getter(f"{base}/{key(c, f)}.index").decode())
                for (param, m), e in ent.items():
                    jobs.append((f"{base}/{key(c, f)}.grib2", e))
                    keys.append((param, m, f))
            if not jobs:
                raise LookupError("no tp/ptype in the index")
            cache: dict = {}
            vals = {}
            step = 400
            for i in range(0, len(jobs), step):                # batches keep memory to ~0.4 GB
                msgs = grib.fetch_messages(jobs[i:i + step], workers=workers, getter=getter)
                for k_, msg in zip(keys[i:i + step], msgs):
                    vals[k_] = _point_values(msg, places, cache)
            return c, vals
        except (OSError, LookupError, ValueError) as e:
            last = e
    raise LookupError(f"ecmwf {c:%Y%m%dT%HZ}: {type(last).__name__}: {last}"[:200])


def fetch(winter: str, limit: int | None = None, workers: int = 16) -> int:
    pl = config.load("places")["places"]
    places = {p: {"lat": pl[p]["lat"], "lon": pl[p]["lon"]} for p in tripreplay.cfg()["replay"]["places"]}
    path = out_path(winter)
    done = set()
    if path.exists():
        with open(path) as f:
            done = {r["issued"] for r in csv.DictReader(f)}
    todo = [d for d in issuances(winter) if d.isoformat() not in done][:limit]
    new = not path.exists()
    for d in todo:
        try:
            c, vals = fetch_issuance(d, places, workers)
        except LookupError as e:
            print(f"skip {d}: {e}", file=sys.stderr)
            continue
        rows = rows_for(d, c, vals, places)
        with open(path, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS)
            if new:
                w.writeheader()
                new = False
            w.writerows(rows)
        print(f"{d}: {len(rows)} rows", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.btecsnow")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--winter", default="2024-25")
    f.add_argument("--limit", type=int)
    f.add_argument("--workers", type=int, default=16)
    a = ap.parse_args(argv)
    return fetch(a.winter, a.limit, a.workers)


if __name__ == "__main__":
    sys.exit(main())
