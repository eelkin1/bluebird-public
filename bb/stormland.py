"""The map under the Storm Table: real heights and sea depths on a square around a point, laid flat by distance and bearing
(azimuthal equidistant), so a mile is a mile near the middle. One signed byte pair a cell; below zero is sea.

    bake(lat, lon) -> {"lat", "lon", "km", "n", "h": base64 int16 metres, row 0 in the north}
"""

from __future__ import annotations

import base64
import math
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from bb import config, land

R = 6371.0


def project(lat, lon, lat0: float, lon0: float):
    """(east km, north km) of points on the flat map centred on (lat0, lon0)."""
    p, q, d = np.radians(lat), math.radians(lat0), np.radians(np.asarray(lon) - lon0)
    cosc = np.clip(math.sin(q) * np.sin(p) + math.cos(q) * np.cos(p) * np.cos(d), -1, 1)
    c = np.arccos(cosc)
    k = np.where(c < 1e-9, 1.0, c / np.where(c < 1e-9, 1.0, np.sin(c)))
    return R * k * np.cos(p) * np.sin(d), R * k * (math.cos(q) * np.sin(p) - math.sin(q) * np.cos(p) * np.cos(d))


def unproject(x, y, lat0: float, lon0: float):
    c = np.hypot(x, y) / R
    q, sc, cc = math.radians(lat0), np.sin(c), np.cos(c)
    rho = np.where(c < 1e-9, 1.0, c * R)
    lat = np.degrees(np.arcsin(np.clip(cc * math.sin(q) + y * sc * math.cos(q) / rho, -1, 1)))
    lon = lon0 + np.degrees(np.arctan2(x * sc, rho * math.cos(q) * cc - y * math.sin(q) * sc))
    return lat, lon


def bake(lat: float, lon: float, get=None, c: dict | None = None) -> dict:
    from bb import natens
    c, get = c or config.load("stormtable")["land"], get or natens._fetch
    n, km, z = int(c["cells"]), float(c["km"]), int(c["zoom"])
    side = np.linspace(-km / 2, km / 2, n)
    la, lo = unproject(side[None, :], side[::-1, None], lat, lon)
    w = 2 ** z
    tx, ty = land._tile_xy(np.clip(la, -84, 84), lo, z)
    px, py = tx * 256 - 0.5, ty * 256 - 0.5
    need = sorted({(int(j), int(i)) for j, i in zip((py // 256).ravel(), (px // 256).ravel())} |
                  {(int(j), int(i)) for j, i in zip(((py + 1) // 256).ravel(), ((px + 1) // 256).ravel())})

    def one(at):
        a = land.read_png(get(config.load("longsky")["land"]["tiles"].format(z=z, x=at[1] % w, y=min(w - 1, max(0, at[0]))))).astype(np.float32)
        return at, a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    with ThreadPoolExecutor(6) as pool:
        tiles = dict(pool.map(one, need))
    j0, i0 = min(t[0] for t in tiles), min(t[1] for t in tiles)
    big = np.zeros(((max(t[0] for t in tiles) - j0 + 1) * 256, (max(t[1] for t in tiles) - i0 + 1) * 256), np.float32)
    for (j, i), a in tiles.items():
        big[(j - j0) * 256:(j - j0 + 1) * 256, (i - i0) * 256:(i - i0 + 1) * 256] = a
    px, py = px - i0 * 256, py - j0 * 256
    i, j = np.floor(px).astype(int), np.floor(py).astype(int)
    u, v = px - i, py - j
    h = (big[j, i] * (1 - u) + big[j, i + 1] * u) * (1 - v) + (big[j + 1, i] * (1 - u) + big[j + 1, i + 1] * u) * v
    return {"lat": lat, "lon": lon, "km": km, "n": n, "h": base64.b64encode(np.clip(np.rint(h), -9000, 9000).astype("<i2").tobytes()).decode()}


def at_sea(lat: float, lon: float, get=None):
    """A test of points (east km, north km from the place): is that spot open sea?"""
    from bb import stormtrack
    m = bake(lat, lon, get)
    h = np.frombuffer(base64.b64decode(m["h"]), "<i2").reshape(m["n"], m["n"])
    low = stormtrack.cfg()["names"]["sea_m"]

    def one(x: float, y: float) -> bool:
        i, j = (int(round((v / m["km"] + 0.5) * (m["n"] - 1))) for v in (x, -y))
        return 0 <= i < m["n"] and 0 <= j < m["n"] and bool(h[j, i] < low)
    return one
