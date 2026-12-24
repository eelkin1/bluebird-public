"""What the sky over one place looks like now, from the weather satellite, the radar and the airports nearby.

GOES scans the lower 48 every 5 minutes. For each scan NOAA works out, for every 2 km pixel, whether there is cloud, how high its
top is, how thick it is to light, and whether it is water or ice; by day the red channel adds a picture at 0.5 km. This module
reads only the pieces of those files round the place (about 3 MB of 100), and puts each cloud over the ground it is really over:
seen slantwise, a cloud 10 km up looks about 12 km further north than it is (`lift`).

What a satellite can't tell: anything under a thick cloud. The underside comes from the airports' ceilometers, and
`words` and the page say whose number each one is. Only numpy, h5py and the standard library.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import io
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

UTC = dt.timezone.utc
KM_PER_DEG = 111.195
SAT_R, EQ, POL = 42164160.0, 6378137.0, 6356752.31414      # metres: the satellite's distance, Earth's two radii (GRS80, as GOES files use)
PRODUCTS = {"top": ("ACHA2KMC", "HT"), "thick": ("CODC", "COD"), "mask": ("ACMC", "BCM"), "phase": ("ACTPC", "Phase")}
PHOTO = ("CMIPC", "CMI", "C02")
THICK_MAX = 160.0
CLEAR, WATER, ICE = 0, 1, 2


class Unseen(ValueError):
    """No satellite of ours sees this place; the message is what the page says."""


# where things are ------------------------------------------------------------------------------------------------
def zenith(lat: float, lon: float, sat_lon: float) -> float:
    """How far from straight overhead the satellite stands, degrees; over 90 is below the horizon."""
    c = math.cos(math.radians(lat)) * math.cos(math.radians(lon - sat_lon))
    r = 6371.0 / 42164.0
    return math.degrees(math.atan2(math.sqrt(max(0.0, 1 - c * c)), c - r))


def satellite(lat: float, lon: float, cfg: dict) -> dict:
    """The satellite whose 5-minute picture holds the whole block round the place; of those, the one that looks down least
    slantwise. Where none holds it all, the one that holds most of it."""
    la, lo = ground(lat, lon, cfg["grids"]["near"]["half_km"], cfg["grids"]["near"]["half_km"] / 8)
    best = None
    for s in cfg["satellites"]:
        z = zenith(lat, lon, s["lon"])
        if z > cfg["reach_deg"]:
            continue
        x0, x1, y0, y1 = s["sees"]
        held = np.ones(la.shape, bool)
        for h in (0.0, float(cfg["top_max_m"])):
            x, y = angles(la, lo, h, s["lon0"])
            held &= (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
        n = held.shape[0] // 2
        rank = (round(float(held.mean()), 2), -z)
        if held[n, n] and (best is None or rank > best[0]):
            best = (rank, s)
    if best is None:
        raise Unseen("The satellite pictures Bluebird reads cover the lower 48 states, Hawaii and Puerto Rico. This place is outside them.")
    return best[1]


def angles(lat, lon, high, lon0: float) -> tuple[np.ndarray, np.ndarray]:
    """The satellite's scan angles (x, y; radians) toward a point `high` metres up."""
    la, lo = np.radians(lat), np.radians(np.asarray(lon) - lon0)
    e2 = 1 - (POL / EQ) ** 2
    pc = np.arctan((POL / EQ) ** 2 * np.tan(la))
    rc = POL / np.sqrt(1 - e2 * np.cos(pc) ** 2) + high
    sx, sy, sz = SAT_R - rc * np.cos(pc) * np.cos(lo), -rc * np.cos(pc) * np.sin(lo), rc * np.sin(pc)
    return np.arcsin(-sy / np.sqrt(sx * sx + sy * sy + sz * sz)), np.arctan(sz / sx)


def ground(lat: float, lon: float, half_km: float, cell_km: float) -> tuple[np.ndarray, np.ndarray]:
    """Latitudes and longitudes of a square of cells round the place: row 0 in the north, the place in the middle cell."""
    n = round(half_km / cell_km)
    k = np.arange(-n, n + 1) * cell_km / KM_PER_DEG
    la = lat - k[:, None]
    lo = lon + k[None, :] / math.cos(math.radians(lat))
    return np.broadcast_to(la, (2 * n + 1,) * 2), np.broadcast_to(lo, (2 * n + 1,) * 2)


# reading a piece of a big file -------------------------------------------------------------------------------------
class Remote(io.RawIOBase):
    """A file on the web read in blocks, each once. `get_range(url, "bytes=a-b")` is passed in, so tests run offline."""
    BLOCK = 65536

    def __init__(self, url: str, size: int, get_range):
        self.url, self.size, self.get_range, self.at, self.have, self.read_bytes = url, size, get_range, 0, {}, 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def seek(self, to: int, whence: int = 0) -> int:
        self.at = to if whence == 0 else self.at + to if whence == 1 else self.size + to
        return self.at

    def tell(self) -> int:
        return self.at

    def readinto(self, buf) -> int:
        n = min(len(buf), self.size - self.at)
        if n <= 0:
            return 0
        a, z = self.at // self.BLOCK, (self.at + n - 1) // self.BLOCK
        need = [i for i in range(a, z + 1) if i not in self.have]
        if need:
            lo, hi = need[0], need[-1]
            blob = self.get_range(self.url, f"bytes={lo * self.BLOCK}-{min(self.size, (hi + 1) * self.BLOCK) - 1}")
            if len(blob) != min(self.size, (hi + 1) * self.BLOCK) - lo * self.BLOCK:
                raise OSError("a piece of a satellite file came back the wrong length")
            self.read_bytes += len(blob)
            for i in range(lo, hi + 1):
                self.have[i] = blob[(i - lo) * self.BLOCK:(i - lo + 1) * self.BLOCK]
        whole = b"".join(self.have[i] for i in range(a, z + 1))
        off = self.at - a * self.BLOCK
        buf[:n] = whole[off:off + n]
        self.at += n
        return n


def scans(sat: dict, product: str, band: str, since: dt.datetime, until: dt.datetime, get) -> dict[str, tuple[str, int]]:
    """{scan start as written in the name: (key, size)}, oldest first."""
    out, hour = {}, since.replace(minute=0, second=0, microsecond=0)
    while hour <= until:
        head = f"ABI-L2-{product}/{hour:%Y/%j/%H}/OR_ABI-L2-{product}-M6{band}"
        xml = get(f"{sat['bucket']}/?list-type=2&prefix={head}").decode()
        for key, size in re.findall(r"<Key>([^<]+)</Key>.*?<Size>(\d+)</Size>", xml, re.S):
            m = re.search(r"_s(\d{13})", key)
            if m and since <= started(m.group(1)) <= until:
                out[m.group(1)] = (key, int(size))
        hour += dt.timedelta(hours=1)
    return dict(sorted(out.items()))


def started(s: str) -> dt.datetime:
    return dt.datetime.strptime(s[:13], "%Y%j%H%M%S").replace(tzinfo=UTC)


class Piece:
    """The pixels of one field round the place, and how to find a pixel from the satellite's scan angles."""

    def __init__(self, url: str, size: int, name: str, box: tuple[float, float, float, float], get_range):
        import h5py
        raw = Remote(url, size, get_range)
        with h5py.File(io.BufferedReader(raw, Remote.BLOCK), "r") as f:
            d, x, y = f[name], f["x"], f["y"]
            one = lambda v, k, other: float(np.ravel(v.attrs[k])[0]) if k in v.attrs else other
            self.lon0 = one(f["goes_imager_projection"], "longitude_of_projection_origin", -75.0)
            self.sx, self.ox, self.sy, self.oy = (one(v, k, 0.0) for v in (x, y) for k in ("scale_factor", "add_offset"))
            i = sorted(round((v - self.ox) / self.sx) for v in box[:2])
            j = sorted(round((v - self.oy) / self.sy) for v in box[2:])
            self.i0, i1 = max(0, i[0] - 2), min(d.shape[1], i[1] + 3)
            self.j0, j1 = max(0, j[0] - 2), min(d.shape[0], j[1] + 3)
            if self.i0 >= i1 or self.j0 >= j1:
                raise Unseen("The satellite's 5-minute picture doesn't reach this place.")
            got = d[self.j0:j1, self.i0:i1]
            if np.ravel(d.attrs.get("_Unsigned", [b""]))[0] in (b"true", "true"):
                got = got.view(got.dtype.str.replace("i", "u"))
            empty = got == np.ravel(d.attrs["_FillValue"])[0] if "_FillValue" in d.attrs else np.zeros(got.shape, bool)
            self.v = np.where(empty, np.nan, got * one(d, "scale_factor", 1.0) + one(d, "add_offset", 0.0)).astype("f4")
        self.read_bytes = raw.read_bytes

    def at(self, x: np.ndarray, y: np.ndarray, v: np.ndarray | None = None) -> np.ndarray:
        """The value of the pixel each pair of angles falls in; NaN outside the piece."""
        v = self.v if v is None else v
        i, j = np.rint((x - self.ox) / self.sx).astype(int) - self.i0, np.rint((y - self.oy) / self.sy).astype(int) - self.j0
        ok = (i >= 0) & (j >= 0) & (i < v.shape[1]) & (j < v.shape[0])
        return np.where(ok, v[np.clip(j, 0, v.shape[0] - 1), np.clip(i, 0, v.shape[1] - 1)], np.nan)


def bounds(lat: float, lon: float, half_km: float, lon0: float, high: float) -> tuple[float, float, float, float]:
    """The scan angles that hold every cloud up to `high` over the square, seen slantwise."""
    la, lo = ground(lat, lon, half_km, half_km / 8)
    x, y = zip(*(angles(la, lo, h, lon0) for h in (0.0, high)))
    return min(map(np.min, x)), max(map(np.max, x)), min(map(np.min, y)), max(map(np.max, y))


# clouds put where they are ------------------------------------------------------------------------------------------
def fill(v: np.ndarray, want: np.ndarray, steps: int) -> np.ndarray:
    """Values for the wanted pixels that have none, from their nearest neighbours, at most `steps` pixels away."""
    out = v.copy()
    for _ in range(steps):
        gap = want & np.isnan(out)
        if not gap.any():
            break
        p = np.pad(out, 1, constant_values=np.nan)
        near = np.stack([p[1 + a:p.shape[0] - 1 + a, 1 + b:p.shape[1] - 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b])
        n = np.isfinite(near).sum(0)
        mean = np.where(n > 0, np.nansum(near, 0) / np.maximum(n, 1), np.nan)
        out = np.where(gap, mean, out)
    return out


def lift(la: np.ndarray, lo: np.ndarray, top: Piece, tops: np.ndarray, high: float, step: float = 250.0) -> np.ndarray:
    """The cloud top over each ground cell, metres; NaN where the sky is clear. The line from the satellite is followed
    down over each cell: the first height at which the pixel seen there has its top is the cloud. Where the line meets only
    the side or the back of a taller cloud nearer the satellite, the cell is hidden from it: it is cloudy only when most of
    its neighbours are, never by the hiding cloud alone (that would smear every high cloud some 10 km poleward)."""
    out, hid = np.full(la.shape, np.nan), np.zeros(la.shape, bool)
    for h in np.arange(high, 0, -step):
        left = np.isnan(out)
        if not left.any():
            break
        x, y = angles(la[left], lo[left], h, top.lon0)
        t = top.at(x, y, tops)
        cur, was = out[left], hid[left]
        hit = np.abs(t - h) <= step * 0.75
        cur[hit] = t[hit]
        out[left], hid[left] = cur, was | (t > h + step * 0.75)
    for _ in range(12):
        gap = np.isnan(out) & hid
        p = np.pad(out, 1, constant_values=np.nan)
        near = np.stack([p[1 + a:p.shape[0] - 1 + a, 1 + b:p.shape[1] - 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b])
        n = np.isfinite(near).sum(0)
        out = np.where(gap & (n >= 4), np.nansum(near, 0) / np.maximum(n, 1), out)
    return out


def ready(p: dict[str, Piece], cfg: dict) -> dict[str, Piece]:
    """Once a scan: every cloudy pixel gets a height and a thickness, from its neighbours where the file has none."""
    cloudy = p["mask"].v >= 0.5
    tops = np.where(cloudy, fill(np.where(cloudy, p["top"].v, np.nan), cloudy, cfg["fill_px"]), np.nan)
    guess = float(np.nanmedian(tops)) if np.isfinite(tops).any() else 1000.0
    p["top"].v = np.where(cloudy & np.isnan(tops), guess, tops)
    p["thick"].v = fill(p["thick"].v, cloudy, 3)
    return p


def clouds(p: dict[str, Piece], la: np.ndarray, lo: np.ndarray, cfg: dict) -> dict[str, np.ndarray]:
    """On ground cells: top (m, NaN clear), thick (optical depth), kind (0 clear, 1 water, 2 ice), seen (False: no look).
    `p` has been through `ready`; its four fields share one grid of pixels."""
    high = float(cfg["top_max_m"])
    top = lift(la, lo, p["top"], p["top"].v, high)
    x, y = angles(la, lo, np.nan_to_num(top), p["mask"].lon0)
    thick = p["thick"].at(x, y)
    ph = p["phase"].at(x, y)
    kind = np.where(np.isnan(top), CLEAR, np.where(np.isfinite(ph) & (ph >= 0.5), np.where(ph >= 3.5, ICE, WATER), np.where(np.nan_to_num(top) > 6000, ICE, WATER)))
    return {"top": top, "thick": np.where(np.isnan(top), 0.0, np.clip(np.nan_to_num(thick, nan=1.0), 0.05, THICK_MAX)), "kind": kind.astype(np.uint8),
            "seen": np.isfinite(p["mask"].at(x, y))}


def whole(sat: dict, at: dt.datetime, cfg: dict, get) -> tuple[list[str], dict]:
    """The recent scans that have every cloud product, oldest first, and where each file is."""
    since = at - dt.timedelta(minutes=cfg["look_back_min"])
    lists = {k: scans(sat, prod, "", since, at, get) for k, (prod, _) in PRODUCTS.items()}
    return [s for s in lists["top"] if all(s in v for v in lists.values())], lists


def newest(lat: float, lon: float, at: dt.datetime, cfg: dict, get) -> str | None:
    """The name of the newest whole scan, from the file lists alone."""
    got = whole(satellite(lat, lon, cfg), at, cfg, get)[0]
    return got[-1] if got else None


def look(lat: float, lon: float, at: dt.datetime, cfg: dict, get, get_range, photo: bool = True, scan: str | None = None) -> dict:
    """The newest scan with every cloud product by `at` (or the one named), as cells round the place. Raises Unseen."""
    sat = satellite(lat, lon, cfg)
    since = at - dt.timedelta(minutes=cfg["look_back_min"])
    done, lists = whole(sat, at, cfg, get)
    s = scan if scan in done else done[-1] if done and scan is None else None
    if s is None:
        raise LookupError(f"no complete satellite scan in the last {cfg['look_back_min']} minutes")
    g, high = cfg["grids"], float(cfg["top_max_m"])
    lon0 = sat["lon0"]
    box = bounds(lat, lon, g["far"]["half_km"], lon0, high)
    want = {k: (f"{sat['bucket']}/{lists[k][s][0]}", lists[k][s][1], v) for k, (_, v) in PRODUCTS.items()}
    small = bounds(lat, lon, cfg["photo"]["half_km"], lon0, high)
    if photo:
        reds = scans(sat, PHOTO[0], PHOTO[2], since, at, get)
        if s in reds:
            want["photo"] = (f"{sat['bucket']}/{reds[s][0]}", reds[s][1], PHOTO[1])
    with ThreadPoolExecutor(3) as pool:
        p = dict(zip(want, pool.map(lambda k: Piece(*want[k], small if k == "photo" else box, get_range), want)))
    out = {"sat": sat["name"], "at": started(s), "scan": s, "zenith": round(zenith(lat, lon, sat["lon"]), 1), "read_bytes": sum(q.read_bytes for q in p.values())}
    ready(p, cfg)
    for name in ("near", "far"):
        out[name] = clouds(p, *ground(lat, lon, g[name]["half_km"], g[name]["cell_km"]), cfg)
    if "photo" in p:
        c = cfg["photo"]
        la, lo = ground(lat, lon, c["half_km"], c["cell_km"])
        n, m = round(c["half_km"] / g["near"]["cell_km"]), la.shape[0]
        k = np.clip(np.rint((np.arange(m) - (m - 1) / 2) * c["cell_km"] / g["near"]["cell_km"]).astype(int) + n, 0, 2 * n)
        t = np.nan_to_num(out["near"]["top"])[np.ix_(k, k)]
        out["photo"] = p["photo"].at(*angles(la, lo, t, p["photo"].lon0))
    return out


# for the page -------------------------------------------------------------------------------------------------------
def pack(layers: dict[str, np.ndarray]) -> dict:
    """uint8 layers, one after another, gzipped: {n: {name: [rows, columns]}, gz: base64}, in that order."""
    raw = b"".join(np.ascontiguousarray(a, np.uint8).tobytes() for a in layers.values())
    return {"n": {k: list(a.shape) for k, a in layers.items()}, "gz": base64.b64encode(gzip.compress(raw, 6, mtime=0)).decode()}


def unpack(d: dict) -> dict[str, np.ndarray]:
    raw, out, at = gzip.decompress(base64.b64decode(d["gz"])), {}, 0
    for k, (r, c) in d["n"].items():
        out[k] = np.frombuffer(raw, np.uint8, r * c, at).reshape(r, c)
        at += r * c
    return out


def top_byte(m: np.ndarray, cfg: dict) -> np.ndarray:
    """0 is clear; 1 to 255 is up to `top_max_m`."""
    return np.where(np.isnan(m), 0, np.clip(np.rint(np.nan_to_num(m) / cfg["top_max_m"] * 255), 1, 255)).astype(np.uint8)


def thick_byte(t: np.ndarray) -> np.ndarray:
    """Optical depth on a log scale: thin cloud needs the finer steps."""
    return np.rint(255 * np.log1p(np.clip(t, 0, THICK_MAX)) / math.log1p(THICK_MAX)).astype(np.uint8)


def over(c: dict[str, np.ndarray], cell_km: float, km: float) -> dict:
    """What is overhead: the share of cells within `km` with cloud, and of those the middle top and thickness."""
    n = (c["top"].shape[0] - 1) // 2
    y, x = np.mgrid[-n:n + 1, -n:n + 1] * cell_km
    near = (np.hypot(y, x) <= km) & c["seen"]
    if not near.any():
        return {"cover": None}
    on = near & np.isfinite(c["top"])
    out = {"cover": round(float(on.sum() / near.sum()), 2)}
    if on.any():
        out |= {"top_m": round(float(np.median(c["top"][on]))), "thick": round(float(np.median(c["thick"][on])), 2),
                "ice": bool((c["kind"][on] == ICE).mean() > 0.5)}
    return out


def _http(url: str) -> bytes:
    from bb.minute.radar import http_get
    return http_get(url)


def main(argv: list[str] | None = None) -> int:
    import yaml
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--at")
    a = ap.parse_args(argv)
    cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "minute.yaml").read_text())["sky"]
    from bb.minute.service import _get_range
    at = dt.datetime.fromisoformat(a.at.replace("Z", "+00:00")) if a.at else dt.datetime.now(UTC)
    r = look(a.lat, a.lon, at, cfg, _http, _get_range)
    print(json.dumps({"sat": r["sat"], "at": r["at"].isoformat(), "zenith": r["zenith"], "read_mb": round(r["read_bytes"] / 1e6, 1),
                      "over": over(r["near"], cfg["grids"]["near"]["cell_km"], cfg["over"]["km"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
