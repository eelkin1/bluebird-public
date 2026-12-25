"""Trip-wire replay part 3: GEFS snow odds for days 3-7, one morning a week (level 2.6, option B).

Recipe JC-36 (level 4.5 reuses it). For a Monday issuance D, the 00Z GEFS run of D (control gec00
and members gep01..gep30, 0.25 deg). Day k is the local day D + k - 1, taken as 06Z to 06Z, i.e.
forecast hours 24(k-1)+6 to 24k+6, covered by four native 6-hour buckets. Per member and bucket:
snowfall (m) = APCP (kg m-2 = mm liquid) / 1000 x CSNOW (6-hour average, 0-1) x 10. Summed over the
day; odds = share of members at or above 1 in (snow_lo) and 4 in (snow_hi). Nearest grid point.

    python -m bb.tripgefs fetch [--winter 2024-25] [--limit N]

Writes `data/tripwire/gefs_<winter>.csv` with the NBM table's columns (issued, day, date, place,
hazard, p, cycle); a rerun resumes after the last issuance written. Messages decoded in memory.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, grib, net, tripnbm, tripreplay

COLS = tripnbm.COLS


def cfg() -> dict:
    return config.load("tripwires")["gefs"]


def members() -> list[str]:
    return ["gec00"] + [f"gep{i:02d}" for i in range(1, cfg()["members"] + 1)]


def cycle(issued: date) -> datetime:
    return datetime(issued.year, issued.month, issued.day, cfg()["cycle_utc"], tzinfo=timezone.utc)


def url(member: str, c: datetime, f: int) -> str:
    g = config.load("models")["native_step_sources"]["gefs"]
    prefix = g["prefix"].replace("gec00", member).format(ymd=f"{c:%Y%m%d}", hh=f"{c:%H}")
    return f"{g['bucket']}/{prefix}{f:03d}"


def day_buckets(day: int, c: datetime, issued: date | None = None) -> list[int]:
    """Forecast hours whose 6-hour bucket ends inside day `day` (06Z-06Z) of a run at `c`. With
    `issued` (the hourly Now refresh) the run may be from another date than the issuance."""
    b = cfg()["bucket_h"]
    if issued is None:
        start = 24 * (day - 1) + 6 - c.hour
    else:
        d0 = datetime(issued.year, issued.month, issued.day, 6, tzinfo=timezone.utc) + timedelta(days=day - 1)
        start = int((d0 - c).total_seconds() // 3600)
    return [start + b * i for i in range(1, 24 // b + 1)]


def refresh_run(now: datetime, exists) -> datetime | None:
    """The newest GEFS run (00/06/12/18Z) that should be out by `now` (config/runs.yaml expect_h)
    and whose last needed file exists (`exists(url)`), or None. For the hourly Now refresh."""
    rc = config.load("runs")["products"]["gefs"]
    t = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for back in range(0, 25):
        c = t - timedelta(hours=back)
        if c.hour % 6 or c + timedelta(hours=float(rc["expect_h"])) > now:
            continue
        issued = now.astimezone(ZoneInfo("America/New_York")).date()
        last = max(day_buckets(max(cfg()["days"]), c, issued))
        if exists(url("gec00", c, last) + ".idx"):
            return c
    return None


def labels(f: int) -> dict[str, str]:
    b = cfg()["bucket_h"]
    return {"APCP": f"{f - b}-{f} hour acc fcst", "CSNOW": f"{f - b}-{f} hour ave fcst"}


def issuances(winter: str) -> list[date]:
    """The sample's Mondays. A season with `months` in config (the warm season: April and November
    only, the months a snow wire can matter at these stations) keeps those months alone."""
    start, end = tripreplay.winter_dates(winter)
    months = (cfg().get("months") or {}).get(winter)
    d = start + timedelta(days=(cfg()["weekday"] - start.weekday()) % 7)
    out = []
    while d <= end:
        if not months or d.month in months:
            out.append(d)
        d += timedelta(days=7)
    return out


def snowfall_m(apcp_mm: float, csnow: float) -> float:
    return max(apcp_mm, 0.0) / 1000.0 * min(max(csnow, 0.0), 1.0) * cfg()["snow_ratio"]


def reduce(issued: date, c: datetime, totals: dict[tuple[int, str], dict[str, float]]) -> list[dict]:
    """totals[(day, place)][member] = day snowfall (m) -> one row per day, place and hazard."""
    rows = []
    for (day, p), by_m in sorted(totals.items()):
        n = len(by_m)
        for hz, thr in cfg()["hazards"].items():
            prob = sum(1 for v in by_m.values() if v >= thr - 1e-9) / n
            rows.append({"issued": issued.isoformat(), "day": day,
                         "date": (issued + timedelta(days=day - 1)).isoformat(), "place": p,
                         "hazard": hz, "p": round(prob, 4), "cycle": f"gefs {c:%Y%m%dT%HZ} n={n}"})
    return rows


def resolve(issued: date, idx_getter=None, run: datetime | None = None) -> list[tuple[tuple, str, grib.IdxEntry]]:
    """(key, url, entry) for every member, bucket and field; a member missing any file or field
    is left out (logged by n= in the cycle column). `run`: a newer run than the 00Z (Now refresh)."""
    c = run or cycle(issued)
    get = idx_getter or (lambda u: net.default().get(u, None, cache=False))
    hours = sorted({f for d in cfg()["days"] for f in day_buckets(d, c, issued if run else None)})
    files = [(m, f) for m in members() for f in hours]
    texts = grib.fetch_text_many([url(m, c, f) + ".idx" for m, f in files], cfg()["workers"],
                                 lambda u, r=None: _safe(get, u))
    jobs, bad = [], set()
    for (m, f), t in zip(files, texts):
        ents = grib.parse_idx(t) if t else []
        for var, fc in labels(f).items():
            e = next((x for x in ents if x.var == var and x.level == "surface" and x.forecast == fc), None)
            if e is None:
                bad.add(m)
            else:
                jobs.append(((m, f, var), url(m, c, f), e))
    return [j for j in jobs if j[0][0] not in bad]


def _safe(get, u: str) -> bytes:
    try:
        return get(u)
    except OSError:
        return b""


def issuance_rows(issued: date, idx_getter=None, msg_getter=None,
                  pts: dict[str, tuple[float, float]] | None = None, run: datetime | None = None,
                  members_out: dict | None = None, warm: bool = False) -> list[dict]:
    """`warm` (the live screen): snow in air too warm for it isn't counted, as in the briefing (bb.warmsnow)."""
    c = run or cycle(issued)
    jobs = resolve(issued, idx_getter, run)
    if not jobs:
        return [{"issued": issued.isoformat(), "day": "", "date": "", "place": "", "hazard": "gap",
                 "p": "", "cycle": ""}]
    msgs = grib.fetch_messages([(u, e) for _, u, e in jobs], cfg()["workers"],
                               msg_getter or (lambda u, r: net.default().get(u, r, cache=False)))
    pts = pts or tripnbm.points()
    field: dict[tuple, dict[str, float]] = {}
    for (key, _, _), m in zip(jobs, msgs):
        field[key] = tripnbm.values(m, pts)
    if warm:
        from bb import warmsnow
        hrs = {f for d in cfg()["days"] for f in day_buckets(d, c, issued if run else None)}
        snowy = {(m, f, p) for m in {k[0] for k in field} for f in hrs for p in pts
                 if field[(m, f, "APCP")][p] > 0 and field[(m, f, "CSNOW")][p] > 0}
        for m, f, p in warmsnow.steps(snowy, c, pts, idx_getter, msg_getter, int(cfg()["workers"])):
            field[(m, f, "CSNOW")][p] = 0.0
    totals: dict[tuple[int, str], dict[str, float]] = {}
    for d in cfg()["days"]:
        hrs = day_buckets(d, c, issued if run else None)
        for m in {k[0] for k in field}:
            for p in pts:
                totals.setdefault((d, p), {})[m] = sum(
                    snowfall_m(field[(m, f, "APCP")][p], field[(m, f, "CSNOW")][p]) for f in hrs)
    if members_out is not None:
        for (d, p), by_m in totals.items():
            members_out[((issued + timedelta(days=d - 1)).isoformat(), p)] = dict(by_m)
    return reduce(issued, c, totals)


def path(winter: str) -> Path:
    return tripreplay.out_dir() / f"gefs_{winter}.csv"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.tripgefs", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    fe = sub.add_parser("fetch")
    fe.add_argument("--winter", action="append")
    fe.add_argument("--limit", type=int)
    a = ap.parse_args(argv)
    winters = a.winter or list(config.load("tripwires")["replay"]["winters"])
    n = 0
    for w in winters:
        p = path(w)
        done = set()
        if p.exists():
            with open(p) as fh:
                done = {r["issued"] for r in csv.DictReader(fh)}
        for d in issuances(w):
            if d.isoformat() in done:
                continue
            if a.limit is not None and n >= a.limit:
                return 0
            rows = issuance_rows(d)
            new = not p.exists()
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", newline="") as fh:
                wr = csv.DictWriter(fh, fieldnames=COLS)
                if new:
                    wr.writeheader()
                wr.writerows(rows)
            n += 1
            print(f"{w} {d} {rows[0]['cycle'] or 'gap'} {len(rows)} rows", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
