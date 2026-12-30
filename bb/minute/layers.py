"""What the radar map can show beyond rain: rotation, hail, how tall the storms are, lightning, the clouds from space, what the model said
the radar would show, what airports under it report, and what the local Weather Service office wrote about it. Everything is laid on the radar map's own cells (bb/minute/radarpic.py), one byte a cell.

    look(place, c, get, get_range, scans, at) -> the document the page asks for with `form: "layers"`

NOAA's files are national and large once unpacked (the rotation one is 14,000 by 7,000), and the server is small. So `window` reads a file a
row at a time and keeps only the rows and columns under the map.
A layer that fails is left out and named in `missing`; the others stand.
"""

from __future__ import annotations

import base64
import datetime as dt
import gzip
import json
import re
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from bb.minute import radar as R
from bb.minute import radarpic as Q
from bb.minute.words import MI_KM

UTC = dt.timezone.utc
METARS = "https://aviationweather.gov/api/data/metar?format=json&bbox={s:.2f},{w:.2f},{n:.2f},{e:.2f}"
NWS = "https://api.weather.gov"


# one national file, a row at a time -----------------------------------------------------------------------------------
def sections(b: bytes) -> dict[int, bytes]:
    if b[:4] != b"GRIB" or b[7] != 2:
        raise ValueError("not a GRIB2 file")
    at, out = 16, {}
    while b[at:at + 4] != b"7777":
        n, s = struct.unpack(">IB", b[at:at + 5])
        if n < 5 or at + n > len(b):
            raise ValueError("a broken GRIB2 file")
        out[s] = b[at:at + n]
        at += n
    return out


def signed(x: int) -> int:
    return -(x & 0x7FFF) if x & 0x8000 else x


def undo(kind: int, row: np.ndarray, up: np.ndarray, bpp: int) -> np.ndarray:
    """One PNG row as it was before the filter (`row`: the filtered bytes, `up`: the row above, whole)."""
    if kind == 0:
        return row.copy()
    if kind == 1:
        return row.reshape(-1, bpp).cumsum(0, dtype="u1").reshape(-1)
    if kind == 2:
        return row + up
    if kind not in (3, 4):
        raise ValueError("not a PNG row")
    # the last two need the byte just made to the left. Where nothing changes the row is copied from above, so only the stretches that do are walked
    left_up = np.concatenate([np.zeros(bpp, "u1"), up[:-bpp]])
    if kind == 4:
        busy = np.flatnonzero((row != 0) | (up != left_up)).tolist()
    else:
        busy = np.flatnonzero((row != 0) | (up != left_up) | (up != 0)).tolist()
    out, r, u, c, n = bytearray(up.tobytes()), row.tobytes(), up.tobytes(), left_up.tobytes(), len(row)
    k, i = 0, 0
    while k < len(busy):
        i = max(i, busy[k])
        while i < n:
            a, b = out[i - bpp] if i >= bpp else 0, u[i]
            if kind == 3:
                v = (r[i] + ((a + b) >> 1)) & 255
            else:
                q = c[i]
                pa, pb, pc = abs(b - q), abs(a - q), abs(a + b - 2 * q)
                v = (r[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else q)) & 255
            out[i] = v
            i += 1
            if v == b and i % bpp == 0 and out[i - bpp:i] == u[i - bpp:i]:
                break                                    # back to what stands above: nothing to do until the next change
        while k < len(busy) and busy[k] < i:
            k += 1
    return np.frombuffer(bytes(out), "u1")


def window(blob: bytes, lat: float, lon: float, c: dict) -> tuple[np.ndarray, int]:
    """(the values under a place's map, NaN off the file's edge; how many of its rows make one cell)."""
    s = sections(gzip.decompress(blob))
    g, five, png = s[3], s[5], s[7][5:]
    ni, nj = struct.unpack(">II", g[30:38])
    la, lo = struct.unpack(">II", g[46:54])
    step = struct.unpack(">I", g[63:67])[0] / 1e6
    if struct.unpack(">H", five[9:11])[0] != 41 or abs(la / 1e6 + step / 2 - 55) > 1e-3 or abs(lo / 1e6 - 360 - step / 2 + 130) > 1e-3 or g[71] != 0:
        raise ValueError("NOAA's grid or packing changed")
    ref, (e, d) = struct.unpack(">f", five[11:15])[0], (signed(x) for x in struct.unpack(">HH", five[15:19]))
    w, h, depth, color = struct.unpack(">IIBB", png[16:26])
    bpp = depth // 8 * (3 if color == 2 else 1)
    if (w, h) != (ni, nj) or depth not in (8, 16) or color not in (0, 2) or png[28]:
        raise ValueError("a picture of an unknown kind")
    per = round(R.STEP * c["every"] / step)
    j, i, rows, cols = Q.corner(lat, lon, c)
    j, i, rows, cols = j * per, i * per, rows * per, cols * per
    x0, x1 = max(0, i), min(ni, i + cols)
    out = np.full((rows, cols), np.nan, "f4")
    if x0 >= x1 or j >= nj or j + rows <= 0:
        return out, per
    wide, need, z, at, n = ni * bpp + 1, x1 * bpp, zlib.decompressobj(), 8, 0
    up, left = np.zeros(need, "u1"), b""
    while at < len(png) and n < min(nj, j + rows):
        size, name = struct.unpack(">I4s", png[at:at + 8])
        part = png[at + 8:at + 8 + size] if name == b"IDAT" else b""
        at += size + 12
        while part:
            left += z.decompress(part, 1 << 20)
            part = z.unconsumed_tail
            k = 0
            while len(left) - k >= wide and n < min(nj, j + rows):
                up = undo(left[k], np.frombuffer(left, "u1", need, k + 1), up, bpp)
                if n >= j:
                    v = np.zeros(x1 - x0, "u4")
                    for b in range(bpp):
                        v = v << 8 | up[x0 * bpp + b:need:bpp]
                    out[n - j, x0 - i:x1 - i] = (ref + v * 2.0 ** e) / 10.0 ** d
                n, k = n + 1, k + wide
            left = left[k:]
    if n < min(nj, j + rows):
        raise ValueError("a picture cut short")
    return out, per


def cells(a: np.ndarray, per: int) -> np.ndarray:
    """The largest value in each of the map's cells."""
    return Q.coarse(np.where(np.isnan(a), -1e9, a), per)


# the model's radar -----------------------------------------------------------------------------------------------------
def model_cells(lat: float, lon: float, c: dict) -> np.ndarray:
    """For each cell, the point of the HRRR's grid (Lambert, 3 km) it lies nearest to; -1 outside it."""
    e = Q.edges(lat, lon, c)
    la = np.radians(e["north"] - (np.arange(e["ny"]) + 0.5) * e["cell"])[:, None]
    lo = e["west"] + (np.arange(e["nx"]) + 0.5)[None, :] * e["cell"]
    k, re = np.sin(np.radians(38.5)), 6371229.0
    f = np.cos(np.radians(38.5)) * np.tan(np.pi / 4 + np.radians(38.5) / 2) ** k / k
    rho = lambda p: re * f / np.tan(np.pi / 4 + p / 2) ** k
    r0, a0 = rho(np.radians(21.138123)), k * np.radians(-122.719528 + 97.5)
    a = k * np.radians(lo + 97.5)
    x, y = rho(la) * np.sin(a) - r0 * np.sin(a0), r0 * np.cos(a0) - rho(la) * np.cos(a)
    i, j = np.rint(x / 3000).astype(int), np.rint(y / 3000).astype(int)
    return np.where((i >= 0) & (j >= 0) & (i < 1799) & (j < 1059), j * 1799 + i, -1)


def wanted(idx: str, minutes: list[int]) -> dict[tuple[int, str], tuple[int, int | None]]:
    """{(minutes ahead, "echo" or "snow"): byte range} in one of the HRRR's 15-minute files."""
    rows = [q.split(":") for q in idx.splitlines() if q.count(":") >= 5]
    out = {}
    for n, r in enumerate(rows):
        what = {("REFD", "1000 m above ground"): "echo", ("CSNOW", "surface"): "snow"}.get((r[3], r[4]))
        t = r[5].split()
        if what and len(t) == 3 and t[0].isdigit() and t[2] == "fcst":
            m = int(t[0]) * (60 if t[1].startswith("hour") else 1)
            if m in minutes:
                out[(m, what)] = (int(r[1]), int(rows[n + 1][1]) - 1 if n + 1 < len(rows) else None)
    return out


def model(place: dict, at: dt.datetime, c: dict, ready_min: int, get_range) -> dict:
    """The newest run's own radar at its 15-minute step nearest the scan, and `ahead_min` later: {run, at: [...], maps: [...]}."""
    import eccodes
    q = c["layers"]["model"]
    run = (dt.datetime.now(UTC) if at is None else at) - dt.timedelta(minutes=ready_min)
    run = run.replace(minute=0, second=0, microsecond=0)
    first = 15 * round((at - run).total_seconds() / 900)
    minutes = [first + m for m in (0, *q["ahead_min"])]
    pts = model_cells(place["lat"], place["lon"], c)

    def field(u: str, span: tuple[int, int | None]) -> np.ndarray:
        g = eccodes.codes_new_from_message(get_range(u, f"bytes={span[0]}-{'' if span[1] is None else span[1]}"))
        try:
            v = eccodes.codes_get_values(g)
        finally:
            eccodes.codes_release(g)
        if v.size != 1799 * 1059:
            raise ValueError("the HRRR's grid changed")
        return np.where(pts >= 0, v[np.maximum(pts, 0)], np.nan).astype("f4")
    maps = []
    for m in minutes:
        u = f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsubhf{max(1, -(-m // 60)):02d}.grib2"
        w = wanted(get_range(u + ".idx", None).decode(), [m])
        z = field(u, w[(m, "echo")])
        snow = field(u, w[(m, "snow")]) > 0.5 if (m, "snow") in w else np.zeros(z.shape, bool)
        step = 1 + np.digitize(np.nan_to_num(z, nan=-99.0), c["steps"]).astype("u1")
        maps.append(np.where(np.isnan(z), Q.UNSEEN, np.where(z >= q["least_dbz"], 2 * step + snow, 0)).astype("u1"))
    return {"run": run, "at": [run + dt.timedelta(minutes=m) for m in minutes], "maps": maps}


def soften(m: np.ndarray, n: int) -> np.ndarray:
    k = np.ones(n) / n
    for ax in (0, 1):
        m = np.apply_along_axis(np.convolve, ax, m, k, "same")
    return m


def against(real: np.ndarray, said: np.ndarray, km: tuple[float, float], q: dict) -> dict:
    """Is the model's rain where the real rain is? {real_pct, said_pct, east_km, south_km (how far the model's lies from the real one; absent
    when no shift makes the two alike)}."""
    ok = (real != Q.UNSEEN) & (said != Q.UNSEEN)
    a, b = [np.where(ok & (x > 1), np.minimum(x >> 1, 7), 0).astype("f4") for x in (real, said)]
    out = {"real_pct": round(100 * float((a > 0).sum() / max(1, ok.sum()))), "said_pct": round(100 * float((b > 0).sum() / max(1, ok.sum())))}
    if min(out["real_pct"], out["said_pct"]) < q["least_pct"]:
        return out
    every = q["every"]
    a, b = (soften(x, 2 * every + 1)[::every, ::every] for x in (a, b))
    ny, nx = (round(q["most_km"] / k / every) for k in km)
    best = None
    for dy in range(-ny, ny + 1):
        for dx in range(-nx, nx + 1):
            p = a[max(0, -dy):a.shape[0] - max(0, dy), max(0, -dx):a.shape[1] - max(0, dx)]
            s = b[max(0, dy):b.shape[0] - max(0, -dy), max(0, dx):b.shape[1] - max(0, -dx)]
            p, s = p - p.mean(), s - s.mean()
            r = float((p * s).sum() / np.sqrt((p * p).sum() * (s * s).sum() + 1e-9))
            if best is None or r > best[0] + 1e-6:
                best = (r, dx, dy)
            if dx == dy == 0:
                here = r
    r, dx, dy = best
    out |= {"alike": round(here, 2), "alike_moved": round(r, 2)}
    if r >= q["least_alike"] and abs(dx) < nx and abs(dy) < ny:
        e, s = dx * every * km[1], dy * every * km[0]
        out |= {"east_km": round(e if r - here >= q["better"] else 0), "south_km": round(s if r - here >= q["better"] else 0)}
    return out


def verdict(d: dict, run: str, q: dict) -> str:
    """Code's own sentence about it."""
    from bb.minute.radarmarks import miles, toward
    a, b = d["real_pct"], d["said_pct"]
    if max(a, b) < q["least_pct"]:
        return f"The {run} model run had next to nothing here now, and that is right."
    if a < q["least_pct"]:
        return f"The {run} model run had rain or snow over {b}% of this map by now. Next to nothing is falling."
    if b < q["least_pct"]:
        return f"The {run} model run had next to nothing here by now. Something is falling over {a}% of the map."
    size = f" It covers {b}% of the map in the model and {a}% on the radar." if abs(a - b) >= max(6, 0.3 * a) else ""
    if "east_km" not in d:
        return f"The {run} model run doesn't match the radar: what falls has another shape or another place.{size}"
    far = float(np.hypot(d["east_km"], d["south_km"]))
    if far < 8 * MI_KM:
        return f"The {run} model run has it in about the right place.{size}"
    return f"The {run} model run has it about {miles(far)} too far {toward(d['east_km'], -d['south_km'])}.{size}"


# all of it together ----------------------------------------------------------------------------------------------------
def newest(product: str, at: dt.datetime, get, look_back: int = 12) -> tuple[dt.datetime, bytes]:
    got = R.listing(product, at - dt.timedelta(minutes=look_back), at, get)
    if not got:
        raise LookupError(f"no {product} in the last {look_back} minutes")
    t, key = list(got.items())[-1]
    return t, get(f"{R.BUCKET}/{key}")


def clouds(place: dict, at: dt.datetime, c: dict, sky: dict, get, get_range) -> tuple[dt.datetime, np.ndarray]:
    """How cold the tops of the clouds are, kelvin, from the satellite's 5-minute picture."""
    from bb.minute import sky as K
    e = Q.edges(place["lat"], place["lon"], c)
    la = np.broadcast_to((e["north"] - (np.arange(e["ny"]) + 0.5) * e["cell"])[:, None], (e["ny"], e["nx"]))
    lo = np.broadcast_to((e["west"] + (np.arange(e["nx"]) + 0.5) * e["cell"])[None, :], (e["ny"], e["nx"]))
    sat = K.satellite(place["lat"], place["lon"], sky)
    got = K.scans(sat, "CMIPC", "C13", at - dt.timedelta(minutes=25), at, get)
    if not got:
        raise LookupError("no satellite picture in the last 25 minutes")
    s, (key, size) = list(got.items())[-1]
    # a storm's top is seen some way north of the storm: the line of sight is followed to a height typical of tall cloud
    x, y = K.angles(la, lo, c["layers"]["clouds_m"], sat["lon0"])
    p = K.Piece(f"{sat['bucket']}/{key}", size, "CMI", (float(x.min()), float(x.max()), float(y.min()), float(y.max())), get_range)
    return K.started(s), p.at(x, y)


def pack(a: np.ndarray) -> str:
    return base64.b64encode(gzip.compress(a.astype("u1").tobytes(), 6, mtime=0)).decode()


# what stands under the radar: the airports, and what the local forecasters wrote ---------------------------------------
def ground(place: dict, c: dict, at: dt.datetime, get) -> list[dict]:
    """What airports on the map reported falling, and how warm it was: radar looks at the air above, they stand on the ground.
    `x`, `y` in the map's cells. A station whose rain sensor is out is left out: silence from it isn't dry weather."""
    e, q = Q.edges(place["lat"], place["lon"], c), c["layers"]["ground"]
    url = METARS.format(s=e["north"] - e["ny"] * e["cell"], n=e["north"], w=e["west"], e=e["west"] + e["nx"] * e["cell"])
    if abs((dt.datetime.now(UTC) - at).total_seconds()) > 3600:
        url += f"&date={at:%Y%m%d_%H%M}"
    out: dict[str, dict] = {}
    for m in json.loads(get(url).decode() or "[]"):
        when = dt.datetime.fromtimestamp(m["obsTime"], UTC)
        x, y = (m["lon"] - e["west"]) / e["cell"], (e["north"] - m["lat"]) / e["cell"]
        if not (0 <= x < e["nx"] and 0 <= y < e["ny"]) or not -10 <= (at - when).total_seconds() / 60 <= q["max_age_min"] or "PWINO" in str(m.get("rawOb")):
            continue
        name = re.sub(r"\s+(Intl|Rgnl|Muni|Arpt|Airport|Fld|Exec|Cnty|Regional|Municipal).*$", "", str(m.get("name") or m["icaoId"]).split(",")[0].split("/")[0].strip())
        if m["icaoId"] not in out or when > out[m["icaoId"]]["t"]:
            out[m["icaoId"]] = {"t": when, "name": name[:40], "at": f"{when:%Y-%m-%dT%H:%M:%SZ}", "x": round(x, 1), "y": round(y, 1), "wx": str(m.get("wxString") or "")[:30], "t_c": m.get("temp")}
    hx, hy = (place["lon"] - e["west"]) / e["cell"], (e["north"] - place["lat"]) / e["cell"]
    near = sorted(out.values(), key=lambda a: np.hypot(a["x"] - hx, a["y"] - hy))[:q["most"]]
    return [{k: v for k, v in a.items() if k != "t"} for a in near]


def talk(place: dict, c: dict, at: dt.datetime, get) -> dict | None:
    """The newest discussion by the Weather Service office for the place: why the weather is doing this, in forecasters' own words."""
    q = c["layers"]["talk"]
    office = json.loads(get(f"{NWS}/points/{place['lat']:.4f},{place['lon']:.4f}"))["properties"]["cwa"]
    if not re.fullmatch(r"[A-Z]{3}", str(office)):
        raise ValueError("no office")
    d = json.loads(get(f"{NWS}/products/types/AFD/locations/{office}/latest"))
    when = dt.datetime.fromisoformat(d["issuanceTime"]).astimezone(UTC)
    if not -1 <= (at - when).total_seconds() / 3600 <= q["max_age_h"]:
        return None
    text = re.split(r"\n\.(?:AVIATION|MARINE|FIRE WEATHER)", str(d["productText"]))[0]
    text = re.sub(r"[ \t]+", " ", text[text.find("\n."):] if "\n." in text else text)
    return {"office": office, "at": f"{when:%Y-%m-%dT%H:%M:%SZ}", "text": re.sub(r"\s*\n\s*", " ", text).strip()[:q["chars"]]}


def look(place: dict, cfg: dict, get, get_range, scans: list[tuple[dt.datetime, np.ndarray]], fail=lambda name, e: None) -> dict:
    """`cfg`: the whole of config/minute.yaml. `scans`: the radar map's own, oldest first."""
    c, at = cfg["map"], scans[-1][0]
    q, until = c["layers"], at + dt.timedelta(minutes=4)
    from bb.minute.words import clock
    out = {"kind": "layers", "v": 1, "scan": f"{at:%Y-%m-%dT%H:%M:%SZ}", **Q.edges(place["lat"], place["lon"], c), "layers": {}, "missing": []}
    strong = np.max([a >> 1 for t, a in scans if (at - t).total_seconds() <= 2400 for a in [np.where(a == 1, 0, a)]], axis=0)
    from bb.minute.radarmarks import grow
    storm = grow(strong >= q["storm_step"], q["storm_cells"])

    def one(name: str) -> tuple[str, dt.datetime, np.ndarray]:
        s = q["show"][name]
        if name == "clouds":
            t, k = clouds(place, until, c, cfg["sky"], get, get_range)
            return name, t, np.where(np.isnan(k), 0, len(s["steps"]) - np.digitize(k, s["steps"][::-1], right=True)).astype("u1")
        t, blob = newest(s["file"], until, get)
        v = cells(*window(blob, place["lat"], place["lon"], c))
        lev = np.digitize(v, s["steps"]).astype("u1")
        return name, t, np.where(storm, lev, 0).astype("u1") if s.get("in_storms") else lev
    names = list(q["show"])
    with ThreadPoolExecutor(2) as pool:
        for name, job in [(n, pool.submit(one, n)) for n in names]:
            try:
                _, t, lev = job.result()
                out["layers"][name] = {"at": f"{t:%Y-%m-%dT%H:%M:%SZ}", "steps": q["show"][name]["steps"], "top": int(lev.max()), "gz": pack(lev)}
            except Exception as e:  # noqa: BLE001 (one source down must not take the others along)
                fail(name, e)
                out["missing"].append(name)
    try:
        m = model(place, at, c, cfg["hrrr"]["ready_min"], get_range)
        near = min(scans, key=lambda s: abs(s[0] - m["at"][0]))
        km = (out["cell"] * R.KM_PER_DEG, out["cell"] * R.KM_PER_DEG * float(np.cos(np.radians(place["lat"]))))
        d = against(near[1], m["maps"][0], km, q["model"]) if abs((near[0] - m["at"][0]).total_seconds()) <= 600 else None
        out["model"] = {"run": f"{m['run']:%Y-%m-%dT%H:%M:%SZ}", "at": [f"{t:%Y-%m-%dT%H:%M:%SZ}" for t in m["at"]], "gz": pack(np.stack(m["maps"])),
                        **({"fit": d, "fact": verdict(d, clock(m["run"], place["tz"]), q["model"])} if d else {})}
    except Exception as e:  # noqa: BLE001
        fail("model", e)
        out["missing"].append("model")
    for name, job in (("ground", ground), ("talk", talk)):
        try:
            got = job(place, c, at, get)
            if got:
                out[name] = got
        except Exception as e:  # noqa: BLE001
            fail(name, e)
            out["missing"].append(name)
    return out
