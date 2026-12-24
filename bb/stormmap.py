"""The map the Storm Table is drawn on, for any place on Earth: coasts, lakes, borders, names and hill shading on a flat square
around it (bb/stormland.py's projection). Land never moves, so a run writes each place's map to the app once.

    bake(lat, lon) -> one `scenes` document. Shapes are {"p": base64 int16 pairs, tenths of a km east and north; "n": points in each}.
"""

from __future__ import annotations

import base64
import functools
import gzip
import json

import numpy as np

from bb import config, land, stormland

LINES = config.ROOT / "data" / "world" / "lines.json.gz"      # Natural Earth, public domain (data/world/build_lines.py)


def doc_id(lat: float, lon: float) -> str:
    return "storm-" + land.doc_id(lat, lon)[5:]


@functools.lru_cache(maxsize=1)
def world() -> dict:
    d = json.loads(gzip.decompress(LINES.read_bytes()))
    for k in ("land", "lakes", "lines"):
        d[k] = [np.array(r, float) for r in d[k]]
    return d


def _fine(a: np.ndarray, step: float = 2.0) -> np.ndarray:
    """No piece longer than `step` degrees: a straight line on a globe bends on a flat map."""
    n = np.maximum(1, np.ceil(np.abs(np.diff(a, axis=0)).max(1) / step).astype(int))
    return np.concatenate([a[i] + (a[i + 1] - a[i]) * np.arange(k)[:, None] / k for i, k in enumerate(n)] + [a[-1:]])


def _cut(p: np.ndarray, half: float) -> np.ndarray:
    """A closed ring cut to the square, one side at a time; it stays closed."""
    for ax, s in ((0, 1), (0, -1), (1, 1), (1, -1)):
        if not len(p):
            break
        q = np.roll(p, -1, 0)
        d, e = half - s * p[:, ax], half - s * q[:, ax]
        out = []
        for a, b, u, v in zip(p, q, d, e):
            if u >= 0:
                out.append(a)
            if (u >= 0) != (v >= 0):
                out.append(a + (b - a) * u / (u - v))
        p = np.array(out).reshape(-1, 2)
    return p


def _thin(p: np.ndarray, km: float) -> np.ndarray:
    keep = [0]
    for i in range(1, len(p) - 1):
        if np.abs(p[i] - p[keep[-1]]).sum() >= km:
            keep.append(i)
    return p[keep + [len(p) - 1]] if len(p) > 1 else p


def _pack(shapes: list[np.ndarray]) -> dict:
    got = [np.rint(s * 10).astype("<i2") for s in shapes if len(s) > 1]
    return {"p": base64.b64encode(np.concatenate(got).tobytes()).decode() if got else "", "n": [len(s) for s in got]}


def shapes(lat: float, lon: float, half: float, thin: float) -> dict:
    """Land and lakes as closed rings, borders as open lines, in km on the flat map."""
    out: dict[str, list] = {"land": [], "lakes": [], "lines": []}
    flat = lambda a: np.stack(stormland.project(a[:, 1], a[:, 0], lat, lon), 1)
    for k in ("land", "lakes"):
        for r in world()[k]:
            p = flat(_fine(r))
            if (np.abs(p).max(1) < half * 3).any():
                q = _cut(p, half)
                if len(q) > 2:
                    out[k].append(_thin(q, thin))
    for r in world()["lines"]:
        p = flat(_fine(r))
        inside = (np.abs(p).max(1) < half).astype(int)
        edge = np.flatnonzero(np.diff(np.concatenate([[0], inside, [0]])))
        out["lines"] += [_thin(p[a:b], thin) for a, b in zip(edge[::2], edge[1::2]) if b - a > 1]
    return out


def names(lat: float, lon: float, half: float, c: dict) -> tuple[list, list]:
    """States and countries [[name, short name, east, north, rank]] (1 is named first), and big cities [[name, east, north]] far enough apart."""
    st = []
    for full, short, la, lo, size in world()["names"]:
        x, y = (float(v) for v in stormland.project(la, lo, lat, lon))
        if max(abs(x), abs(y)) < half:
            st.append([full, short, round(x), round(y), 1 if size >= c["big_km2"] else 2 if size >= c["small_km2"] else 3])
    st.sort(key=lambda s: (s[4], s[2] ** 2 + s[3] ** 2))
    city: list = []
    for n, la, lo, _ in sorted(world()["cities"], key=lambda q: -q[3]):
        x, y = (float(v) for v in stormland.project(la, lo, lat, lon))
        if max(abs(x), abs(y)) < half and np.hypot(x, y) >= c["home_km"] and all(np.hypot(x - a, y - b) >= c["cities_km"] for _, a, b in city):
            city.append([n, round(x), round(y)])
    return st, city[: int(c["cities"])]


def shade(lat: float, lon: float, km: float, n: int, zoom: int, get=None) -> str:
    """Hills lit from the northwest: one signed byte a cell, row 0 in the north."""
    m = stormland.bake(lat, lon, get, {"cells": n, "km": km, "zoom": zoom})
    h = np.frombuffer(base64.b64decode(m["h"]), "<i2").reshape(n, n).astype(float)
    q = np.pad(h, 1, mode="edge")
    e = (q[1:-1, 2:] - q[1:-1, :-2] + q[2:, 1:-1] - q[:-2, 1:-1]) / (km / n)        # metres up a km
    return base64.b64encode(np.rint(127 * np.clip(e / 62, -1, 1)).astype(np.int8).tobytes()).decode()


def bake(lat: float, lon: float, get=None) -> dict:
    c = config.load("stormtable")["map"]
    km = float(c["km"])
    s = shapes(lat, lon, km / 2, float(c["thin_km"]))
    st, city = names(lat, lon, km / 2, c)
    return {"kind": "stormmap", "lat": lat, "lon": lon, "km": km, **{k: _pack(v) for k, v in s.items()},
            "hills": {"n": int(c["cells"]), "h": shade(lat, lon, km, int(c["cells"]), int(c["zoom"]), get)}, "names": st, "cities": city}
