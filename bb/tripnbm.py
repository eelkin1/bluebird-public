"""Trip-wire replay part 2: what NBM said each morning for days 1-10 (level 2.6; JC-34, JC-35).

For every issuance date D in the replay winters, the 7:12 am ET screen would have had NBM core
from 06Z and NBM qmd from 00Z (S6: usable 1.2 h and 7.6 h after the cycle); each falls back 6 h if
a file is missing. Day k is the local day D + k - 1, taken as 06Z to 06Z. Per place and day:

- snow (1 in, 4 in), ice (0.01 in; 0.10 in for "ice, all locations"): the largest of the day's four
  core 6-hour probabilities (a lower bound on the daily odds), days 1-2 only (core stops at 54 h);
- gust over 45 mph: the qmd 24-hour maximum P(gust > 21 m/s, 47 mph) for the day;
- rain 2 in (and 3 in, `rain_hi`): the larger of the two qmd 12-hour probabilities;
- cold (low at or below 15 °F): the qmd overnight-minimum window (00Z-18Z) as P(min <= 263.706 K)
  under a normal with the window's deterministic minimum and spread; not day 1.

    python -m bb.tripnbm fetch [--winter 2024-25] [--limit N] [--half 1|2]
    python -m bb.tripnbm merge

Writes `data/tripwire/nbm_<winter>.csv` (issued, day, date, place, hazard, p, cycle); a rerun
resumes after the last issuance written. GRIB messages are decoded in memory, never stored.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import config, grib, net, tripreplay

COLS = ["issued", "day", "date", "place", "hazard", "p", "cycle"]
COLD_K = None  # read from config at use


def cfg() -> dict:
    return config.load("tripwires")


def mcfg() -> dict:
    return config.load("models")


def url(kind: str, c: datetime, f: int) -> str:
    m = mcfg()
    path = m["nbm"]["qmd_path"] if kind == "qmd" else m["nbm_core_path"]
    return f"{m['nbm']['bucket']}/" + path.format(ymd=c.strftime("%Y%m%d"), hh=c.strftime("%H"), fff=f"{f:03d}")


def day_hours(day: int, cycle: datetime, issued: date) -> list[int]:
    """Forecast hours ending each 6-hour block of day `day` (06Z to 06Z), from `cycle`."""
    start = datetime(issued.year, issued.month, issued.day, cfg()["nbm"]["day_start_utc"], tzinfo=timezone.utc) \
        + timedelta(days=day - 1)
    base = int((start - cycle).total_seconds() // 3600)
    return [base + 6 * i for i in (1, 2, 3, 4)]


def plan(issued: date, cyc: dict[str, datetime], live: bool = False) -> list[dict]:
    """Every message wanted for one issuance, days 1-10: {key, kind, f, var, level, forecast,
    extra, optional}. `cyc` gives the run per product: core 06Z, qmd 00Z (the newest usable at
    7:12 ET; S6: core 1.2 h, qmd 7.6 h after the cycle).

    - snow (1 in, 4 in), ice (0.01 in, and 0.10 in for "ice, all locations"): core 6-hour
      probabilities, the four blocks of the 06Z-06Z day (days 1-2; past about 54 h NBM core has
      none, so those jobs are optional and a day missing a block is left out);
    - gust: qmd 24-hour maximum P(gust > 21 m/s) for exactly the 06Z-06Z day;
    - rain: the larger of the qmd 12-hour P(> 2 in) for 06-18Z and 18-06Z, and the same for 3 in
      (rain_hi). Tested on 717 days it is honest for the whole day; the Blend's own 24-hour chance
      is not: it said 50% or more and it happened 28% of the time (ops/prereg/rain-days.md, JC-FL-2);
    - cold: qmd overnight-minimum window 00Z-18Z of the day (deterministic and spread); not day 1."""
    fc = cfg()["nbm"]["fields"]
    days = list(cfg()["nbm"]["days"]) + list(cfg()["nbm"].get("ext_days", []))
    jobs = []
    for day in days:
        hrs = day_hours(day, cyc["core"], issued)
        begun = sum(1 for f in hrs if f - 6 < 0) if live else 0
        for hz in ("snow_lo", "snow_hi", "ice", "ice_hi"):
            spec = fc[hz]
            for f in hrs:
                if f > cfg()["nbm"]["core_prob_max_f"] or (live and f - 6 < 0):
                    continue
                jobs.append({"key": (day, hz), "kind": "core", "f": f, "var": spec["var"], "level": "surface",
                             "forecast": f"{f - 6}-{f} hour acc fcst", "extra": spec["extra"], "optional": True,
                             "need": 4 - begun})
        q = day_hours(day, cyc["qmd"], issued)
        end = q[-1]                         # the day's 06Z end, hours from the qmd run
        if not (live and end - 24 < 0):
            jobs.append({"key": (day, "gust"), "kind": "qmd", "f": end, "var": "GUST", "level": "10 m above ground",
                         "forecast": f"{end - 24}-{end} hour max fcst", "extra": fc["gust"]["extra"]})
        for f in (end - 12, end):           # 06-18Z and 18-06Z: the larger is a lower bound
            if live and f - 12 < 0:
                continue
            jobs.append({"key": (day, "rain"), "kind": "qmd", "f": f, "var": "APCP", "level": "surface",
                         "forecast": f"{f - 12}-{f} hour acc fcst", "extra": fc["rain"]["extra"]})
            jobs.append({"key": (day, "rain_hi"), "kind": "qmd", "f": f, "var": "APCP", "level": "surface", "optional": True,
                         "forecast": f"{f - 12}-{f} hour acc fcst", "extra": fc["rain_hi"]["extra"]})
        a = end - 30                        # 00Z of the day: the overnight-minimum window 00Z-18Z
        if a >= 12 and day >= 2:            # day 1's window began before 7:12 am
            for name, fore in (("cold_det", f"{a}-{a + 18} hour min fcst"),
                               ("cold_sd", f"{a}-{a + 18} hour StdDev fcst")):
                jobs.append({"key": (day, name), "kind": "qmd", "f": a + 18, "var": "TMP",
                             "level": "2 m above ground", "forecast": fore, "extra": ""})
    return jobs


def _same_extra(got: str, want: str) -> bool:
    """`prob >21` matches `prob >21.0922`"""
    got = got.split(":")[0].strip()
    if got == want:
        return True
    ga, wa = got.rpartition(">"), want.rpartition(">")
    if ga[1] != ">" or wa[1] != ">" or ga[0] != wa[0]:
        return False
    try:
        g, w = float(ga[2]), float(wa[2])
    except ValueError:
        return False
    return abs(g - w) <= 0.01 * max(abs(w), 1e-9)


def _match(entries: list[grib.IdxEntry], j: dict) -> grib.IdxEntry | None:
    for e in entries:
        if e.var == j["var"] and e.level == j["level"] and e.forecast == j["forecast"] \
                and _same_extra(e.extra, j["extra"]):
            return e
    return None


def cycles_for(issued: date) -> list[dict[str, datetime]]:
    """The runs to try, newest first: core 06Z then 00Z; qmd 00Z then the previous 18Z."""
    n = cfg()["nbm"]
    out = []
    for back in (0, 1):
        c = {}
        for kind in ("core", "qmd"):
            h = n["cycle_utc"][kind]
            c[kind] = datetime(issued.year, issued.month, issued.day, tzinfo=timezone.utc) + timedelta(hours=h) \
                - timedelta(hours=n["fallback_back_h"] * back)
        out.append(c)
    return out


def resolve(issued: date, idx_getter=None, cycles: list[dict[str, datetime]] | None = None
            ) -> tuple[dict | None, list[tuple[dict, str, grib.IdxEntry]]]:
    """The runs used and (job, url, idx entry) for every message, or (None, []) if no run pair
    has every required file and field. `cycles` (the hourly Now refresh) replaces the 7:12 am
    pairs with newer ones, newest first, and plans them `live`."""
    n = cfg()["nbm"]
    get = idx_getter or (lambda u: net.default().get(u, None, cache=False))
    for cyc in (cycles if cycles is not None else cycles_for(issued)):
        jobs = plan(issued, cyc, live=cycles is not None)
        files = sorted({(j["kind"], j["f"]) for j in jobs})
        try:
            texts = grib.fetch_text_many([url(k, cyc[k], f) + ".idx" for k, f in files], n["workers"],
                                         lambda u, r=None: get(u))
        except OSError:
            continue
        idx = {kf: grib.parse_idx(t) for kf, t in zip(files, texts)}
        out, ok = [], True
        for j in jobs:
            e = _match(idx[(j["kind"], j["f"])], j)
            if e is None:
                if j.get("optional"):
                    continue
                ok = False
                break
            out.append((j, url(j["kind"], cyc[j["kind"]], j["f"]), e))
        if ok:
            return cyc, out
    return None, []


def refresh_cycles(now: datetime) -> list[dict[str, datetime]]:
    """"""
    rc = config.load("runs")["products"]
    t = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    cores, qmds = [], []
    for back in range(0, 30):
        c = t - timedelta(hours=back)
        if len(cores) < 4 and c + timedelta(hours=float(rc["nbm_core"]["expect_h"])) <= now:
            cores.append(c)
        hh = c.strftime("%H")
        exp = float((rc["nbm_qmd"].get("expect_by_cycle") or {}).get(hh, rc["nbm_qmd"]["expect_h"]))
        if len(qmds) < 2 and c.hour in (0, 12) and c + timedelta(hours=exp) <= now:
            qmds.append(c)
    return [{"core": c, "qmd": q} for c in cores for q in qmds]


def points() -> dict[str, tuple[float, float]]:
    return {p: (config.place(p)["lat"], config.place(p)["lon"]) for p in cfg()["replay"]["places"]}


def values(message: bytes, pts: dict[str, tuple[float, float]]) -> dict[str, float]:
    """Every place's nearest-point value from one decode of the message (bb.grib's nearest-point
    and row-order handling)."""
    import eccodes
    gid = eccodes.codes_new_from_message(message)
    try:
        idx = {p: grib._nearest(eccodes, gid, la, lo)[0] for p, (la, lo) in pts.items()}
        vals = eccodes.codes_get_double_elements(gid, "values", list(idx.values()))
        return {p: float(v) for p, v in zip(idx, vals)}
    finally:
        eccodes.codes_release(gid)


def p_cold(det_k: float, sd_k: float, thresh_k: float) -> float:
    sd = max(sd_k, 0.5)
    return 0.5 * (1 + math.erf((thresh_k - det_k) / (sd * math.sqrt(2))))


def reduce(issued: date, cyc: dict, got: list[tuple[dict, dict[str, float]]]) -> list[dict]:
    """Per day, place and hazard: the day's probability (0-1)."""
    acc: dict[tuple, list[float]] = {}
    need = {j["key"]: j["need"] for j, _ in got if "need" in j}
    for j, vals in got:
        for p, v in vals.items():
            acc.setdefault((j["key"], p), []).append(v)
    cold_k = cfg()["hazards"]["cold"]["event_min_k"]
    rows = []
    for (key, p), vs in sorted(acc.items()):
        day, hz = key
        if hz == "cold_sd":
            continue
        if hz in ("snow_lo", "snow_hi", "ice", "ice_hi") and len(vs) < need.get(key, 4):
            continue                    # not every 6-hour block of the day (still ahead) is published
        if hz == "cold_det":
            sd = acc[((day, "cold_sd"), p)][0]
            prob, name = p_cold(vs[0], sd, cold_k), "cold"
        else:
            prob, name = max(vs) / 100.0, hz
        rows.append({"issued": issued.isoformat(), "day": day,
                     "date": (issued + timedelta(days=day - 1)).isoformat(), "place": p,
                     "hazard": name, "p": round(min(1.0, max(0.0, prob)), 4), "cycle": f"core {cyc['core']:%Y%m%dT%HZ} qmd {cyc['qmd']:%Y%m%dT%HZ}",
                     # live only: part of the day has already gone, so this is the chance in what is left of it
                     **({"partial": True} if need.get(key, 4) < 4 else {})})
    return rows


def issuance_rows(issued: date, idx_getter=None, msg_getter=None,
                  pts: dict[str, tuple[float, float]] | None = None,
                  cycles: list[dict[str, datetime]] | None = None) -> list[dict]:
    """One morning's odds, days 1-10, at the replay places or (the live screen, level 4.5) `pts`.
    `cycles`: the hourly refresh's newer run pairs (`refresh_cycles`)."""
    cyc, jobs = resolve(issued, idx_getter, cycles)
    if cyc is None:
        return [{"issued": issued.isoformat(), "day": "", "date": "", "place": "", "hazard": "gap",
                 "p": "", "cycle": ""}]
    msgs = grib.fetch_messages([(u, e) for _, u, e in jobs], cfg()["nbm"]["workers"],
                               msg_getter or (lambda u, r: net.default().get(u, r, cache=False)))
    pts = pts or points()
    got = [(j, values(m, pts)) for (j, _, _), m in zip(jobs, msgs)]
    return reduce(issued, cyc, got)


PART = ""


def path(winter: str) -> Path:
    return tripreplay.out_dir() / f"nbm_{winter}{PART}.csv"


def done_dates(winter: str) -> set[str]:
    p = path(winter)
    if not p.exists():
        return set()
    with open(p) as f:
        return {r["issued"] for r in csv.DictReader(f)}


def append(winter: str, rows: list[dict]) -> None:
    p = path(winter)
    new = not p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        if new:
            w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.tripnbm", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    fe = sub.add_parser("fetch")
    fe.add_argument("--winter", action="append")
    fe.add_argument("--limit", type=int)
    fe.add_argument("--half", type=int, choices=(1, 2), help="fetch one half of the winter into a .partN file")
    mg = sub.add_parser("merge", help="merge the .part1/.part2 files of each winter")
    mg.add_argument("--winter", action="append")
    a = ap.parse_args(argv)
    global PART
    winters = getattr(a, "winter", None) or list(cfg()["replay"]["winters"])
    if a.cmd == "merge":
        for w in winters:
            rows = []
            for k in (1, 2):
                PART = f".part{k}"
                if path(w).exists():
                    with open(path(w)) as f:
                        rows += list(csv.DictReader(f))
            PART = ""
            rows.sort(key=lambda r: (r["issued"], str(r["day"]).zfill(2), r["place"], r["hazard"]))
            with open(path(w), "w", newline="") as f:
                wr = csv.DictWriter(f, fieldnames=COLS)
                wr.writeheader()
                wr.writerows(rows)
            print(f"{w}: {len({r['issued'] for r in rows})} issuances")
        return 0
    if a.half:
        PART = f".part{a.half}"
    n = 0
    for w in winters:
        start, end = tripreplay.winter_dates(w)
        if a.half:
            mid = start + (end - start) / 2
            start, end = (start, mid) if a.half == 1 else (mid + timedelta(days=1), end)
        done = done_dates(w)
        d = start
        while d <= end:
            if d.isoformat() not in done:
                if a.limit is not None and n >= a.limit:
                    return 0
                rows = issuance_rows(d)
                append(w, rows)
                n += 1
                print(f"{w} {d} {rows[0]['cycle'] or 'gap'} {len(rows)} rows", flush=True)
            d += timedelta(days=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
