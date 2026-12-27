"""A drive along real roads: the main roads of North America (Natural Earth, public domain; data/world/build_roads.py), and the
way between a route's stops that a driver would take, interstates first. For drawing and for reading the weather along the way;
it is not turn-by-turn directions, and `route` says None when the roads don't join up.
"""

from __future__ import annotations

import functools
import gzip
import heapq
import json
import math

import numpy as np

from bb import config

ROADS = config.ROOT / "data" / "world" / "roads.json.gz"
NET = config.ROOT / "data" / "world" / "roadnet.npz"
SLOWER = {"i": 1.0, "f": 1.45, "s": 1.7}          # how much longer a mile of that road feels
JOIN_KM = 1.2                                      # ends this near each other are one junction


@functools.lru_cache(maxsize=1)
def world() -> list:
    return json.loads(gzip.decompress(ROADS.read_bytes()))


def km(a, b) -> float:
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return 111.2 * math.hypot((a[0] - b[0]) * k, a[1] - b[1])


def inside(box) -> list:
    """The roads that touch a [west, east, south, north] box."""
    w, e, s, n = box
    return [r for r in world() if any(w <= x <= e and s <= y <= n for x, y in r[2])]


@functools.lru_cache(maxsize=1)
def _net() -> dict:
    """The roads as one network of points (data/world/build_roadnet.py): a few numbers each, so that a long way needs little memory."""
    with np.load(NET) as z:
        d = {k: z[k] for k in ("xy", "off", "to", "far")}
    d["to"] = d["to"] + np.repeat(np.arange(len(d["xy"]), dtype=np.int32), np.diff(d["off"]))
    return d


def _path(a: int, b: int) -> list[int] | None:
    """The points between two of them that take the shortest to feel, looking toward the goal first."""
    d = _net()
    off, to, far = d["off"], d["to"], d["far"]
    x, y = (d["xy"][:, i] / 1000 for i in (0, 1))
    left = 11120 * .97 * np.hypot((x - x[b]) * np.cos(np.radians((y + y[b]) / 2)), y - y[b])          # hundredths of a kilometer still to go at the very least
    best, came, todo = {a: 0}, {}, [(float(left[a]), 0, a)]
    while todo:
        _, done, u = heapq.heappop(todo)
        if u == b:
            out = [b]
            while out[-1] != a:
                out.append(came[out[-1]])
            return out[::-1]
        if done > best[u]:
            continue
        for v, w in zip(to[off[u]:off[u + 1]].tolist(), far[off[u]:off[u + 1]].tolist()):
            if done + w < best.get(v, math.inf):
                best[v], came[v] = done + w, u
                heapq.heappush(todo, (done + w + float(left[v]), done + w, v))
    return None


def route(stops: list[dict], off_km: float = 40.0) -> dict | None:
    """{line: [[lon, lat, mile]], stops: [mile of each stop], miles} through the stops in order; None when no road joins them."""
    pts = [(float(s["lon"]), float(s["lat"])) for s in stops]
    if len(pts) < 2:
        return None
    xy = _net()["xy"] / 1000
    near = [int(np.hypot((xy[:, 0] - x) * math.cos(math.radians(y)), xy[:, 1] - y).argmin()) for x, y in pts]
    if any(km(xy[i], p) > off_km for i, p in zip(near, pts)):
        return None
    line, marks = [near[0]], [0]
    for a, b in zip(near, near[1:]):
        leg = _path(a, b)
        if leg is None:
            return None
        line += leg[1:]
        marks.append(len(line) - 1)
    line = [(round(float(x), 3), round(float(y), 3)) for x, y in xy[line]]
    at = [0.0]
    for a, b in zip(line, line[1:]):
        at.append(at[-1] + km(a, b) * 0.62137)
    return {"line": [[p[0], p[1], round(m, 1)] for p, m in zip(line, at)], "stops": [round(at[i], 1) for i in marks], "miles": round(at[-1])}
