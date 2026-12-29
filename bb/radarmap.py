"""What lies under the radar map for one place: coasts, lakes, borders, main roads and towns. Land never moves, so it is made once a place.

    bake(lat, lon) -> one `scenes` document, id map-<spot>. Shapes are {"p": base64 int16 pairs, in quarters of a radar cell from the
    map's northwest corner; "n": points in each}. The radar itself is bb/minute/radarpic.py.
"""

from __future__ import annotations

import base64
import functools

import numpy as np

from bb import config, land
from bb.minute import radarpic

FILE = config.ROOT / "data" / "world" / "radarlines.npz"      # Natural Earth (public domain) and GeoNames (CC BY 4.0): data/world/build_radarlines.py
KINDS = ("land", "lakes", "lines", "roads")
FINE = 4


def doc_id(lat: float, lon: float) -> str:
    return "map-" + land.doc_id(lat, lon)[5:]


@functools.lru_cache(maxsize=1)
def world() -> dict:
    with np.load(FILE) as z:
        d = {k: z[k] for k in ("xy", "off", "kind", "towns")}
        d["names"] = str(z["names"]).split("\n")
    at = d["off"][:-1]
    d["low"], d["high"] = np.minimum.reduceat(d["xy"], at), np.maximum.reduceat(d["xy"], at)
    return d


def _cut(p: np.ndarray, w: float, h: float) -> np.ndarray:
    """A closed ring cut to a rectangle a little wider than the map, one side at a time; it stays closed."""
    pad = 20
    for ax, s, most in ((0, 1, w + pad), (0, -1, pad), (1, 1, h + pad), (1, -1, pad)):
        if not len(p):
            break
        q = np.roll(p, -1, 0)
        out = []
        for a, b, u, v in zip(p, q, most - s * p[:, ax], most - s * q[:, ax]):
            if u >= 0:
                out.append(a)
            if (u >= 0) != (v >= 0):
                out.append(a + (b - a) * u / (u - v))
        p = np.array(out).reshape(-1, 2)
    return p


def _pack(shapes: list[np.ndarray]) -> dict:
    got = [np.rint(s * FINE).astype("<i2") for s in shapes if len(s) > 1]
    return {"p": base64.b64encode(np.concatenate(got).tobytes()).decode() if got else "", "n": [len(s) for s in got]}


def bake(lat: float, lon: float, get=None) -> dict:
    """`get` is there so that it can stand among bb.land's makers; nothing is fetched."""
    c, d = config.load("minute")["map"], world()
    e = radarpic.edges(lat, lon, c)
    west, north, size, w, h = e["west"], e["north"], e["cell"], e["nx"], e["ny"]
    box = np.array([[west, north - h * size], [west + w * size, north]]) * 1000
    out: dict[str, list] = {k: [] for k in KINDS}
    for i in np.flatnonzero((d["high"] >= box[0]).all(1) & (d["low"] <= box[1]).all(1)):
        p = (d["xy"][d["off"][i]:d["off"][i + 1]] / 1000 - [west, north]) * [1 / size, -1 / size]
        if d["kind"][i] < 2:
            p = _cut(p, w, h)
            if len(p) > 2:
                out[KINDS[d["kind"][i]]].append(p)
            continue
        near = ((p > -40) & (p < [w + 40, h + 40])).all(1).astype(int)
        side = np.flatnonzero(np.diff(np.concatenate([[0], near, [0]])))
        out[KINDS[d["kind"][i]]] += [p[a:b] for a, b in zip(side[::2], side[1::2]) if b - a > 1]
    t = d["towns"]
    x, y = (t[:, 1] - west) / size, (north - t[:, 0]) / size
    inside, town = np.flatnonzero((x > 2) & (x < w - 2) & (y > 2) & (y < h - 2)), []
    for i in inside:                                          # biggest first; the page leaves out what would stand on another's name
        if all(abs(x[i] - a) + abs(y[i] - b) > c["towns_apart"] for _, a, b in town):
            town.append([d["names"][i], round(float(x[i]), 1), round(float(y[i]), 1)])
        if len(town) >= c["towns"]:
            break
    return {"kind": "radarmap", "v": 1, "lat": lat, "lon": lon, **e, "fine": FINE, **{k: _pack(v) for k, v in out.items()}, "towns": town}
