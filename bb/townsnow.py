"""Snow at towns by temperature and height, against volunteer observers (level D2, part 2).

Rules: ops/prereg/d2-snow.md. Every step resumes; the raw pull stays in out/ (not committed).

    python -m bb.townsnow truth                the towns and their snow (ACIS), with their ground -> data/town/snow_towns.json.gz
    python -m bb.townsnow airports             the airports part 3 needs, pulled with the towns           -> data/town/ice_airports.json
    python -m bb.townsnow fetch [--part i/n]   the runs at every town                             -> out/townsnow/<run>.npz
    python -m bb.townsnow score                the fit, the test and the decision                 -> data/town/snow_score.json
    python -m bb.townsnow final                after a pass: the formula on all of it             -> config/town_snow_fit.json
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

from bb import towntemp as tt

UTC = timezone.utc
OUT, RAW = Path("data/town"), Path("out/townsnow")
SPANS = [(date(2024, 12, 1), date(2025, 3, 31)), (date(2025, 11, 1), date(2026, 4, 10)), (date(2026, 11, 1), date(2026, 12, 20))]
EVERY, TEST_FROM = 3, date(2025, 11, 1)
OWN_SNOW_FROM = date(2025, 11, 22)             # ECMWF's open files carry its own snow from this day
LEADS = (1, 3, 5)
EC_MEMBERS = 25                                  # control and members 1 to 24
EC_STEP, US_STEP = 3, 6
LEVELS = ("850", "700")
MIN_SHARE, MIN_SNOWS = 0.6, 5
SKIP = {"FL", "LA", "MS", "AL"}                 # too few snows to count


def runs() -> list[date]:
    all_ = [a + timedelta(days=i) for a, b in SPANS for i in range(0, (b - a).days + 1, EVERY)]
    return [d for d in all_ if not TEST_FROM <= d < OWN_SNOW_FROM]


def days_used() -> list[str]:
    last = str(datetime.now(UTC).date())
    return sorted(d for d in {str(r + timedelta(days=k)) for r in runs() for k in LEADS} if d <= last)


# ----- the towns ----------------------------------------------------------------------------------------------
def amount(v: list) -> float | None:
    """One ACIS [value, hour] as inches, only when read at 5 to 9 am; a trace is zero, a several-day total is nothing."""
    x, hr = v
    if hr not in (5, 6, 7, 8, 9) or x in ("M", "S"):
        return None
    if x == "T":
        return 0.0
    return None if x[-1:].isalpha() else float(x)


def pick(rows: dict[str, dict]) -> dict[str, dict]:
    """At most two towns a half-degree square: the lowest and the highest."""
    sq: dict[tuple, list] = {}
    for k in sorted(rows):
        sq.setdefault((math.floor(rows[k]["lat"] * 2), math.floor(rows[k]["lon"] * 2)), []).append(k)
    keep = set()
    for ks in sq.values():
        ks = sorted(ks, key=lambda k: (rows[k]["el"], k))
        keep |= {ks[0], ks[-1]}
    return {k: rows[k] for k in sorted(keep)}


def truth() -> None:
    want = days_used()

    def one(job) -> dict:
        st, (a, b) = job
        b = min(b + timedelta(days=5), date.fromisoformat(want[-1]))
        q = {"state": st, "sdate": str(a), "edate": str(b), "meta": "name,ll,elev,sids,state",
             "elems": [{"name": n, "interval": "dly", "duration": "dly", "add": "t"} for n in ("snow", "pcpn")]}
        for tries in range(4):
            try:
                r = urllib.request.Request("https://data.rcc-acis.org/MultiStnData", json.dumps(q).encode(), {"Content-Type": "application/json"})
                rows = json.load(urllib.request.urlopen(r, timeout=170))["data"]
                break
            except OSError:
                if tries == 3:
                    raise
        got = {}
        at = [(d, (date.fromisoformat(d) - a).days) for d in want if str(a) <= d <= str(b)]
        for s in rows:
            m = s["meta"]
            sids = [x.split() for x in m["sids"]]
            if {"3", "5"} & {t for _, t in sids} or "elev" not in m or "ll" not in m:
                continue
            got[sids[0][0]] = {"name": m["name"], "state": m["state"], "lat": m["ll"][1], "lon": m["ll"][0], "el": round(m["elev"] * 0.3048, 1),
                               "snow": {d: amount(s["data"][i][0]) for d, i in at}, "water": {d: amount(s["data"][i][1]) for d, i in at}}
        return got
    all_: dict[str, dict] = {}
    with ThreadPoolExecutor(8) as pool:
        for part in pool.map(one, [(s, sp) for s in tt.STATES if s not in SKIP for sp in SPANS]):
            for k, v in part.items():
                if k in all_:
                    all_[k]["snow"] |= v["snow"]
                    all_[k]["water"] |= v["water"]
                else:
                    all_[k] = v
    good = {}
    for k, v in all_.items():
        s = [v["snow"].get(d) for d in want]
        if sum(x is not None for x in s) >= MIN_SHARE * len(want) and sum(bool(x) for x in s) >= MIN_SNOWS:
            good[k] = v | {"snow": s, "water": [v["water"].get(d) for d in want]}
    towns = pick(good)
    pts = [(v["lat"], v["lon"]) for v in towns.values()]
    with ThreadPoolExecutor(6) as pool:
        rel = list(pool.map(lambda p: tt.relief(*p), pts))
    hs = {m: np.load(f"data/snowcut/{f}.npz")["h"] for m, f in (("ecmwf", "heights"), ("gefs", "heights_gefs"))}
    for v, r in zip(towns.values(), rel):
        v |= r | {m: max(0, int(h[round((v["lat"] + 90) * 4), round((v["lon"] + 180) * 4) % 1440])) for m, h in hs.items()}
    towns = {k: v for k, v in towns.items() if abs(v["z"] - v["el"]) <= tt.MAP_GAP_M}
    text = json.dumps({"days": want, "towns": towns}, separators=(",", ":"), sort_keys=True)
    (OUT / "snow_towns.json.gz").write_bytes(gzip.compress(text.encode(), mtime=0))
    print(len(all_), "stations,", len(good), "regular,", len(towns), "kept")


def airports() -> None:
    """Airports whose reports name freezing rain, for part 3 (bb.townice): pulled with the towns so each run is read once."""
    from bb import net

    def one(st: str) -> list[dict]:
        u = f"https://mesonet.agron.iastate.edu/geojson/network/{st}_ASOS.geojson"
        got = json.loads(net.default().get(u, cache=False))["features"]
        return [{"id": f["id"], "state": st, "lat": f["geometry"]["coordinates"][1], "lon": f["geometry"]["coordinates"][0],
                 "el": round(float(f["properties"]["elevation"]), 1)} for f in got
                if f["properties"].get("online") and len(f["id"]) == 3 and f["id"].isalpha()]
    with ThreadPoolExecutor(4) as pool:
        rows_ = {r["id"]: r for part in pool.map(one, [s for s in tt.STATES if s not in SKIP]) for r in part}
    hs = {m: np.load(f"data/snowcut/{f}.npz")["h"] for m, f in (("ecmwf", "heights"), ("gefs", "heights_gefs"))}
    for v in rows_.values():
        v |= {m: max(0, int(h[round((v["lat"] + 90) * 4), round((v["lon"] + 180) * 4) % 1440])) for m, h in hs.items()}
    (OUT / "ice_airports.json").write_text(json.dumps([rows_[k] for k in sorted(rows_)], separators=(",", ":")))
    print(len(rows_), "airports")


def points() -> list[tuple[float, float]]:
    """Every point pulled: the towns, then the airports."""
    return [(p["lat"], p["lon"]) for p in load()[1] + json.loads((OUT / "ice_airports.json").read_text())]


def load() -> tuple[list[str], list[dict]]:
    d = json.loads(gzip.decompress((OUT / "snow_towns.json.gz").read_bytes()))
    return d["days"], [{"id": k} | v for k, v in sorted(d["towns"].items())]


# ----- the runs -----------------------------------------------------------------------------------------------
def steps(lead: int, step: int) -> list[int]:
    """The hours a day's steps end on, with the hour the first one starts."""
    a = 24 * (lead - 1) + 12
    return list(range(a, a + 25, step))


def ec_jobs(d: date) -> tuple[list, list]:
    from bb import ens, grib
    c = datetime(d.year, d.month, d.day, tzinfo=UTC)
    jobs, keys = [], []
    for lead in LEADS:
        for f in steps(lead, EC_STEP):
            u = ens.url("ecmwf", c, f, base=tt.ECMWF)
            rows = ens.parse_ecmwf_index(tt._text(u.replace(".grib2", ".index")))
            control = any(r.get("type") == "cf" for r in rows)
            for r in rows:
                m, p, lev = int(r.get("number", 0)), r["param"], r.get("levelist")
                if m == EC_MEMBERS and not control:
                    m = 0
                if m >= EC_MEMBERS:
                    continue
                if (p in ("tp", "sf", "2t", "2d", "ptype") and r.get("levtype") == "sfc") or (p == "t" and lev in LEVELS and f % 6 == 0):
                    o, n = int(r["_offset"]), int(r["_length"])
                    jobs.append((u, grib.IdxEntry(0, o, o + n - 1, "", p, "", "", ""), "ecmwf"))
                    keys.append((p + (lev or "") if p == "t" else p, lead, f, m))
    return jobs, keys


US_VARS = {("APCP", "surface"): "tp", ("CSNOW", "surface"): "flag", ("TMP", "2 m above ground"): "2t", ("DPT", "2 m above ground"): "2d",
           ("CFRZR", "surface"): "ice", ("CICEP", "surface"): "sleet", ("CRAIN", "surface"): "rain"}
FLAGS = ("flag", "ice", "sleet", "rain")


def us_jobs(d: date, pool: ThreadPoolExecutor) -> tuple[list, list]:
    from bb import ens, grib
    c = datetime(d.year, d.month, d.day, tzinfo=UTC)
    mem = ens._src("gefs")["members"]
    files = [(i, lead, f, ens.url("gefs", c, f, m)) for i, m in enumerate(mem) for lead in LEADS for f in steps(lead, US_STEP)]
    jobs, keys = [], []
    for (i, lead, f, u), t in zip(files, pool.map(lambda x: tt._text(x[3] + ".idx"), files)):
        for e in grib.parse_idx(t):
            v = US_VARS.get((e.var, e.level))
            if v is None or (v in ("tp", *FLAGS) and (f == steps(lead, US_STEP)[0] or not e.forecast.startswith(f"{f - 6}-{f} hour"))):
                continue
            jobs.append((u, e, "gefs"))
            keys.append((v, lead, f, i))
    return jobs, keys


def fetch_run(d: date, pts: list[tuple[float, float]], pool: ThreadPoolExecutor) -> str:
    f = RAW / f"{d:%Y%m%d}.npz"
    if f.exists():
        return "had"
    arr = {}
    total = 0
    for src, (jobs, keys), n in (("ec", ec_jobs(d), EC_MEMBERS), ("us", us_jobs(d, pool), 31)):
        at = tt.grids(d, pts, {jobs[0][2]: jobs[0]}, RAW)
        got = dict(zip(keys, tt._pull(jobs, at, pool)))
        total += len(jobs)
        for v in sorted({k[0] for k in got}):
            for lead in LEADS:
                fs = sorted({k[2] for k in got if k[0] == v and k[1] == lead})
                hole = np.full(len(pts), np.nan, "f4")
                a = np.stack([np.stack([got.get((v, lead, x, m), hole) for m in range(n)]) for x in fs])     # [step, member, town]
                arr[f"{src}_{v}_{lead}"] = a.astype("f2") if v in FLAGS else a.astype("u1") if v == "ptype" else pack(a, v, src)
    tmp = f.with_suffix(".part.npz")
    np.savez_compressed(tmp, **arr)
    tmp.rename(f)
    return f"{total} messages"


def pack(a: np.ndarray, v: str, src: str) -> np.ndarray:
    """Water in hundredths of a mm (ECMWF writes metres from the start of the run: taken from the day's first hour), temperatures in
    hundredths of a kelvin over 180 K. The largest code is a hole."""
    if v in ("tp", "sf"):
        a = (a - a[:1]) * 100000 if src == "ec" else a * 100
        a = np.maximum(a, 0)
    else:
        a = (a - 180) * 100
    return np.where(np.isnan(a), 65535, np.clip(np.round(a), 0, 65534)).astype("u2")


def fetch(part: str) -> int:
    i, n = map(int, part.split("/"))
    RAW.mkdir(parents=True, exist_ok=True)
    pts, bad = points(), 0
    with ThreadPoolExecutor(16) as pool:
        for d in runs()[i - 1::n]:
            t = datetime.now()
            try:
                print(d, fetch_run(d, pts, pool), f"{(datetime.now() - t).seconds} s", flush=True)
            except (OSError, LookupError, ValueError) as e:
                bad += 1
                print(d, "MISSING", type(e).__name__, str(e)[:160], flush=True)
    return bad


# ----- the formula --------------------------------------------------------------------------------------------
LINES = (0.1, 0.5, 1, 2, 3, 4, 6, 8, 12)        # inches
IN_MM = 25.4
WET_LAPSE, LAPSE = 5.5, 6.5                      # C a km
RATIO = (3.0, 40.0)
GAP_KM = 0.6
NAMES = ["middle", "width", "a", "b", "c", "k", "spread", "narrower", "level", "slope"]
START = [1.0, 0.8, 2.0, -0.05, 0.0, 0.3, 0.7, 0.2, 0.0, 1.0]
SCALE = np.array([0.3, 0.3, 0.1, 0.02, 0.002, 0.2, 0.1, 0.05, 0.1, 0.1])


def wet_bulb(t: np.ndarray, td: np.ndarray) -> np.ndarray:
    return t - (t - np.minimum(td, t)) / 3


def step_snow(par, water, wet, gap_km) -> np.ndarray:
    """Snow (mm deep) of each step: water (mm) x frozen share x ratio x height. wet: wet bulb at the town's height, C;
    gap_km: the town above the model's ground."""
    mid, wid, a, b, c, k = par[:6]
    frozen = 1 / (1 + np.exp(np.clip((wet - mid) / max(abs(wid), 0.05), -30, 30)))
    u = np.clip(wet, -20, 2)
    ratio = np.clip(np.exp(np.clip(a + b * u + c * u * u, 0, 5)), *RATIO)
    return water * frozen * ratio * np.exp(k * np.clip(gap_km, -GAP_KM, GAP_KM))


def chances(total_in: np.ndarray, par, lines=LINES) -> np.ndarray:
    """[row, member] inches -> [row, line]: each member's amount spread by a factor (narrower for a big amount), averaged, then put
    through one curve (Amendment 4)."""
    spread, narrower, level, slope = par[6:10]
    ln = np.log(np.maximum(total_in, 1e-4))
    sp = np.maximum(abs(spread) * np.exp(-narrower * np.clip(ln, -2.5, 2.5)), 0.05)
    p = np.stack([tt.phi((ln - math.log(x)) / sp).mean(axis=1) for x in lines], axis=1)
    q = np.clip(p, 1e-4, 1 - 1e-4)
    return np.where(p < 1e-4, p, 1 / (1 + np.exp(-(level + slope * np.log(q / (1 - q))))))


def expected(p: np.ndarray) -> np.ndarray:
    """Mean snow (in) that goes with the chances at LINES: the area under them."""
    x, y = np.array((0, *LINES)), np.concatenate([p[:, :1], p], axis=1)
    return ((y[:, 1:] + y[:, :-1]) / 2 * np.diff(x)).sum(axis=1)


# ----- rows ---------------------------------------------------------------------------------------------------
def _read(z, k: str, n: int) -> np.ndarray:
    a = z[k][..., :n]                    # the towns; the airports after them belong to part 3
    if a.dtype == np.float16:
        return a.astype("f4")
    v = np.where(a == 65535, np.nan, a.astype("f4"))
    return v / 100 if "_tp_" in k or "_sf_" in k else v / 100 + 180 - 273.15


def day_parts(z, src: str, lead: int, ground: np.ndarray, z_town: np.ndarray) -> dict:
    """One run and lead: water, wet bulb at the town and today's snow, each [step, member, town]."""
    r = lambda v: _read(z, f"{src}_{v}_{lead}", len(z_town))
    half = lambda a: (a[1:] + a[:-1]) / 2
    gap = (z_town - ground) / 1000
    t, td = r("2t"), r("2d")
    if src == "ec":
        water = np.maximum(np.diff(r("tp"), axis=0), 0)
    else:
        water = r("tp")
    wet = half(wet_bulb(t, td)) - WET_LAPSE * gap
    out = {"water": water, "wet": wet, "gap": gap}
    warm = half(t) - LAPSE * gap
    if src == "ec":
        if f"ec_sf_{lead}" in z.files:
            sf = np.maximum(np.diff(r("sf"), axis=0), 0)
            out["now"] = np.where((np.abs(gap) > 0.1) & (warm >= 1.0), 0, sf).sum(axis=0) * 10
    else:
        out["now"] = (water * r("flag")).sum(axis=0) * 10
    return out


def rows(src: str, which: str) -> dict:
    """Rows with observed snow, today's amounts, and the wet steps as a flat list. which: "fit" (even squares, first winter), "test" (odd squares
    from TEST_FROM on), "fresh" (even squares from TEST_FROM on: scored for Amendment 4 only), "later" (test and fresh) or "all"."""
    days, pl = load()
    di = {d: i for i, d in enumerate(days)}
    lat, lon, zt = (np.array([p[k] for p in pl]) for k in ("lat", "lon", "z"))
    g = np.array([p["ecmwf" if src == "ec" else "gefs"] for p in pl], float)
    snow, melt = (np.array([[np.nan if v is None else v for v in p[k]] for p in pl], "f4") for k in ("snow", "water"))
    odd = (np.floor(lat / 2) + np.floor(lon / 2)).astype(int) % 2 == 1
    side = odd if which == "test" else ~odd if which in ("fit", "fresh") else np.ones(len(pl), bool)
    head, act, nrow = [], [], 0
    for d in runs():
        f = RAW / f"{d:%Y%m%d}.npz"
        if not f.exists() or (which != "all" and (d >= TEST_FROM) != (which != "fit")):
            continue
        with np.load(f) as z:
            for lead in LEADS:
                day = str(d + timedelta(days=lead))
                if day not in di:
                    continue
                q = day_parts(z, src, lead, g, zt)
                o = snow[:, di[day]]
                ok = side & ~np.isnan(o) & ~np.isnan(q["water"]).any(axis=(0, 1)) & ~np.isnan(q["wet"]).any(axis=(0, 1))
                k = np.flatnonzero(ok)
                if not len(k):
                    continue
                w, tw = q["water"][:, :, k], q["wet"][:, :, k]
                s, m, r = np.nonzero((w > 0.02) & (tw < 5))
                act.append(np.stack([w[s, m, r], tw[s, m, r], (zt - g)[k][r] / 1000]).astype("f4"))
                n = w.shape[1]
                head.append({"run": np.full(len(k), d.toordinal()), "lead": np.full(len(k), lead), "town": k, "obs": o[k], "melt": melt[k, di[day]],
                             "now": (q["now"][:, k].T / IN_MM).astype("f4") if "now" in q else np.full((len(k), n), np.nan, "f4"),
                             "slot": (nrow + r) * n + m})
                nrow += len(k)
    out = {c: np.concatenate([h[c] for h in head]) for c in head[0]}
    return out | {"act": np.concatenate(act, axis=1), "members": out["now"].shape[1], "gap": (zt - g)[out["town"]], "lat": lat[out["town"]],
                  "lon": lon[out["town"]], "ground": g[out["town"]]}


def totals(par, r: dict) -> np.ndarray:
    a = r["act"]
    s = step_snow(par, *a)
    n = len(r["obs"])
    return np.bincount(r["slot"], s, n * r["members"]).reshape(n, r["members"]) / IN_MM


def hits(obs: np.ndarray) -> np.ndarray:
    return np.stack([obs >= x - 1e-6 for x in LINES], axis=1)


def miss(par, r: dict) -> float:
    return float(((chances(totals(par, r), par) - hits(r["obs"])) ** 2).mean())


_ROWS: dict = {}                                 # what the forked workers read; set before they start


def _miss(par: list[float]) -> float:
    return miss(par, _ROWS)


def fit(r: dict, rounds: int = 60, start=None) -> np.ndarray:
    """Least mean squared miss, by BFGS with differences for the slope (worked out four at a time)."""
    import multiprocessing
    global _ROWS
    _ROWS = r
    with multiprocessing.get_context("fork").Pool(4) as pool:
        return _fit(r, rounds, start, pool.map)


def _fit(r: dict, rounds: int, start, many) -> np.ndarray:
    scale, n = SCALE, len(SCALE)
    f = lambda q: miss(q * scale, r)
    p = np.array(start if start is not None else START, float) / scale

    def slope(q):
        v = np.array(list(many(_miss, [(q + k * e) * scale for e in np.eye(n) * 0.01 for k in (1, -1)])))
        return (v[::2] - v[1::2]) / 0.02
    H, v, g = np.eye(n) * 100, f(p), slope(p)
    for _ in range(rounds):
        s = -H @ g
        if s @ g >= 0:
            H = np.eye(n) * 100
            s = -H @ g
        s *= min(1.0, 3 / np.abs(s).max())
        a = 1.0
        while (v2 := f(p + a * s)) > v + 1e-4 * a * (s @ g) and a > 1e-3:
            a /= 2
        if v2 >= v:
            break
        g2 = slope(p + a * s)
        ds, dg = a * s, g2 - g
        p, small = p + ds, v - v2 < 1e-7
        v, g, t = v2, g2, ds @ dg
        if small:
            break
        if t > 1e-14:
            I = np.eye(n)
            H = (I - np.outer(ds, dg) / t) @ H @ (I - np.outer(dg, ds) / t) + np.outer(ds, ds) / t
    return p * scale


def subset(r: dict, keep: np.ndarray) -> dict:
    n, m = len(r["obs"]), r["members"]
    new = np.full(n, -1)
    new[keep] = np.arange(keep.sum())
    row = r["slot"] // m
    a = keep[row]
    return {k: v[keep] if isinstance(v, np.ndarray) and k not in ("act", "slot") else v for k, v in r.items()} | \
           {"act": r["act"][:, a], "slot": new[row[a]] * m + r["slot"][a] % m}


# ----- the test -----------------------------------------------------------------------------------------------
def report(r: dict, par) -> dict:
    y = hits(r["obs"]).astype(float)
    tot = totals(par, r)
    new = chances(tot, par)
    now = np.stack([(r["now"] >= x - 1e-4).mean(axis=1) for x in LINES], axis=1)
    en, eo = (new - y) ** 2, (now - y) ** 2

    def part(m):
        if not m.any():
            return {"n": 0}
        return {"n": int(m.sum()), "snow_days": round(float(y[m, 2].mean()), 4), "now": round(float(eo[m].mean()), 5), "new": round(float(en[m].mean()), 5),
                "gain": gap5(en[m].mean(axis=1), eo[m].mean(axis=1), r["run"][m]),
                **{f"{LINES[i]}in": {"now": round(float(eo[m, i].mean()), 5), "new": round(float(en[m, i].mean()), 5), "said_now": round(float(now[m, i].mean()), 4),
                                    "said_new": round(float(new[m, i].mean()), 4), "happened": round(float(y[m, i].mean()), 4)} for i in (2, 5)}}
    every = np.ones(len(y), bool)
    cut = np.quantile(r["gap"], [1 / 3, 2 / 3])
    wet = np.bincount(r["slot"] // r["members"], r["act"][0] * r["act"][1], len(y)) / np.maximum(np.bincount(r["slot"] // r["members"], r["act"][0], len(y)), 1e-6)
    any_ = (new[:, 2] > 0.02) | (now[:, 2] > 0.02)
    lat, lon = r["lat"], r["lon"]
    out = {"all": part(every), "lead": {str(k): part(r["lead"] == k) for k in LEADS},
           "height": {n: part(m) for n, m in (("below", r["gap"] <= cut[0]), ("level", (r["gap"] > cut[0]) & (r["gap"] <= cut[1])), ("above", r["gap"] > cut[1]))},
           "height_cuts_m": [round(float(x)) for x in cut],
           "near_freezing": part(any_ & (wet > -2) & (wet < 1.5)), "cold": part(any_ & (wet < -6)),
           "northeast": part((lat > 40.5) & (lon > -80)), "s_appalachians": part((lat < 39) & (lat > 34) & (lon > -84.5) & (lon < -78)), "west": part(lon < -104),
           "off_100m": part(np.abs(r["gap"]) > 100),
           "bins_1in": {"now": tt.bins(now[:, 2], y[:, 2]), "new": tt.bins(new[:, 2], y[:, 2])}}
    big = r["obs"] >= 4
    out["when_4in_fell"] = {"n": int(big.sum()), "fell": round(float(r["obs"][big].mean()), 2), "now_mean": round(float(r["now"][big].mean()), 2),
                            "new_mean": round(float(expected(new)[big].mean()), 2)}
    out["by_height"] = pairs(r, r["now"].mean(axis=1), expected(new))
    c = {"1": out["all"]["gain"][1] > 0,
         "2": all(out["all"][k]["new"] < out["all"][k]["now"] for k in ("1in", "4in")) and all(v["gain"][0] > 0 for g in ("lead", "height") for v in out[g].values()),
         "3": all(abs(b["said"] - b["happened"]) <= 0.10 for b in out["bins_1in"]["new"][1:] if b["n"] >= 300)}
    return out | {"checks": c, "pass": all(c.values())}


def gap5(a, b, run) -> list[float]:
    """tt.gap to six places."""
    return [round(x / 1000, 6) for x in tt.gap(a * 1000, b * 1000, run)]


def pairs(r: dict, now: np.ndarray, new: np.ndarray) -> dict:
    """Towns in one grid square, 150 m or more apart: the extra snow on the higher one, forecast against measured."""
    cell = np.round(r["lat"] * 4) * 10000 + np.round(r["lon"] * 4)
    key = {}
    for i in range(len(cell)):
        key.setdefault((r["run"][i], r["lead"][i], cell[i]), []).append(i)
    a, b = [], []
    for v in key.values():
        for x in range(len(v)):
            for y in range(x + 1, len(v)):
                lo, hi = sorted((v[x], v[y]), key=lambda i: r["gap"][i])
                if r["gap"][hi] - r["gap"][lo] >= 150:
                    a.append(hi)
                    b.append(lo)
    if not a:
        return {"n": 0}
    a, b = np.array(a), np.array(b)
    o, p, q = r["obs"][a] - r["obs"][b], now[a] - now[b], new[a] - new[b]
    wet = (r["obs"][a] > 0) | (r["obs"][b] > 0)
    g = gap5((q - o) ** 2, (p - o) ** 2, r["run"][a])
    return {"n": len(a), "snowy": int(wet.sum()), "extra_measured_in": round(float(o[wet].mean()), 3), "extra_now_in": round(float(p[wet].mean()), 3),
            "extra_new_in": round(float(q[wet].mean()), 3), "gain": g, "pass": g[1] > 0}


def ratios(r: dict, par) -> list[dict]:
    """The ratio the formula gives at a wet bulb, beside the ratio measured (snow over melted water) on days with an inch from 0.1 in of water or more."""
    s = step_snow(par, *r["act"])
    row = r["slot"] // r["members"]
    n = len(r["obs"])
    sn, wa, tw = (np.bincount(row, x, n) for x in (s, r["act"][0], r["act"][0] * r["act"][1]))
    k = (r["obs"] >= 1) & (r["melt"] >= 0.1) & (wa > 0) & (r["lead"] == 1)
    t = tw[k] / wa[k]
    out = []
    for a, b in ((-30, -10), (-10, -6), (-6, -3), (-3, -1), (-1, 0.5), (0.5, 3)):
        m = (t >= a) & (t < b)
        if m.sum() >= 30:
            out.append({"wet_bulb_c": [a, b], "n": int(m.sum()), "measured": round(float(r["obs"][k][m].sum() / r["melt"][k][m].sum()), 1),
                        "formula": round(float(sn[k][m].sum() / wa[k][m].sum()), 1)})
    return out


def score() -> None:
    """The second formula (Amendment 4), fitted on the fit rows only: the test set, and the squares never scored before."""
    r = rows("ec", "fit")
    par = fit(r)
    out = {"made_utc": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "fit_rows": len(r["obs"]), "terms": {k: round(float(v), 4) for k, v in zip(NAMES, par)}}
    for src in ("ec", "us"):
        out[src] = {which: report(rows(src, which), par) for which in ("test", "fresh")}
        t = rows(src, "later")
        out[src]["by_height"] = pairs(t, t["now"].mean(axis=1), expected(chances(totals(par, t), par)))
        out[src]["pass"] = out[src]["test"]["pass"] and out[src]["fresh"]["pass"]
        if src == "ec":
            out["ratio"] = ratios(t, par)
    (OUT / "snow_score.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k not in ("ec", "us")} | {s: {"pass": out[s]["pass"], "by_height": out[s]["by_height"]} | {
        w: {k: out[s][w][k] for k in ("all", "lead", "height", "bins_1in", "checks", "by_height", "when_4in_fell")} for w in ("test", "fresh")} for s in ("ec", "us")}))


def final() -> None:
    """After a pass: the formula on every town and winter -> config/town_snow_fit.json. Refuses when no family passed, and names those that did."""
    got = json.loads((OUT / "snow_score.json").read_text())
    passed = [f for f in ("ec", "us") if got[f]["pass"]]
    if not passed:
        raise SystemExit("no family passed the score: nothing written")
    r = rows("ec", "all")
    par = fit(r)
    out = {"made_utc": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "rows": len(r["obs"]), "passed": passed, "names": NAMES, "par": [round(float(v), 5) for v in par],
           "show": round(float(r["obs"].mean() / totals(par, r).mean()), 4)}
    (OUT.parents[1] / "config/town_snow_fit.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.townsnow")
    ap.add_argument("step", choices=["truth", "airports", "fetch", "score", "final"])
    ap.add_argument("--part", default="1/1")
    a = ap.parse_args(argv)
    if a.step == "fetch":
        return min(1, fetch(a.part))
    {"truth": truth, "airports": airports, "score": score, "final": final}[a.step]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
