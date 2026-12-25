"""The Storm Table counts every ensemble member; this follows one run a centre, the one people mean by "the American model" or "the
European model" (bb.stormtrack's own tracker, on sea-level pressure). For Canada it is the main run of its ensemble: the big one
isn't free to us.

- `track_run`: one main run's storm tracks. `analysis`: where storms really were, by one centre's own analyses.
- `truth`: the midpoint of the American and European analyses, where they agree.
- `match`, `errors`: which forecast track is which storm's, and how far off it was: to the right, ahead, too deep.
"""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

from bb import config, ens, grib, natens, stormtrack

UTC = timezone.utc
PRESSURE = {"gfs": "PRMSL", "ecmwf": "msl"}


def cfg() -> dict:
    return config.load("stormmodels")


# ----- one field of a main run -----------------------------------------------------------------------------------------
def entries(model: str, t: datetime, f: int, get=None, bases: list[str] | None = None) -> list[tuple[str, str, str, grib.IdxEntry]]:
    """[(name, level, how it is counted, url and bytes)] of one forecast file, as [(name, level, span text, url, entry)]."""
    get, m = get or natens._fetch, cfg()["models"][model]
    if model == "gfs":
        u = m["url"].format(t=t, f=f)
        return [(e.var, e.level, e.forecast, u, e) for e in grib.parse_idx(get(u + ".idx", None).decode())]
    if model == "geps":
        u = stormtrack.url("geps", t, m["member"], f, stormtrack.cfg())
        return [(e.var, e.level, e.forecast, u, e) for e in grib.parse_idx(get(u + ".idx", None).decode())]
    out, err = [], None
    for b in bases or ens.mirror_bases("ecmwf", t):
        u = f"{b}/{m['key'].format(t=t, f=f)}.grib2"
        names = [u]
        if t.hour in (6, 18):                # these runs changed names; where neither is there, the AI model's and the ensemble's unperturbed run start from the same analysis
            names += [u.replace("/oper/", "/scda/").replace("-oper-", "-scda-")] + ([u.replace("/ifs/", "/aifs/"), u.replace("/oper/", "/enfo/").replace("-oper-fc", "-enfo-ef")] if f == 0 else [])
        for v in names:
            try:
                text = get(v.replace(".grib2", ".index"), None).decode()
            except OSError as x:
                err = x
                continue
            for r in map(json.loads, text.splitlines()):
                if r.get("levtype") == "sfc" and r.get("type") != "pf":
                    a = int(r["_offset"])
                    out.append((r["param"], "sfc", str(r.get("step")), v, grib.IdxEntry(0, a, a + int(r["_length"]) - 1, r["date"], r["param"], "sfc", str(r.get("step")), "")))
            return out
    raise err or OSError("no file")


def field(model: str, t: datetime, f: int, area: tuple, get=None, bases=None) -> tuple:
    """(lats, lons, sea-level pressure) of one step."""
    get = get or natens._fetch
    if model == "geps":
        c = stormtrack.cfg()["sources"]["geps"]
        body = get(c["cut"].format(ymd=f"{t:%Y%m%d}", hh=f"{t:%H}", mem=cfg()["models"]["geps"]["member"], f3=f"{f:03d}"), None)
        return stormtrack.decode(body, area, 1)
    u, e = next((x[3], x[4]) for x in entries(model, t, f, get, bases) if x[0] == PRESSURE[model])
    return stormtrack.decode(grib.fetch_one((u, e), get), area, int(cfg()["models"][model]["stride"]))


def _centres(model: str, t: datetime, f: int, area: tuple, get, bases) -> list | None:
    try:
        la, lo, p = field(model, t, f, area, get, bases)
    except (OSError, ValueError, StopIteration):
        return None
    return stormtrack.centres(p, la, lo, stormtrack.cfg()["track"])


def track_run(model: str, t: datetime, area: tuple, last_h: int | None = None, get=None, bases=None, workers: int = 8) -> dict:
    """{"tracks": [[(hour ahead, lat, lon, Pa), ...]], "missing": [hours that couldn't be read]} of one main run."""
    c = stormtrack.cfg()
    steps = list(range(0 if model != "geps" else 6, min(last_h or 999, int(cfg()["models"][model]["reach_h"])) + 1, int(c["steps"]["every_h"])))
    with ThreadPoolExecutor(workers) as pool:
        got = dict(zip(steps, pool.map(lambda f: _centres(model, t, f, area, get, bases), steps)))
    return {"tracks": stormtrack.link({f: v for f, v in got.items() if v is not None}, c["track"], int(c["steps"]["every_h"])),
            "missing": [f for f, v in got.items() if v is None]}


def analysis(model: str, a: datetime, b: datetime, area: tuple, get=None, bases=None, workers: int = 8) -> dict:
    """The storm tracks in one centre's own analyses from `a` to `b`, hours counted from `a`."""
    hours = list(range(0, int((b - a).total_seconds() // 3600) + 1, 6))
    with ThreadPoolExecutor(workers) as pool:
        got = dict(zip(hours, pool.map(lambda h: _centres(model, a + timedelta(hours=h), 0, area, get, bases), hours)))
    return {"tracks": stormtrack.link({h: v for h, v in got.items() if v is not None}, stormtrack.cfg()["track"], 6),
            "missing": [h for h, v in got.items() if v is None]}


# ----- what really happened --------------------------------------------------------------------------------------------
def inside(la: float, lo: float) -> bool:
    r = cfg()["region"]
    return r["south"] <= la <= r["north"] and r["west"] <= lo <= r["east"]


def truth(a: list, b: list, near_km: float | None = None) -> list[list[tuple]]:
    """Storms both analyses have, each fix the midpoint of the two: [[(hour, lat, lon, Pa), ...]]. A track of one is joined to
    the track of the other it lies nearest to, over the times they share; times further apart than `near_km` are dropped."""
    near_km = near_km or cfg()["truth"]["apart_km"]
    pairs = []
    for i, x in enumerate(a):
        at = {q[0]: q for q in x}
        for j, y in enumerate(b):
            if y[0][0] > x[-1][0] or y[-1][0] < x[0][0]:
                continue
            same = [(at[q[0]], q) for q in y if q[0] in at]
            ok = [(p, q) for p, q in same if stormtrack.km(p[1], p[2], q[1], q[2]) <= near_km]
            if len(ok) >= 2:
                pairs.append((-len(ok), i, j, ok))
    out, ua, ub = [], set(), set()
    for _, i, j, ok in sorted(pairs, key=lambda q: q[:3]):
        if i in ua or j in ub:
            continue
        ua.add(i), ub.add(j)
        out.append([(p[0], (p[1] + q[1]) / 2, (p[2] + q[2]) / 2, (p[3] + q[3]) / 2) for p, q in ok])
    return sorted(out, key=lambda k: k[0][0])


# ----- a forecast beside it --------------------------------------------------------------------------------------------
def match(real: list[list], made: list[list]) -> dict[int, int]:
    """{storm: forecast track}: the pairs with the smallest mean distance over the times they share, one to one."""
    m, pairs = cfg()["match"], []
    for i, x in enumerate(real):
        at = {q[0]: q for q in x}
        for j, y in enumerate(made):
            d = [float(stormtrack.km(at[q[0]][1], at[q[0]][2], q[1], q[2])) for q in y if q[0] in at]
            if len(d) >= m["times"] and np.mean(d) < m["km"]:
                pairs.append((float(np.mean(d)), i, j))
    out: dict[int, int] = {}
    for _, i, j in sorted(pairs):
        if i not in out and j not in out.values():
            out[i] = j
    return out


def heading(track: list, k: int) -> tuple[float, float] | None:
    """The unit vector (east, north) a track is moving along at its k-th fix, over the fixes either side."""
    a, b = track[max(0, k - 1)], track[min(len(track) - 1, k + 1)]
    x, y = (b[2] - a[2]) * math.cos(math.radians(track[k][1])), b[1] - a[1]
    d = math.hypot(x, y)
    return None if d * stormtrack.KM < 50 else (x / d, y / d)


def errors(real: list, made: list) -> list[dict]:
    """For each time both have: {h, km, right, ahead (km, on the real storm's heading; None when it hardly moves), pa (+ too weak)}."""
    at, out = {q[0]: q for q in made}, []
    for k, (h, la, lo, pa) in enumerate(real):
        if h not in at:
            continue
        _, fa, fo, fp = at[h]
        e, n = (fo - lo) * stormtrack.KM * math.cos(math.radians(la)), (fa - la) * stormtrack.KM
        u = heading(real, k)
        out.append({"h": h, "la": la, "lo": lo, "km": float(stormtrack.km(la, lo, fa, fo)), "pa": fp - pa,
                    "right": None if u is None else e * u[1] - n * u[0], "ahead": None if u is None else e * u[0] + n * u[1]})
    return out
