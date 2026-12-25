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
from collections import defaultdict

from bb import config

ROADS = config.ROOT / "data" / "world" / "roads.json.gz"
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


def _graph(roads) -> dict:
    g = defaultdict(list)
    for kind, _, line in roads:
        pts = [tuple(p) for p in line]
        for u, v in zip(pts, pts[1:]):
            d = km(u, v)
            g[u].append((v, d * SLOWER[kind]))
            g[v].append((u, d * SLOWER[kind]))
    cell = defaultdict(list)
    for p in list(g):
        cell[(int(p[0] * 50), int(p[1] * 50))].append(p)
    for p in list(g):
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                for q in cell.get((int(p[0] * 50) + i, int(p[1] * 50) + j), ()):
                    if q != p and (d := km(p, q)) < JOIN_KM:
                        g[p].append((q, d * 4))
    return g


def _path(g, a, b):
    best, came, todo = {a: 0.0}, {}, [(0.0, a)]
    while todo:
        d, u = heapq.heappop(todo)
        if u == b:
            out = [b]
            while out[-1] != a:
                out.append(came[out[-1]])
            return out[::-1]
        if d > best[u]:
            continue
        for v, w in g[u]:
            if d + w < best.get(v, math.inf):
                best[v], came[v] = d + w, u
                heapq.heappush(todo, (d + w, v))
    return None


def route(stops: list[dict], off_km: float = 40.0) -> dict | None:
    """{line: [[lon, lat, mile]], stops: [mile of each stop], miles} through the stops in order; None when no road joins them."""
    pts = [(float(s["lon"]), float(s["lat"])) for s in stops]
    if len(pts) < 2:
        return None
    w, e, s, n = min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts)
    pad = max(0.6, 0.25 * max(e - w, n - s))
    g = _graph(inside((w - pad, e + pad, s - pad, n + pad)))
    if not g:
        return None
    near = [min(g, key=lambda q: km(q, p)) for p in pts]
    if any(km(a, b) > off_km for a, b in zip(near, pts)):
        return None
    line, marks = [near[0]], [0]
    for a, b in zip(near, near[1:]):
        leg = _path(g, a, b)
        if leg is None:
            return None
        line += leg[1:]
        marks.append(len(line) - 1)
    at = [0.0]
    for a, b in zip(line, line[1:]):
        at.append(at[-1] + km(a, b) * 0.62137)
    return {"line": [[p[0], p[1], round(m, 1)] for p, m in zip(line, at)], "stops": [round(at[i], 1) for i in marks], "miles": round(at[-1])}
