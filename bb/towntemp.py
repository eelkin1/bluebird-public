"""Highs and lows at towns that have no tested airport: past forecasts against volunteer thermometers (level D2, part 1).

Rules: ops/prereg/d2-temperature.md. Every step resumes; the raw pull stays in out/ (not committed).

    python -m bb.towntemp truth                the towns and their readings (ACIS)      -> data/town/towns.json.gz
    python -m bb.towntemp ground               each town's height, valley and each model's ground -> data/town/ground.json
    python -m bb.towntemp fetch [--part i/n]   the runs at every town                   -> out/town/<run>.npz
    python -m bb.towntemp resets               the temperature at each 7 am reset (ACIS) -> data/town/resets.json.gz
    python -m bb.towntemp night [--part i/n]   the members' lows of the night alone      -> out/town/night_<run>.npz
    python -m bb.towntemp table                one row per town, run, lead and kind     -> out/town/table.npz
    python -m bb.towntemp score                the fit, the test and the decision       -> data/town/score.json
    python -m bb.towntemp final                the same formula on everything           -> config/town_temp_fit.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

UTC = timezone.utc
OUT, RAW = Path("data/town"), Path("out/town")
FIRST, LAST, EVERY = date(2024, 12, 1), date(2026, 12, 14), 6
TEST_FROM = date(2025, 12, 1)
LEADS = (1, 2, 3, 5, 7)
KINDS = ("max", "min")
PCTS = (5, 10, 25, 50, 75, 90, 95)
STATES = ("AL AR AZ CA CO CT DE FL GA IA ID IL IN KS KY LA MA MD ME MI MN MO MS MT NC ND NE NH NJ NM NV NY OH OK OR PA RI "
          "SC SD TN TX UT VA VT WA WI WV WY").split()
WEST = set("AZ CO ID MT NM NV OR UT WA WY CA".split())      # read an hour or more after the 12Z edge: their low runs to 18Z
MIN_SHARE, MAP_GAP_M = 0.6, 75.0
VALLEY_KM, TILE_Z = 5.0, 9
ECMWF = "https://storage.googleapis.com/ecmwf-open-data"
URMA = "https://noaa-urma-pds.s3.amazonaws.com/urma2p5.20260115/urma2p5.t12z.2dvaranl_ndfd.grb2_wexp"


def runs() -> list[date]:
    return [FIRST + timedelta(days=EVERY * i) for i in range((LAST - FIRST).days // EVERY + 1)]


def days_used() -> set[str]:
    return {str(d + timedelta(days=k)) for d in runs() for k in LEADS}      # day k ends on the morning of run day + k


# ----- the towns ----------------------------------------------------------------------------------------------
def reading(v: list) -> float | None:
    """One ACIS [value, hour] as °F, only when read at 5 to 9 am."""
    x, hr = v
    if hr not in (5, 6, 7, 8, 9) or x in ("M", "S", "T") or x[-1:].isalpha():
        return None
    return float(x)


def truth() -> None:
    want = sorted(days_used())
    span = [want[0], min(want[-1], str(datetime.now(UTC).date()))]

    def one(st: str) -> dict:
        q = {"state": st, "sdate": span[0], "edate": span[1], "meta": "name,ll,elev,sids,state",
             "elems": [{"name": n, "interval": "dly", "duration": "dly", "add": "t"} for n in ("maxt", "mint")]}
        for tries in range(4):
            try:
                r = urllib.request.Request("https://data.rcc-acis.org/MultiStnData", json.dumps(q).encode(),
                                           {"Content-Type": "application/json"})
                rows = json.load(urllib.request.urlopen(r, timeout=170))["data"]
                break
            except OSError:
                if tries == 3:
                    raise
        d0, got = date.fromisoformat(span[0]), {}
        at = [(d, (date.fromisoformat(d) - d0).days) for d in want if d <= span[1]]
        for s in rows:
            m = s["meta"]
            sids = [x.split() for x in m["sids"]]
            if {"3", "5"} & {t for _, t in sids} or "elev" not in m or "ll" not in m:
                continue                        # an airport (FAA or ICAO name), or nowhere
            hi, lo = ([reading(s["data"][i][k]) for _, i in at] for k in (0, 1))
            if min(sum(v is not None for v in x) for x in (hi, lo)) < MIN_SHARE * len(at):
                continue
            got[sids[0][0]] = {"name": m["name"], "state": m["state"], "lat": m["ll"][1], "lon": m["ll"][0],
                               "el": round(m["elev"] * 0.3048, 1), "max": hi, "min": lo}
        return got
    with ThreadPoolExecutor(8) as pool:
        towns = {k: v for part in pool.map(one, STATES) for k, v in part.items()}
    OUT.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"days": [d for d in want if d <= span[1]], "towns": towns}, separators=(",", ":"), sort_keys=True)
    (OUT / "towns.json.gz").write_bytes(gzip.compress(text.encode(), mtime=0))
    print(len(towns), "towns")


def resets() -> None:
    """The temperature each thermometer showed when it was reset the morning before (ACIS "obst"), day by day as in towns.json.gz."""
    days, towns = load()
    before = [str(date.fromisoformat(d) - timedelta(days=1)) for d in days]

    def one(st: str) -> dict:
        q = {"state": st, "sdate": before[0], "edate": before[-1], "meta": "sids", "elems": [{"name": "obst", "interval": "dly", "duration": "dly", "add": "t"}]}
        for tries in range(4):
            try:
                r = urllib.request.Request("https://data.rcc-acis.org/MultiStnData", json.dumps(q).encode(), {"Content-Type": "application/json"})
                rows = json.load(urllib.request.urlopen(r, timeout=170))["data"]
                break
            except OSError:
                if tries == 3:
                    raise
        d0 = date.fromisoformat(before[0])
        at = [(date.fromisoformat(d) - d0).days for d in before]
        return {k: [reading(s["data"][i][0]) for i in at] for s in rows if (k := s["meta"]["sids"][0].split()[0]) in towns}
    with ThreadPoolExecutor(8) as pool:
        got = {k: v for part in pool.map(one, STATES) for k, v in part.items()}
    (OUT / "resets.json.gz").write_bytes(gzip.compress(json.dumps({"days": days, "obst": got}, separators=(",", ":"), sort_keys=True).encode(), mtime=0))
    print(len(got), "towns")


def load() -> tuple[list[str], dict]:
    d = json.loads(gzip.decompress((OUT / "towns.json.gz").read_bytes()))
    return d["days"], d["towns"]


# ----- the ground ---------------------------------------------------------------------------------------------
_TILES: dict[tuple[int, int], np.ndarray] = {}


def _tile(x: int, y: int) -> np.ndarray:
    from bb import config, land, net
    if (x, y) not in _TILES:
        a = land.read_png(net.default().get(config.load("longsky")["land"]["tiles"].format(z=TILE_Z, x=x, y=y))).astype(np.float32)
        _TILES[(x, y)] = a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    return _TILES[(x, y)]


def around(lat: float, lon: float, km: float) -> tuple[float, np.ndarray]:
    """From one terrain map: the height at a point, and every height within `km` of it (sea at 0)."""
    from bb import land
    n = math.ceil(km * 1000 / (156543.03 / 2 ** TILE_Z * math.cos(math.radians(lat)))) + 1
    fx, fy = (float(v) * 256 - 0.5 for v in land._tile_xy(lat, lon, TILE_Z))
    cx, cy = round(fx), round(fy)
    ys, xs = np.arange(cy - n, cy + n + 1), np.arange(cx - n, cx + n + 1)
    sq = np.empty((len(ys), len(xs)), np.float32)
    for ty in np.unique(ys // 256):
        for tx in np.unique(xs // 256):
            a, b = ys // 256 == ty, xs // 256 == tx
            sq[np.ix_(a, b)] = _tile(int(tx), int(ty))[np.ix_(ys[a] % 256, xs[b] % 256)]
    px = 156543.03 / 2 ** TILE_Z * math.cos(math.radians(lat)) / 1000
    near = np.hypot(*np.meshgrid(np.arange(-n, n + 1), np.arange(-n, n + 1))) * px <= km
    return float(sq[n, n]), np.maximum(sq, 0)[near]


def relief(lat: float, lon: float) -> dict:
    """The height at a point, and the mean ground within VALLEY_KM."""
    here, near = around(lat, lon, VALLEY_KM)
    return {"z": round(here, 1), "around": round(float(near.mean()), 1)}


def nearest(lats: np.ndarray, lons: np.ndarray, pts: list[tuple[float, float]]) -> list[int]:
    """The nearest grid point (index into the raveled grid) to each place."""
    out = []
    lons = np.where(lons > 180, lons - 360, lons)
    for la, lo in pts:
        k = np.flatnonzero((np.abs(lats - la) < 0.4) & (np.abs(lons - lo) < 0.5))
        d = (lats[k] - la) ** 2 + ((lons[k] - lo) * math.cos(math.radians(la))) ** 2
        out.append(int(k[np.argmin(d)]))
    return out


def _grid(msg: bytes) -> tuple[np.ndarray, np.ndarray, object]:
    import eccodes

    from bb import grib
    g = eccodes.codes_new_from_message(msg)
    try:
        lat, lon = eccodes.codes_get_array(g, "latitudes"), eccodes.codes_get_array(g, "longitudes")
        alt = eccodes.codes_get(g, "alternativeRowScanning")
        nx = eccodes.codes_get(g, "Nx") if alt else 0
        return lat, lon, (lambda i: grib.alt_row_index(i, nx) if alt else i)
    finally:
        eccodes.codes_release(g)


def _values(msg: bytes, at: list[int]) -> np.ndarray:
    import eccodes
    g = eccodes.codes_new_from_message(msg)
    try:
        return eccodes.codes_get_values(g)[at].astype("f4")
    finally:
        eccodes.codes_release(g)


def ground() -> None:
    from bb import grib, net
    _, towns = load()
    keys = sorted(towns)
    pts = [(towns[k]["lat"], towns[k]["lon"]) for k in keys]
    with ThreadPoolExecutor(6) as pool:
        rel = list(pool.map(lambda p: relief(*p), pts))
    get = net.default().get
    e = grib.select(grib.parse_idx(get(URMA + ".idx", None).decode()), "HGT", "surface")[0]
    msg = grib.fetch_one((URMA, e), get, 2)
    lat, lon, fix = _grid(msg)
    blend = _values(msg, [fix(i) for i in nearest(lat, lon, pts)])
    out = {}
    hs = {m: np.load(f"data/snowcut/{f}.npz")["h"] for m, f in (("ecmwf", "heights"), ("gefs", "heights_gefs"))}
    for k, (la, lo), r, b in zip(keys, pts, rel, blend):
        c = {m: max(0, int(h[round((la + 90) * 4), round((lo + 180) * 4) % 1440])) for m, h in hs.items()}
        out[k] = r | {"blend": round(float(b), 1)} | c
    (OUT / "ground.json").write_text(json.dumps(out, separators=(",", ":"), sort_keys=True))
    off = sum(abs(out[k]["z"] - towns[k]["el"]) > MAP_GAP_M for k in keys)
    print(len(out), "towns;", off, "off the map by more than", MAP_GAP_M, "m")


def places() -> list[dict]:
    """The towns kept, with their ground, in one fixed order."""
    _, towns = load()
    g = json.loads((OUT / "ground.json").read_text())
    return [{"id": k} | {x: v for x, v in towns[k].items()} | g[k] for k in sorted(towns)
            if abs(g[k]["z"] - towns[k]["el"]) <= MAP_GAP_M]


# ----- the runs -----------------------------------------------------------------------------------------------
def window(lead: int, kind: str, west: bool) -> tuple[int, int]:
    """Hours into a 00Z run: 12Z to 12Z, a western low to 18Z."""
    a = 24 * (lead - 1) + 12
    return a, a + (30 if west and kind == "min" else 24)


def blend_window(lead: int, kind: str) -> tuple[int, int]:
    """The Blend's own MaxT (12Z-06Z) and MinT (00Z-18Z) for the same day."""
    a = 24 * (lead - 1) + (12 if kind == "max" else 24)
    return a, a + 18


def _pull(jobs: list, at: dict, pool: ThreadPoolExecutor) -> list[np.ndarray]:
    """jobs: (url, entry, grid name) -> each message's values at the towns."""
    from bb import grib, net
    get = net.default().get

    def one(j):
        u, e, g = j
        return _values(grib.fetch_one((u, e), lambda x, r: get(x, r, cache=False), 3), at[g])
    return list(pool.map(one, jobs))


def _text(url: str) -> str:
    from bb import net
    return net.default().get(url, cache=False).decode()


def blend_jobs(d: date) -> tuple[list, list]:
    from bb import grib, nbmwin
    c = datetime(d.year, d.month, d.day, tzinfo=UTC)
    jobs, keys = [], []
    for k in LEADS:
        for kind in KINDS:
            a, b = blend_window(k, kind)
            u = nbmwin.qmd_url(c, b)
            es = {e.extra: e for e in reversed(grib.parse_idx(_text(u + ".idx")))
                  if e.var == "TMP" and e.level == "2 m above ground" and e.forecast == f"{a}-{b} hour {kind} fcst"}
            for q in PCTS:
                jobs.append((u, es[f"{q}% level"], "blend"))
                keys.append((k, kind, q))
    return jobs, keys


def gefs_jobs(d: date, pool: ThreadPoolExecutor) -> tuple[list, list]:
    from bb import ens, grib
    c = datetime(d.year, d.month, d.day, tzinfo=UTC)
    mem = ens._src("gefs")["members"]
    ends = sorted({f for k in LEADS for f in range(24 * (k - 1) + 18, 24 * (k - 1) + 43, 6)})
    files = [(m, f, ens.url("gefs", c, f, m)) for m in mem for f in ends]
    jobs, keys = [], []
    for (m, f, u), t in zip(files, pool.map(lambda x: _text(x[2] + ".idx"), files)):
        for e in grib.parse_idx(t):
            if e.var in ("TMAX", "TMIN") and e.level == "2 m above ground" and e.forecast == f"{f - 6}-{f} hour {e.var[1:].lower()} fcst":
                jobs.append((u, e, "gefs"))
                keys.append((mem.index(m), e.var[1:].lower(), f - 6, f))
    return jobs, keys


def ecmwf_jobs(d: date) -> tuple[list, list]:
    from bb import ens, grib
    c = datetime(d.year, d.month, d.day, tzinfo=UTC)
    jobs, keys = [], []
    ends = set()
    for k in LEADS:
        step = 3 if 24 * k + 18 <= 144 else 6
        ends |= {(f, step) for f in range(24 * (k - 1) + 12 + step, 24 * k + 19, step)}
    for f, step in sorted(ends):
        u = ens.url("ecmwf", c, f, base=ECMWF)
        for r in ens.parse_ecmwf_index(_text(u.replace(".grib2", ".index"))):
            for kind, p in (("max", f"mx2t{step}"), ("min", f"mn2t{step}")):
                if r["param"] == p and r.get("levtype") == "sfc":
                    o, n = int(r["_offset"]), int(r["_length"])
                    jobs.append((u, grib.IdxEntry(0, o, o + n - 1, "", p, "sfc", "", ""), "ecmwf"))
                    keys.append((int(r.get("number", 0)), kind, f - step, f))
    return jobs, keys


def members(vals: list[np.ndarray], keys: list, n: int, west: np.ndarray) -> np.ndarray:
    """[lead, kind, member, town]: each member's highest or lowest period value inside the window; a hole is NaN."""
    out = np.full((len(LEADS), 2, n, len(west)), np.nan, "f4")
    by = {k: v for k, v in zip(keys, vals)}
    steps = {(kind, a, b) for _, kind, a, b in keys}
    for i, lead in enumerate(LEADS):
        for j, kind in enumerate(KINDS):
            for w in (False, True):
                a0, b0 = window(lead, kind, w)
                spans = sorted((a, b) for k, a, b in steps if k == kind and a0 <= a and b <= b0)
                if sum(b - a for a, b in spans) != b0 - a0:
                    raise ValueError(f"lead {lead} {kind}: windows {spans} don't fill {a0}-{b0}")
                for m in range(n):
                    vs = [by.get((m, kind, a, b)) for a, b in spans]
                    if any(v is None for v in vs):
                        continue
                    v = (np.max if kind == "max" else np.min)(np.stack(vs), axis=0)
                    out[i, j, m, west == w] = v[west == w]
    return out


def night_window(lead: int, west: bool) -> tuple[int, int]:
    """The night alone, 18Z to 12Z (18Z in the West): these thermometers are reset near 12Z, so the hours just after it are the last morning's cold."""
    a, b = window(lead, "min", west)
    return a + 6, b


def night_members(vals: list[np.ndarray], keys: list, n: int, west: np.ndarray) -> np.ndarray:
    """[lead, member, town]: each member's lowest period value in the night; a hole is NaN."""
    out = np.full((len(LEADS), n, len(west)), np.nan, "f4")
    by = dict(zip(keys, vals))
    steps = {(a, b) for _, _, a, b in keys}
    for i, lead in enumerate(LEADS):
        for w in (False, True):
            a0, b0 = night_window(lead, w)
            spans = sorted((a, b) for a, b in steps if a0 <= a and b <= b0)
            if sum(b - a for a, b in spans) != b0 - a0:
                raise ValueError(f"lead {lead}: windows {spans} don't fill {a0}-{b0}")
            for m in range(n):
                vs = [by.get((m, "min", a, b)) for a, b in spans]
                if not any(v is None for v in vs):
                    out[i, m, west == w] = np.min(np.stack(vs), axis=0)[west == w]
    return out


def night_run(d: date, pl: list[dict], pool: ThreadPoolExecutor) -> str:
    f = RAW / f"night_{d:%Y%m%d}.npz"
    if f.exists():
        return "had"
    west = np.array([p["state"] in WEST for p in pl])
    pts = [(p["lat"], p["lon"]) for p in pl]
    inside = lambda k: k[1] == "min" and any(a <= k[2] and k[3] <= b for x in LEADS for a, b in (night_window(x, True),))
    arr, total = {}, 0
    for src, (jobs, keys), n in (("gefs", gefs_jobs(d, pool), 31), ("ecmwf", ecmwf_jobs(d), 51)):
        use = [i for i, k in enumerate(keys) if inside(k)]
        at = grids(d, pts, {src: jobs[use[0]]})
        total += len(use)
        arr[src] = night_members(_pull([jobs[i] for i in use], at, pool), [keys[i] for i in use], n, west)
    small = {k: np.where(np.isnan(v), 0, np.round((v - 200) * 100)).astype("u2") for k, v in arr.items()}
    tmp = f.with_suffix(".part.npz")
    np.savez_compressed(tmp, **small)
    tmp.rename(f)
    return f"{total} messages"


def grids(d: date, pts: list[tuple[float, float]], first: dict, raw: Path = RAW) -> dict:
    """Each source's value index at every town, kept for the whole pull (one file a town list)."""
    import hashlib
    from bb import grib, net
    f = raw / f"grid_{'_'.join(first)}_{hashlib.sha1(json.dumps(pts).encode()).hexdigest()[:10]}.npz"
    if f.exists():
        z = np.load(f)
        return {k: z[k] for k in z.files}
    out = {}
    for g, (u, e, _) in first.items():
        lat, lon, fix = _grid(grib.fetch_one((u, e), lambda x, r: net.default().get(x, r, cache=False), 2))
        out[g] = np.array([fix(i) for i in nearest(lat, lon, pts)])
    np.savez(f, **out)
    return out


def fetch_run(d: date, pl: list[dict], pool: ThreadPoolExecutor) -> str:
    f = RAW / f"{d:%Y%m%d}.npz"
    if f.exists():
        return "had"
    west = np.array([p["state"] in WEST for p in pl])
    pts = [(p["lat"], p["lon"]) for p in pl]
    bj, bk = blend_jobs(d)
    gj, gk = gefs_jobs(d, pool)
    ej, ek = ecmwf_jobs(d)
    at = grids(d, pts, {"blend": bj[0], "gefs": gj[0], "ecmwf": ej[0]})
    arr = {"gefs": members(_pull(gj, at, pool), gk, 31, west), "ecmwf": members(_pull(ej, at, pool), ek, 51, west)}
    b = np.full((len(LEADS), 2, len(PCTS), len(pl)), np.nan, "f4")
    for (k, kind, q), v in zip(bk, _pull(bj, at, pool)):
        b[LEADS.index(k), KINDS.index(kind), PCTS.index(q)] = v
    arr["blend"] = b
    # hundredths of a kelvin over 200 K
    small = {k: np.where(np.isnan(v), 0, np.round((v - 200) * 100)).astype("u2") for k, v in arr.items()}
    tmp = f.with_suffix(".part.npz")
    np.savez_compressed(tmp, **small)
    tmp.rename(f)
    return f"{len(gj) + len(ej) + len(bj)} messages"


def fetch(part: str, run=None) -> int:
    run = run or fetch_run
    i, n = map(int, part.split("/"))
    RAW.mkdir(parents=True, exist_ok=True)
    pl, bad = places(), 0
    with ThreadPoolExecutor(16) as pool:
        for d in runs()[i - 1::n]:
            t = datetime.now()
            try:
                print(d, run(d, pl, pool), f"{(datetime.now() - t).seconds} s", flush=True)
            except (OSError, LookupError, ValueError) as e:
                bad += 1
                print(d, "MISSING", type(e).__name__, str(e)[:160], flush=True)
    return bad


# ----- one row per town, run, lead and kind -------------------------------------------------------------------
STEP_K, REACH_K = 0.5, 20.0
GRID = np.arange(-REACH_K, REACH_K + 1e-9, STEP_K)            # lines around the reading, for the score
LAPSE = 0.0065
BLEND_REACH_H = 72                                            # config/snapshot.yaml nbm.fhour_max: how far the live pull goes


def blend_cdf(q: np.ndarray, x: np.ndarray) -> np.ndarray:
    """bb.baseline.cdf_from_percentiles for many rows. q[row, percentile], x[row, line] -> chance of x or lower."""
    from statistics import NormalDist

    from bb import baseline
    z = np.array([NormalDist().inv_cdf(p / 100) for p in PCTS])
    out = np.empty(x.shape, "f4")
    ok = (np.diff(q, axis=1) > 0).all(axis=1)
    a, b = q[ok], x[ok]
    i = np.clip((b[:, :, None] >= a[:, None, :]).sum(axis=2) - 1, 0, len(PCTS) - 2)
    x0, x1 = np.take_along_axis(a, i, 1), np.take_along_axis(a, i + 1, 1)
    out[ok] = phi(z[i] + (z[i + 1] - z[i]) * (b - x0) / (x1 - x0))
    for r in np.flatnonzero(~ok):                             # tied percentiles: the live code itself
        d = {str(p): float(v) for p, v in zip(PCTS, q[r])}
        for c in range(x.shape[1]):
            f = baseline.cdf_from_percentiles(d, float(x[r, c]))
            out[r, c] = float(x[r, c] >= q[r, 0]) if f is None else f
    return out


def phi(z):
    """The normal curve's cumulative share (Abramowitz and Stegun 7.1.26, good to 2e-7)."""
    z = np.asarray(z, float)
    t = 1 / (1 + 0.3275911 * np.abs(z) / math.sqrt(2))
    e = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429)))) * np.exp(-z * z / 2)
    return np.where(z >= 0, 1 - e / 2, e / 2)


def share_cdf(m: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Share of members at or below each line. m[member, row], x[row, line]."""
    return (m[:, :, None] <= x[None]).mean(axis=0, dtype="f4")


def crps(F: np.ndarray) -> np.ndarray:
    """The squared miss over every line around the reading (the reading sits at line 0 of GRID)."""
    return ((F - (GRID >= -1e-9)) ** 2).sum(axis=1) * STEP_K


def capped(F: np.ndarray, x: np.ndarray, reset: np.ndarray) -> np.ndarray:
    """The chance that the thermometer reads x or lower: certain at and above what it showed when it was reset. reset[row], NaN for highs."""
    return np.where(x >= reset[:, None], 1.0, F).astype("f4")


def table() -> None:
    days, _ = load()
    shown = json.loads(gzip.decompress((OUT / "resets.json.gz").read_bytes()))["obst"]
    pl = places()
    di = {d: i for i, d in enumerate(days)}
    obs = {k: np.array([[np.nan if v is None else (v - 32) / 1.8 + 273.15 for v in p[k]] for p in pl]) for k in KINDS}
    at_reset = np.array([[np.nan if v is None else (v - 32) / 1.8 + 273.15 for v in shown.get(p["id"], [None] * len(days))] for p in pl])
    z, g = np.array([p["z"] for p in pl]), {m: np.array([p[m] for p in pl]) for m in ("gefs", "ecmwf", "blend")}
    rows = {c: [] for c in COLS}
    for d in runs():
        f = RAW / f"{d:%Y%m%d}.npz"
        nf = RAW / f"night_{d:%Y%m%d}.npz"
        if not (f.exists() and nf.exists()):
            continue
        with np.load(f) as n, np.load(nf) as nn:
            kelvin = lambda a: np.where(a == 0, np.nan, a / 100.0 + 200).astype("f4")
            raw = {k: kelvin(n[k]) for k in ("gefs", "ecmwf", "blend")}
            night = {k: kelvin(nn[k]) for k in ("gefs", "ecmwf")}
        for i, lead in enumerate(LEADS):
            day = str(d + timedelta(days=lead))
            if day not in di:
                continue
            rng = raw["blend"][i, 0, 3] - raw["blend"][i, 1, 3]
            for j, kind in enumerate(KINDS):
                o = obs[kind][:, di[day]]
                b = raw["blend"][i, j].T                      # [town, percentile]
                by = {}
                for m in ("gefs", "ecmwf"):
                    v = raw[m][i, j] if kind == "max" else night[m][i]
                    by[m] = v[~np.isnan(v).all(axis=1)]
                c = at_reset[:, di[day]] if kind == "min" else np.full(len(o), np.nan)
                ok = np.flatnonzero(~np.isnan(o) & (~np.isnan(c) | (kind == "max")) & ~np.isnan(b).any(axis=1) & np.all([~np.isnan(v).any(axis=0) for v in by.values()], axis=0))
                if not len(ok) or min(len(v) for v in by.values()) < 20:
                    continue
                o, b, c = o[ok], b[ok], c[ok]
                if kind == "min":
                    c = np.maximum(c, o)                      # a hand-read reset can sit a degree under the low it caps
                mem = {m: v[:, ok] for m, v in by.items()}
                x = (o[:, None] + GRID).astype("f4")
                up = {m: v + LAPSE * (g[m][ok] - z[ok]) for m, v in mem.items()}
                fm, fh = (np.mean([share_cdf(v, x) for v in w.values()], axis=0) for w in (mem, up))
                fm, fh, fb = (capped(F, x, c) for F in (fm, fh, blend_cdf(b, x)))
                use = blend_window(lead, kind)[1] <= BLEND_REACH_H
                mean = np.mean([v.mean(axis=0) for v in mem.values()], axis=0)
                var = np.mean([v.var(axis=0) + (v.mean(axis=0) - mean) ** 2 for v in mem.values()], axis=0)
                got = {"run": np.full(len(ok), d.toordinal()), "lead": np.full(len(ok), lead), "kind": np.full(len(ok), j), "town": ok,
                       "obs": o, "reset": c, "mbar": mean, "msd": np.sqrt(var), "n50": b[:, 3], "nsd": (b[:, 5] - b[:, 1]) / 2.563, "rng": rng[ok],
                       "today": crps((fm + fb) / 2 if use else fm), "height": crps((fh + fb) / 2 if use else fh), "blend": crps(fb)}
                for name, line in LINES.items():
                    xl = np.full((len(ok), 1), line[1], "f4")
                    pm = np.mean([share_cdf(v, xl) for v in mem.values()], axis=0)[:, 0]
                    pb = blend_cdf(b, xl)[:, 0]
                    for c, p in (("today", (pm + pb) / 2 if use else pm), ("blend", pb)):
                        got[f"{c}_{name}"] = (1 - p if line[0] == "max" else p) if line[0] == kind else np.full(len(ok), np.nan)
                for c in COLS:
                    rows[c].append(got[c].astype("i4" if c in ("run", "lead", "kind", "town") else "f4"))
    t = {c: np.concatenate(v) for c, v in rows.items()}
    np.savez(RAW / "table.npz", **t)
    print(len(t["run"]), "rows,", len(np.unique(t["run"])), "runs")


LINES = {"low32": ("min", 273.428), "low20": ("min", 266.761), "high90": ("max", 305.094)}      # 32.5, 20.5 and 89.5 °F: readings are whole degrees
COLS = ["run", "lead", "kind", "town", "obs", "reset", "mbar", "msd", "n50", "nsd", "rng", "today", "height", "blend"] + \
       [f"{c}_{n}" for n in LINES for c in ("today", "blend")]


# ----- the fitted curve ---------------------------------------------------------------------------------------
MID = 283.15
HOT = 295.15                                                 # 22 °C


def design(t: dict, kind: str) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """The curve's middle (linear terms) and its log width. t: mbar, msd, n50, nsd, rng, lead, doy, dz_m, dz_b, valley."""
    one = np.ones(len(t["mbar"]))
    far = (t["lead"] - 1) / 6.0
    w = 2 * math.pi * t["doy"] / 365.25
    cols = {"one": one, "cos": np.cos(w), "sin": np.sin(w), "far": far, "members": t["mbar"] - MID, "blend": t["n50"] - MID,
            "above_members": t["dz_m"] / 1000, "above_blend": t["dz_b"] / 1000}
    width = {"w_one": one, "w_members": np.log(np.maximum(t["msd"], 0.3)), "w_blend": np.log(np.maximum(t["nsd"], 0.3)), "w_far": far, "w_valley": t["valley"] / 100}
    if kind == "max":                                # hot afternoons: clouds and storms can only cut the high (Amendment 3)
        hot = np.maximum(t["n50"] - HOT, 0) / 10
        cols |= {"hot": hot}
        width |= {"w_hot": hot}
    if kind == "min":
        v = t["valley"] / 100
        cols |= {"range": (t["rng"] - 10) / 10, "valley": v, "valley_range": v * (t["rng"] - 10) / 10}
    return np.stack(list(cols.values()), axis=1), np.stack(list(width.values()), axis=1), list(cols) + list(width)


def crps_normal(par: np.ndarray, X: np.ndarray, S: np.ndarray, y: np.ndarray) -> tuple[float, np.ndarray]:
    """Mean CRPS of the curve and its slope."""
    n = X.shape[1]
    mu, sig = X @ par[:n], np.exp(np.clip(S @ par[n:], -2, 3))
    u = (y - mu) / sig
    pdf, cdf = np.exp(-u * u / 2) / math.sqrt(2 * math.pi), phi(u)
    c = sig * (u * (2 * cdf - 1) + 2 * pdf - 1 / math.sqrt(math.pi))
    dmu = -(2 * cdf - 1)
    dsig = (2 * pdf - 1 / math.sqrt(math.pi)) * sig
    return float(c.mean()), np.concatenate([X.T @ dmu, S.T @ dsig]) / len(y)


def crps_reset(par: np.ndarray, X: np.ndarray, S: np.ndarray, y: np.ndarray, c: np.ndarray) -> tuple[float, np.ndarray]:
    """The same for a low whose thermometer can't read above `c`: the squared miss counted below c only (y = c: the night stayed above it)."""
    n = X.shape[1]
    mu, sig = X @ par[:n], np.exp(np.clip(S @ par[n:], -2, 3))
    u, v = (y - mu) / sig, (c - mu) / sig
    part = lambda q: q * phi(q) ** 2 + 2 * phi(q) * np.exp(-q * q / 2) / math.sqrt(2 * math.pi) - phi(q * math.sqrt(2)) / math.sqrt(math.pi)
    G = part(u) + part(-u) - part(-v)
    gu, gv = 2 * phi(u) - 1, phi(-v) ** 2
    return float((sig * G).mean()), np.concatenate([X.T @ -(gu + gv), S.T @ (sig * (G - u * gu - v * gv))]) / len(y)


def fit(X: np.ndarray, S: np.ndarray, y: np.ndarray, tries: int = 300, reset: np.ndarray | None = None) -> np.ndarray:
    """Least mean CRPS by BFGS from an equal blend."""
    miss = (lambda q: crps_normal(q, X, S, y)) if reset is None else (lambda q: crps_reset(q, X, S, y, reset))
    n = X.shape[1]
    p = np.zeros(n + S.shape[1])
    p[4] = p[5] = 0.5
    p[n + 1] = p[n + 2] = 0.5
    H = np.eye(len(p))
    f, g = miss(p)
    for _ in range(tries):
        s = -H @ g
        if s @ g > 0:
            H, s = np.eye(len(p)), -g
        a = 1.0
        while True:
            f2, g2 = miss(p + a * s)
            if f2 <= f + 1e-4 * a * (s @ g) or a < 1e-8:
                break
            a /= 2
        ds, dg = a * s, g2 - g
        p, done = p + ds, abs(f - f2) < 1e-9 and np.abs(g2).max() < 1e-6
        f, g = f2, g2
        if done or a < 1e-8:
            break
        r = ds @ dg
        if r > 1e-14:
            I = np.eye(len(p))
            H = (I - np.outer(ds, dg) / r) @ H @ (I - np.outer(dg, ds) / r) + np.outer(ds, ds) / r
    return p


def curve(par: np.ndarray, X: np.ndarray, S: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n = X.shape[1]
    return MID + X @ par[:n], np.maximum(np.exp(np.clip(S @ par[n:], -2, 3)), 0.5)


def frame() -> dict:
    """The table with each town's ground, bad readings dropped (the prereg's rule), and the split."""
    with np.load(RAW / "table.npz") as n:
        t = {k: n[k] for k in n.files}
    pl = places()
    col = lambda k: np.array([p[k] for p in pl], float)[t["town"]]
    z = col("z")
    t |= {"lat": col("lat"), "lon": col("lon"), "z": z, "valley": np.maximum(col("around") - z, 0),
          "dz_m": (col("gefs") + col("ecmwf")) / 2 - z, "dz_b": col("blend") - z,
          "doy": np.array([(date.fromordinal(int(r)) + timedelta(days=int(k))).timetuple().tm_yday for r, k in
                           zip(*np.unique(np.stack([t["run"], t["lead"]]), axis=1))])[np.unique(np.stack([t["run"], t["lead"]]), axis=1, return_inverse=True)[1].ravel()]}
    bad = odd_readings(t, pl)
    t = {k: v[~bad] for k, v in t.items()}
    t["dropped"] = int(bad.sum())
    odd = (np.floor(t["lat"] / 2) + np.floor(t["lon"] / 2)).astype(int) % 2 == 1
    late = t["run"] >= TEST_FROM.toordinal()
    t["fit"], t["test"], t["other"] = ~odd & ~late, odd & late, odd != late
    return t


def odd_readings(t: dict, pl: list[dict]) -> np.ndarray:
    err = t["obs"] - t["n50"]
    bad = np.zeros(len(err), bool)
    la, lo = np.array([p["lat"] for p in pl]), np.array([p["lon"] for p in pl])
    for i in np.flatnonzero(np.abs(err) > 15):
        same = np.flatnonzero((t["run"] == t["run"][i]) & (t["lead"] == t["lead"][i]) & (t["kind"] == t["kind"][i]))
        a, b = la[t["town"][same]] - la[t["town"][i]], lo[t["town"][same]] - lo[t["town"][i]]
        km = np.hypot(a, b * math.cos(math.radians(la[t["town"][i]]))) * 111.2
        near = same[(km < 150) & (same != i)]
        bad[i] = len(near) > 0 and abs(err[i] - np.median(err[near])) > 15
    return bad


def gap(a: np.ndarray, b: np.ndarray, run: np.ndarray, draws: int = 2000, seed: int = 23) -> list[float]:
    """Mean of b less a (positive: a is closer), with its 90% interval; whole runs redrawn."""
    u, inv = np.unique(run, return_inverse=True)
    tot, cnt = np.bincount(inv, b - a), np.bincount(inv)
    pick = np.random.default_rng(seed).integers(0, len(u), (draws, len(u)))
    g = tot[pick].sum(axis=1) / cnt[pick].sum(axis=1)
    return [round(float(x), 4) for x in ((b - a).mean(), np.quantile(g, 0.05), np.quantile(g, 0.95))]


def bins(p: np.ndarray, y: np.ndarray) -> list[dict]:
    out = []
    for a, b in ((0, .1), (.1, .3), (.3, .5), (.5, .7), (.7, .9), (.9, 1.0001)):
        k = (p >= a) & (p < b)
        if k.sum():
            out.append({"bin": f"{a * 100:.0f}-{min(b, 1) * 100:.0f}%", "n": int(k.sum()), "said": round(float(p[k].mean()), 3),
                        "happened": round(float(y[k].mean()), 3)})
    return out


def cards_for(t: dict, kind: str, par: np.ndarray, names: list[str], which: str = "test") -> dict:
    """Every number the prereg asks for, for one kind, on the test rows."""
    k = t[which] & (t["kind"] == KINDS.index(kind))
    r = {c: v[k] for c, v in t.items() if isinstance(v, np.ndarray)}
    X, S, _ = design(r, kind)
    mu, sig = curve(par, X, S)
    fitted = np.empty(len(mu))
    for i in range(0, len(mu), 50000):
        s = slice(i, i + 50000)
        x = r["obs"][s, None] + GRID
        fitted[s] = crps(capped(phi((x - mu[s, None]) / sig[s, None]), x, r["reset"][s]))
    r["fitted"] = fitted
    cs = ("today", "height", "blend", "fitted")

    def part(m):
        return {"n": int(m.sum())} | {c: round(float(r[c][m].mean()), 4) for c in cs} | {"gain": gap(r["fitted"][m], r["today"][m], r["run"][m])} \
            if m.any() else {"n": 0}
    every = np.ones(len(mu), bool)
    qs = {n: np.quantile(v, [.25, .5, .75]) for n, v in (("valley", r["valley"]), ("above_model", r["dz_m"]))}
    month = np.array([date.fromordinal(int(x)).month for x in r["run"]])
    ne = (r["lat"] > 40.5) & (r["lon"] > -80)
    car = (r["lat"] > 32) & (r["lat"] < 36.6) & (r["lon"] > -84)
    out = {"terms": dict(zip(names, (round(float(x), 4) for x in par))), "towns": int(len(np.unique(r["town"]))), "runs": int(len(np.unique(r["run"]))),
           "all": part(every), "against_blend_1_3": gap(r["fitted"][r["lead"] <= 3], r["blend"][r["lead"] <= 3], r["run"][r["lead"] <= 3]),
           "lead": {str(x): part(r["lead"] == x) for x in LEADS},
           "valley": {str(q + 1): part(np.digitize(r["valley"], qs["valley"]) == q) for q in range(4)},
           "above_model": {str(q + 1): part(np.digitize(r["dz_m"], qs["above_model"]) == q) for q in range(4)},
           "quarters": {n: [round(float(x), 1) for x in v] for n, v in qs.items()},
           "season": {n: part(np.isin(month, m)) for n, m in (("DJF", (12, 1, 2)), ("MAM", (3, 4, 5)), ("JJA", (6, 7, 8)), ("SON", (9, 10, 11)))},
           "northeast": part(ne), "carolinas": part(car), "mountain": part(r["z"] > 600),
           "deep_valley": part(r["valley"] > 100),
           "bias": {n: {c: round(float((np.fmin(v, r["reset"]) - r["obs"])[m].mean()), 2) for c, v in (("members", r["mbar"]), ("blend", r["n50"]), ("fitted", mu))}
                    for n, m in (("all", every), ("deep_valley", r["valley"] > 100), ("mountain", r["z"] > 600))}, "lines": {}}
    for n, (kd, line) in LINES.items():
        if kd != kind:
            continue
        F = phi((line - mu) / sig)
        p, y = (1 - F, r["obs"] >= line) if kd == "max" else (F, r["obs"] <= line)
        m = ~(r["reset"] <= line)                         # already at the line when reset: nothing left to forecast
        out["lines"][n] = {"n": int(m.sum()), "brier": {c: round(float(((q - y)[m] ** 2).mean()), 4) for c, q in
                                                      (("today", r[f"today_{n}"]), ("blend", r[f"blend_{n}"]), ("fitted", p))},
                           "fitted": bins(p[m], y[m]), "today": bins(r[f"today_{n}"][m], y[m])}
    checks = {"1": out["all"]["gain"][1] > 0,
              "2": all(v["gain"][0] > 0 for g in ("lead", "valley", "above_model") for v in out[g].values() if v["n"]),
              "3": out["against_blend_1_3"][0] > 0,
              "4": all(abs(b["said"] - b["happened"]) <= 0.07 for v in out["lines"].values() for b in v["fitted"] if b["n"] >= 300)}
    return out | {"checks": checks, "pass": all(checks.values())}


def score() -> None:
    t = frame()
    out = {"made_utc": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "dropped_readings": t["dropped"]}
    for kind in KINDS:
        k = t["fit"] & (t["kind"] == KINDS.index(kind))
        r = {c: v[k] for c, v in t.items() if isinstance(v, np.ndarray)}
        X, S, names = design(r, kind)
        par = fit(X, S, r["obs"] - MID, reset=None if kind == "max" else r["reset"] - MID)
        out[kind] = {"fit_rows": int(k.sum())} | cards_for(t, kind, par, names)
        o = cards_for(t, kind, par, names, "other")        # Amendments 2 and 3: the quarters never scored before
        out[kind]["other_quarters"] = {x: o[x] for x in ("all", "lead", "lines", "bias", "checks")}
        out[kind]["pass"] = out[kind]["pass"] and o["checks"]["1"] and o["checks"]["4"]
    (OUT / "score.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: {c: out[k][c] for c in ("terms", "all", "checks", "pass")} for k in KINDS}, indent=1))


def final() -> None:
    """The same formula on every town and both years: the live numbers (bb.townlive). Only for a kind that passed."""
    t, passed = frame(), json.loads((OUT / "score.json").read_text())
    out = {"made_utc": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "rules": "ops/prereg/d2-temperature.md"}
    for kind in KINDS:
        if not passed[kind]["pass"]:
            continue
        k = t["kind"] == KINDS.index(kind)
        r = {c: v[k] for c, v in t.items() if isinstance(v, np.ndarray)}
        X, S, names = design(r, kind)
        par = fit(X, S, r["obs"] - MID, reset=None if kind == "max" else r["reset"] - MID)
        out[kind] = {"rows": int(k.sum()), "names": names, "par": [round(float(x), 5) for x in par]}
    Path("config/town_temp_fit.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.towntemp")
    ap.add_argument("step", choices=["truth", "resets", "ground", "fetch", "night", "table", "score", "final"])
    ap.add_argument("--part", default="1/1")
    a = ap.parse_args(argv)
    if a.step in ("fetch", "night"):
        return min(1, fetch(a.part, night_run if a.step == "night" else None))
    {"truth": truth, "resets": resets, "ground": ground, "table": table, "score": score, "final": final}[a.step]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
