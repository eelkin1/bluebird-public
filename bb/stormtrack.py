"""V7 The Storm Table: where each ensemble member takes a storm (the tracker; bb.stormcamps groups the tracks).

    python -m bb.stormtrack pull --lat 42.36 --lon -71.06 --out tracks.json

Sea-level pressure from the weather centres' own files, member by member: ECMWF's ensemble (50), NOAA's (31) and Canada's
(21, shared through NOAA). In each member, at each 6-hour step, a storm centre is a point lower than everything within
`apart_deg` and at least `depth_pa` below the mean pressure `ring_km` around it. Centres are joined from one step to the next by
the nearest one to where the storm was heading. Nothing is read or made up between the steps.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bb import cards, config, ens, grib, natens, net

UTC = timezone.utc
KM = 111.2
FAMILIES = ("ecmwf", "gefs", "geps")


def cfg() -> dict:
    return config.load("stormtable")


# ----- the fields ---------------------------------------------------------------------------------------------
def box(lat: float, lon: float, c: dict) -> tuple[float, float, float, float]:
    """(north, south, west, east) searched for storms around a place, on whole degrees."""
    a = c["area"]
    return (min(80, math.floor(lat) + a["north"]), max(5, math.floor(lat) - a["south"]),
            math.floor(lon) - a["west"], math.floor(lon) + a["east"])


def decode(msg: bytes, area: tuple, stride: int = 1) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(lats north to south, lons west to east, values) of one global latitude-longitude field inside `area`."""
    import eccodes
    if msg[:4] != b"GRIB":              # a server's error page
        raise ValueError("not a GRIB message")
    h = eccodes.codes_new_from_message(msg)
    try:
        g = lambda k: eccodes.codes_get(h, k)
        ni, nj = g("Ni"), g("Nj")
        la0, lo0 = g("latitudeOfFirstGridPointInDegrees"), g("longitudeOfFirstGridPointInDegrees")
        d = g("iDirectionIncrementInDegrees")
        south_first, rows_alternate = g("jScansPositively"), g("alternativeRowScanning")
        v = np.asarray(eccodes.codes_get_values(h)).reshape(nj, ni)
    finally:
        eccodes.codes_release(h)
    if rows_alternate:
        v = v.copy()
        v[1::2] = v[1::2, ::-1]
    lats = la0 + np.arange(nj) * (d if south_first else -d)
    if south_first:
        v, lats = v[::-1], lats[::-1]
    n, s, w, e = area
    rows = np.flatnonzero((lats <= n + 1e-6) & (lats >= s - 1e-6))[::stride]
    lons = np.arange(w, e + 1e-6, d * stride)
    cols = np.rint(((lons - lo0) % 360) / d).astype(int) % ni
    return lats[rows], lons, v[np.ix_(rows, cols)].astype(np.float32)


def _steps(c: dict, first: int, last: int) -> list[int]:
    e = int(c["steps"]["every_h"])
    return [f for f in range(e, min(int(c["steps"]["reach_h"]), last) + 1, e) if f >= first]


def newest(fam: str, now: datetime, c: dict, get) -> datetime:
    s, last = c["sources"][fam], _steps(c, 0, 999)[-1]
    spec = {"cycles": s["cycles"], "after_h": s["after_h"], "max_back_h": 30}
    return natens.newest(spec, now, lambda t: natens._exists(marker(fam, t, last, c), get))


def members(fam: str, c: dict) -> list[str]:
    return ["gec00"] + [f"gep{i:02d}" for i in range(1, int(c["sources"][fam]["members"]) + 1)]


def marker(fam: str, init: datetime, f: int, c: dict) -> str:
    if fam == "ecmwf":
        return ens.url("ecmwf", init, f, base=ens.mirror_bases("ecmwf", init)[0]).replace(".grib2", ".index")
    return url(fam, init, members(fam, c)[-1], f, c) + ".idx"


def url(fam: str, init: datetime, mem: str, f: int, c: dict) -> str:
    kw = dict(ymd=f"{init:%Y%m%d}", hh=f"{init:%H}", mem=mem, f3=f"{f:03d}")
    if fam == "geps":
        return config.load("natens")["geps"]["url"].format(**kw)
    return ens._src("gefs")["bucket"] + "/" + c["sources"]["gefs"]["path"].format(**kw)


def jobs(fam: str, init: datetime, steps: list[int], c: dict, get) -> list[tuple]:
    """[(member, step, url, byte range)] of the sea-level pressure fields."""
    out = []
    if fam == "ecmwf":
        def index(f):
            u = ens.url("ecmwf", init, f, base=ens.mirror_bases("ecmwf", init)[0])
            try:
                return f, u, get(u.replace(".grib2", ".index"), None).decode()
            except net.Throttled:
                raise
            except OSError:              # the 06Z and 18Z runs stop at 144 h
                return f, u, ""
        with ThreadPoolExecutor(4) as pool:
            got = list(pool.map(index, steps))
        for f, u, idx in got:
            for r in ens.parse_ecmwf_index(idx):
                if r.get("param") == c["sources"]["ecmwf"]["param"]:
                    off = int(r["_offset"])
                    out.append((f"{r['type']}{int(r.get('number', 0)):02d}", f, u,
                                grib.IdxEntry(0, off, off + int(r["_length"]) - 1, r["date"], "msl", "sfc", r["step"], "")))
        return out
    keys = [(m, f) for f in steps for m in members(fam, c)]
    if fam == "geps":        # NOMADS cuts the field out itself: one request a field, half of what its index files would take
        kw = dict(ymd=f"{init:%Y%m%d}", hh=f"{init:%H}")
        return [(m, f, c["sources"]["geps"]["cut"].format(mem=m, f3=f"{f:03d}", **kw), None) for m, f in keys]

    def one(k):
        u = url(fam, init, k[0], k[1], c)
        try:
            e = next((x for x in grib.parse_idx(get(u + ".idx", None).decode()) if x.var == "PRMSL"), None)
        except net.Throttled:
            raise
        except OSError:
            e = None
        return None if e is None else (*k, u, e)
    with ThreadPoolExecutor(int(c["workers"])) as pool:
        return [j for j in pool.map(one, keys) if j]


def together(jobs: list[tuple], c: dict, raw, read) -> dict[tuple, tuple]:
    """{(member, step): read(message)}: many byte ranges of one file in one request, which only ECMWF's own server is known to answer.
    (Amazon's copy would send the whole 4 GB file, so `raw` must never move on to a mirror.) A request that fails leaves its
    fields to be asked for one by one."""
    s = c["sources"]["ecmwf"]["together"]
    by: dict[str, list] = {}
    for j in jobs:
        if j[2].startswith(s["host"]):
            by.setdefault(j[2], []).append(j)
    asks = [(u, js[i:i + int(s["ranges"])]) for u, js in by.items() for i in range(0, len(js), int(s["ranges"]))]

    def one(ask) -> dict:
        try:
            body = raw(ask[0], "bytes=" + ",".join(f"{j[3].offset}-{j[3].end}" for j in ask[1]))
        except (net.Throttled, net.BudgetSpent, OSError):
            return {}
        return {k: read(msg) for k, msg in parts(body, {j[3].offset: (j[0], j[1]) for j in ask[1]}).items()}
    out: dict = {}
    with ThreadPoolExecutor(int(s["at_once"])) as pool:
        for got in pool.map(one, asks):
            out |= got
    return out


PART = re.compile(rb"content-range: bytes (\d+)-(\d+)/[^\r]*(?:\r\n[^\r]+)*\r\n\r\n", re.I)


def parts(body: bytes, want: dict[int, tuple]) -> dict[tuple, bytes]:
    """The whole messages of a many-range answer, by the byte each part says it starts at."""
    out, i = {}, 0
    while m := PART.search(body, i):
        a, b = int(m[1]), int(m[2])
        i = m.end() + b - a + 1
        msg = body[m.end():i]
        if a in want and len(msg) == b - a + 1 and msg[:4] == b"GRIB" and msg[-4:] == b"7777":
            out[want[a]] = msg
    return out


def fields(fam: str, init: datetime, steps: list[int], area: tuple, c: dict, get, raw=None) -> dict:
    """{"lats", "lons", "p": {member: {step: field}}} for one centre's run; a field that fails is left out."""
    stride, out, grid = int(c["sources"][fam].get("stride", 1)), {}, {}
    todo = jobs(fam, init, steps, c, get)
    have = together(todo, c, raw, lambda m: decode(m, area, stride)) if fam == "ecmwf" and raw else {}

    def one(j):
        try:
            la, lo, v = have.get(j[:2]) or decode(grib.fetch_one((j[2], j[3]), get) if j[3] else get(j[2], None), area, stride)
        except (net.Throttled, net.BudgetSpent):
            return None
        except (OSError, ValueError):
            return None
        return j[0], j[1], la, lo, v
    with ThreadPoolExecutor(int(c["workers"])) as pool:
        for r in pool.map(one, todo):
            if r:
                out.setdefault(r[0], {})[r[1]] = r[4]
                grid = {"lats": r[2], "lons": r[3]}
    return grid | {"p": out}


# ----- the centres and the tracks -----------------------------------------------------------------------------
def km(la1, lo1, la2, lo2):
    """Great-circle distance (km); arrays welcome."""
    a, b, d = np.radians(la1), np.radians(la2), np.radians(np.asarray(lo2) - np.asarray(lo1))
    h = np.sin((b - a) / 2) ** 2 + np.cos(a) * np.cos(b) * np.sin(d / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


def _smooth(p: np.ndarray, passes: int) -> np.ndarray:
    for _ in range(passes):
        q = np.pad(p, 1, mode="edge")
        p = sum(q[1 + a:q.shape[0] - 1 + a, 1 + b:q.shape[1] - 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1)) / 9.0
    return p


def centres(p: np.ndarray, lats: np.ndarray, lons: np.ndarray, t: dict, high: np.ndarray | None = None) -> list[tuple]:
    """[(lat, lon, pressure Pa, depth Pa)] of the storm centres in one field, deepest first."""
    d = float(lats[0] - lats[1])
    r = int(round(t["apart_deg"] / d))
    s = _smooth(p, int(t["smooth"]))
    ny, nx = s.shape
    low = np.ones((ny - 2 * r, nx - 2 * r), bool)
    mid = s[r:ny - r, r:nx - r]
    for a in range(-r, r + 1):
        for b in range(-r, r + 1):
            if a or b:
                low &= mid <= s[r + a:ny - r + a, r + b:nx - r + b]
    out = []
    for j, i in zip(*np.nonzero(low)):
        j, i = j + r, i + r
        if high is not None and high[j, i]:
            continue
        la, lo = float(lats[j]), float(lons[i])
        near = km(la, lo, lats[:, None], lons[None, :])
        ring = np.abs(near - t["ring_km"]) < 60
        depth = float(s[ring].mean() - s[j, i])
        if depth < t["depth_pa"]:
            continue

        def off(m, z, q):              # the bottom of the curve through three points: finer than the grid in space only
            k = m - 2 * z + q
            return 0.0 if k <= 0 else float(np.clip(0.5 * (m - q) / k, -0.5, 0.5))
        la -= d * off(s[j - 1, i], s[j, i], s[j + 1, i])
        lo += d * off(s[j, i - 1], s[j, i], s[j, i + 1])
        out.append((round(la, 2), round(lo, 2), float(p[j - 1:j + 2, i - 1:i + 2].min()), depth))
    return sorted(out, key=lambda x: -x[3])


def link(by_step: dict[int, list[tuple]], t: dict, every_h: int) -> list[list[tuple]]:
    """[[(step, lat, lon, pressure), ...], ...]: centres joined step to step, nearest to where each storm was heading."""
    live, done = [], []
    for f in sorted(by_step):
        got = by_step[f]
        keep = [k for k in live if k[-1][0] == f - every_h]
        done += [k for k in live if k[-1][0] != f - every_h]
        pairs = []
        for a, k in enumerate(keep):
            _, la, lo, p = k[-1]
            gla, glo = (la, lo) if len(k) < 2 else (2 * la - k[-2][1], 2 * lo - k[-2][2])
            for b, (la2, lo2, p2, _) in enumerate(got):
                if km(la, lo, la2, lo2) <= t["link_km_per_h"] * every_h:
                    w = 1.0 if len(k) > 1 else 0.6
                    pairs.append((w * float(km(gla, glo, la2, lo2)) + (1 - w) * float(km(la, lo, la2, lo2)) + abs(p2 - p) / 10, a, b))
        used_a, used_b = set(), set()
        for _, a, b in sorted(pairs):
            if a not in used_a and b not in used_b:
                used_a.add(a), used_b.add(b)
                keep[a].append((f, *got[b][:3]))
        done += [k for a, k in enumerate(keep) if a not in used_a]
        live = [k for a, k in enumerate(keep) if a in used_a] + [[(f, *g[:3])] for b, g in enumerate(got) if b not in used_b]
    return [k for k in done + live if k[-1][0] - k[0][0] >= t["short_h"]]


def tracks(got: dict, c: dict, high: np.ndarray | None = None) -> dict[str, list]:
    """{member: tracks} of one centre's run."""
    return {m: link({f: centres(p, got["lats"], got["lons"], c["track"], high) for f, p in by.items()}, c["track"], int(c["steps"]["every_h"]))
            for m, by in got["p"].items()}


def high_ground(area: tuple, c: dict, get=None) -> np.ndarray | None:
    return None


def pull(lat: float, lon: float, now: datetime, first_h: int = 0, last_h: int = 999, get=None, fams=FAMILIES, inits: dict | None = None,
         log=lambda *_: None) -> dict:
    c, get = cfg(), get or natens._fetch
    area = box(lat, lon, c)
    out = {"lat": lat, "lon": lon, "area": area, "families": {}, "gaps": []}
    for fam in fams:
        t0 = time.monotonic()
        g = ens.with_mirrors(get, ens.mirror_bases("ecmwf", now)) if fam == "ecmwf" else get
        try:
            init = (inits or {}).get(fam) or newest(fam, now, c, g)
            got = fields(fam, init, _steps(c, first_h, last_h), area, c, g, get)
            tr = tracks(got, c) if got["p"] else {}
        except OSError as x:
            out["gaps"].append(f"{fam}: {x}"[:160])
            continue
        if len(tr) < int(c["sources"][fam]["least"]):
            out["gaps"].append(f"{fam}: only {len(tr)} members arrived")
            continue
        out["families"][fam] = {"init_utc": cards.utc_text(init), "members": tr}
        log(fam, init, len(tr), "members", round(time.monotonic() - t0), "s")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormtrack")
    ap.add_argument("cmd", choices=["pull"])
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--now")
    ap.add_argument("--only", nargs="*", default=list(FAMILIES))
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(UTC)
    res = pull(a.lat, a.lon, now, fams=a.only, log=lambda *x: print(*x, file=sys.stderr, flush=True))
    Path(a.out).write_text(json.dumps(res))
    print(json.dumps({"gaps": res["gaps"], "families": {k: len(v["members"]) for k, v in res["families"].items()}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
