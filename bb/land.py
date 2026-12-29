"""The real ground under any place on Earth, for the Long Sky pictures: a small file of heights the page turns into 3D.

    python -m bb.land --lat 42.36 --lon -71.06 --out land.json

Heights come from the free world elevation tiles (Terrain Tiles on AWS, terrarium encoding; zoom and sizes in
config/longsky.yaml). Two squares: `near` for the floating island and `wide` for the landscape, which looks from the
place toward its best view (`face`, degrees from north: a skyline, sea in the distance, relief, nothing tall in the way).
A height is one byte on a square-root scale, so low hills keep their shape; 0 is open water. The land never changes,
so a place is baked once. It is a drawing: no number on the page is read off it.
"""

from __future__ import annotations

import argparse
import base64
import functools
import json
import math
import re
import struct
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from bb import config

KM_PER_DEG = 111.2
WORLD = Path(__file__).resolve().parent.parent / "data" / "world" / "cities.npz"   # skylines and town areas; data/world/README.md


def settings() -> dict:
    return config.load("longsky")["land"]


def doc_id(lat: float, lon: float) -> str:
    """One document a place, named by its position to a hundredth of a degree: land-4236n7106w."""
    ns, ew = "n" if lat >= 0 else "s", "e" if lon >= 0 else "w"
    n = lambda v: math.floor(abs(v) * 100 + 0.5)      # rounds a half up, as the page does (round() would not)
    return f"land-{n(lat):04d}{ns}{n(lon):04d}{ew}"


def read_png(data: bytes) -> np.ndarray:
    """An 8-bit RGB or RGBA PNG as (height, width, 3); standard library and numpy only."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    at, body, w, h, ch = 8, b"", 0, 0, 0
    while at < len(data):
        n, kind = struct.unpack(">I4s", data[at:at + 8])
        part = data[at + 8:at + 8 + n]
        if kind == b"IHDR":
            w, h, depth, color, _, _, lace = struct.unpack(">IIBBBBB", part)
            ch = {2: 3, 6: 4}.get(color, 0)
            if depth != 8 or not ch or lace:
                raise ValueError("only plain 8-bit RGB PNGs")
        elif kind == b"IDAT":
            body += part
        at += 12 + n
    raw, out, row = zlib.decompress(body), np.zeros((h, w * ch), np.uint8), w * ch
    up = np.zeros(row, np.uint8)
    for y in range(h):
        f, line = raw[y * (row + 1)], np.frombuffer(raw, np.uint8, row, y * (row + 1) + 1)
        if f == 1:
            line = np.cumsum(line.reshape(w, ch), axis=0, dtype=np.uint8).ravel()
        elif f == 2:
            line = line + up
        elif f in (3, 4):
            x, a, b = line.tolist(), [0] * ch, up.tolist()
            c, cur = [0] * ch, []
            for i in range(row):
                left = cur[i - ch] if i >= ch else a[i]
                if f == 3:
                    p = (left + b[i]) >> 1
                else:
                    ul = b[i - ch] if i >= ch else c[i]
                    pa, pb, pc = abs(b[i] - ul), abs(left - ul), abs(left + b[i] - 2 * ul)
                    p = left if pa <= pb and pa <= pc else b[i] if pb <= pc else ul
                cur.append((x[i] + p) & 255)
            line = np.array(cur, np.uint8)
        out[y] = up = line
    return out.reshape(h, w, ch)[..., :3]


def _tile_xy(lat, lon, z: int):
    n = 2 ** z
    return (np.asarray(lon) + 180) / 360 * n, (1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2 * n


def heights(lat: float, lon: float, km: float, cells: int, zoom: int, get, url: str) -> np.ndarray:
    """Heights (m) on a square `km` wide centered on a point, north up, row 0 in the north."""
    half = km / 2 / KM_PER_DEG
    zoom -= int(math.log2(1 / max(0.05, math.cos(math.radians(lat)))))      # tiles cover less ground toward the poles
    lats = np.clip(np.linspace(lat + half, lat - half, cells), -85, 85)
    lons = lon + np.linspace(-half, half, cells) / max(0.05, math.cos(math.radians(lat)))
    x, y = _tile_xy(lats[0], lons, zoom)[0], _tile_xy(lats, lon, zoom)[1]
    n, x0, y0 = 2 ** zoom, math.floor(x.min()), max(0, math.floor(y.min()))
    xs, ys = range(x0, math.floor(x.max()) + 1), range(y0, min(n - 1, math.floor(y.max())) + 1)

    def one(at):
        a = read_png(get(url.format(z=zoom, x=at[1] % n, y=at[0]))).astype(np.float32)      # % n: across the date line
        return a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768

    with ThreadPoolExecutor(6) as pool:
        parts = list(pool.map(one, [(j, i) for j in ys for i in xs]))
    big = np.vstack([np.hstack(parts[k * len(xs):(k + 1) * len(xs)]) for k in range(len(ys))])
    px = np.clip((x - x0) * 256 - 0.5, 0, big.shape[1] - 1.001)
    py = np.clip((y - y0) * 256 - 0.5, 0, big.shape[0] - 1.001)
    i, j = px.astype(int), py.astype(int)
    u, v = px - i, (py - j)[:, None]
    top = big[j][:, i] * (1 - u) + big[j][:, i + 1] * u
    low = big[j + 1][:, i] * (1 - u) + big[j + 1][:, i + 1] * u
    return top * (1 - v) + low * v


def pack(h: np.ndarray, sea_m: float) -> dict:
    sea = h <= sea_m
    lo, hi = (float(h[~sea].min()), float(h[~sea].max())) if (~sea).any() else (0.0, 1.0)
    span = max(1.0, hi - lo)
    v = np.where(sea, 0, 1 + np.round(254 * np.sqrt(np.clip((h - lo) / span, 0, 1)))).astype(np.uint8)
    return {"lo": round(lo, 1), "span": round(span, 1), "h": base64.b64encode(v.tobytes()).decode()}


@functools.lru_cache(maxsize=1)
def world() -> tuple[np.ndarray, np.ndarray, int]:
    with np.load(WORLD) as z:
        return z["towers"].astype(float), z["lit"], int(z["top"])


def skyline(lat: float, lon: float, reach_km: float, most: int) -> np.ndarray:
    """The tallest buildings within a square around a point: rows of [east km, north km, height m, lat, lon], tallest first."""
    t = world()[0]
    east = ((t[:, 1] - lon + 180) % 360 - 180) * KM_PER_DEG * math.cos(math.radians(lat))
    north = (t[:, 0] - lat) * KM_PER_DEG
    ok = (np.abs(east) < reach_km) & (np.abs(north) < reach_km)
    near = np.column_stack([east, north, t[:, 2], t[:, 0], t[:, 1]])[ok]
    return near[np.argsort(-near[:, 2], kind="stable")][:most]


def town(lat: float, lon: float, km: float, cells: int) -> np.ndarray:
    """Which cells of a square around a point (north up) are built-up land, so the page knows where lights belong."""
    _, bits, top = world()
    k = (np.arange(cells) / (cells - 1) - 0.5) * km / KM_PER_DEG
    row = np.floor((90 - (lat - k)) * 60).astype(int) - top
    col = np.floor(((lon + k / max(0.05, math.cos(math.radians(lat))) + 180) % 360) * 60).astype(int)
    out = np.zeros((cells, cells), bool)
    ok = (row >= 0) & (row < bits.shape[0])
    out[ok] = np.unpackbits(bits[row[ok]], axis=1)[:, col].astype(bool)
    return out


def best_view(h: np.ndarray, km: float, sea_m: float, towers: np.ndarray | None = None) -> int:
    """Which way to look from the middle of a square of heights: a skyline, far water and relief are good, a wall close
    by is not."""
    n = h.shape[0]
    y, x = np.mgrid[0:n, 0:n]
    dx, dy = (x - (n - 1) / 2) * km / (n - 1), ((n - 1) / 2 - y) * km / (n - 1)
    dist, az = np.hypot(dx, dy), np.degrees(np.arctan2(dx, dy)) % 360
    here, sea = float(np.maximum(h[n // 2, n // 2], 0)), h <= sea_m
    best, face = -1e9, 0
    for a in range(0, 360, 15):
        turn = np.abs((az - a + 180) % 360 - 180)
        far, close = (turn < 28) & (dist > 6) & (dist < km / 2), (turn < 28) & (dist > 1) & (dist < 6)
        water, land = float(sea[far].mean()), h[far & ~sea]
        relief = float(np.percentile(land, 95) - np.percentile(land, 5)) if land.size > 20 else 0.0
        city = 0.0
        if towers is not None and len(towers):
            off, away = np.abs((np.degrees(np.arctan2(towers[:, 0], towers[:, 1])) - a + 180) % 360 - 180), np.hypot(towers[:, 0], towers[:, 1])
            city = min(1.0, float((towers[:, 2] * np.clip(1 - off / 24, 0, 1))[(away > 3) & (away < 22)].sum()) / 1500)
        wall = max(0.0, float(np.percentile(h[close], 95)) - here - 60)
        score = min(relief, 900) / 900 + 1.2 * min(water, 0.35) - 2.5 * max(0.0, water - 0.6) - wall / 250 + 1.5 * city
        if score > best + 1e-9:
            best, face = score, a
    return face


def bake(lat: float, lon: float, get=None, cfg: dict | None = None) -> dict:
    """The place's document for the page (collection `scenes`, id `doc_id`)."""
    c = cfg or settings()
    if get is None:
        from bb import net
        get = net.default().get
    near, wide = c["near"], c["wide"]
    around = heights(lat, lon, wide["km"], 96, wide["zoom"], get, c["tiles"])
    face = best_view(around, wide["km"], c["sea_m"], skyline(lat, lon, wide["km"] / 2, 400))
    here, sea = float(around[48, 48]), c["sea_m"]
    if here <= sea and town(lat, lon, 4, 3)[1, 1]:
        sea = here - 1.5      # a town below sea level behind its dikes is land, not water
    a, d = math.radians(face), wide["ahead_km"] / KM_PER_DEG
    clat, clon = lat + d * math.cos(a), lon + d * math.sin(a) / max(0.05, math.cos(math.radians(lat)))
    built = town(clat, clon, wide["km"], wide["cells"])
    return {
        "kind": "land", "v": 1, "lat": round(lat, 4), "lon": round(lon, 4), "face": face, "ahead_km": wide["ahead_km"],
        "near": {"km": near["km"], "n": near["cells"], **pack(heights(lat, lon, near["km"], near["cells"], near["zoom"], get, c["tiles"]), sea)},
        "wide": {"km": wide["km"], "n": wide["cells"], **pack(heights(clat, clon, wide["km"], wide["cells"], wide["zoom"], get, c["tiles"]), sea),
                 "town": base64.b64encode(np.packbits(built).tobytes()).decode() if built.any() else ""},
        "towers": [[round(float(la), 4), round(float(lo), 4), int(m)] for _, _, m, la, lo in skyline(clat, clon, wide["km"] / 2, c["towers"])],
        "source": "Terrain Tiles on AWS; © OpenStreetMap contributors, Overture Maps Foundation; Natural Earth",
    }


def box_id(lat: float, lon: float) -> str:
    return "box" + doc_id(lat, lon)[4:]


def bake_box(lat: float, lon: float, get=None, cfg: dict | None = None) -> dict:
    """The block of land the live sky stands on when it is seen from above (collection `scenes`, id box-...)."""
    c = cfg or settings()
    if get is None:
        from bb import net
        get = net.default().get
    b, sea = c["box"], c["sea_m"]
    return {"kind": "box", "v": 1, "lat": round(lat, 4), "lon": round(lon, 4), "km": b["km"], "n": b["cells"],
            **pack(heights(lat, lon, b["km"], b["cells"], b["zoom"], get, c["tiles"]), sea), "source": "Terrain Tiles on AWS"}


def far_id(lat: float, lon: float) -> str:
    return "far" + doc_id(lat, lon)[4:]


def bake_far(lat: float, lon: float, get=None, cfg: dict | None = None) -> dict:
    """The coarse land under the 3D sky's wider area, about 300 km across (collection `scenes`, id far-...)."""
    c = cfg or settings()
    return {**bake_box(lat, lon, get, {**c, "box": c["far"]}), "kind": "far"}


RIDGES = ((16, 34), (9, 16), (4.5, 9), (1.6, 4.5))      # km from the place: the four rows of hills the widget draws, far to near
FIELD_DEG, ACROSS = 64, 44                              # how wide the widget looks, and in how many steps


def horizon(doc: dict) -> dict:
    """The skyline from a place toward its best view, small enough for the Home Screen widget: the highest ground in each
    of four bands of distance (m), and the towers in view as [across 0 to 1, height m, km away], tallest first."""
    w, n, face = doc["wide"], doc["wide"]["n"], math.radians(doc["face"])
    h = np.frombuffer(base64.b64decode(w["h"]), np.uint8).reshape(n, n).astype(float)
    high = np.where(h == 0, 0, w["lo"] + w["span"] * ((h - 1) / 254) ** 2)
    cell, ahead, field = w["km"] / (n - 1), doc["ahead_km"], math.radians(FIELD_DEG)

    def at(east: np.ndarray, north: np.ndarray) -> np.ndarray:
        x, y = (n - 1) / 2 + (east - ahead * math.sin(face)) / cell, (n - 1) / 2 - (north - ahead * math.cos(face)) / cell
        return high[np.clip(np.rint(y).astype(int), 0, n - 1), np.clip(np.rint(x).astype(int), 0, n - 1)]

    ridges = []
    for a, z in RIDGES:
        r = np.linspace(a, z, 40)
        ridges.append([round(float(at(r * math.sin(face + u * field), r * math.cos(face + u * field)).max())) for u in np.linspace(-0.5, 0.5, ACROSS)])
    low = min(min(r) for r in ridges)              # a high plain is drawn from its own floor, as a coast is from the sea
    towers = []
    for lat, lon, m in doc["towers"]:
        e, k = ((lon - doc["lon"] + 180) % 360 - 180) * KM_PER_DEG * math.cos(math.radians(doc["lat"])), (lat - doc["lat"]) * KM_PER_DEG
        u, away = ((math.atan2(e, k) - face + math.pi) % (2 * math.pi) - math.pi) / field + 0.5, math.hypot(e, k)
        if 0 < u < 1 and away > 1.5:
            towers.append([round(u, 3), round(m), round(away, 1)])
    return {"ridges": [[x - low for x in r] for r in ridges], "towers": sorted(towers, key=lambda t: -t[1])[:26]}


PLAN_SPOT = re.compile(r"-(\d{4,5})([ns])(\d{4,5})([ew])$")


def places(cards: list[dict]) -> list[tuple[float, float]]:
    """Every spot the app can draw land for: each latitude and longitude a card under now/ or trips/ names, each plan id
    that carries one (tp-20300304-3919n10682w), and K-ville. One per land file, so nearby repeats fall together."""
    out: dict[str, tuple[float, float]] = {}

    def add(lat, lon) -> None:
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and abs(lat) <= 90 and abs(lon) <= 180:
            out.setdefault(doc_id(lat, lon), (float(lat), float(lon)))

    def walk(x) -> None:
        if isinstance(x, dict):
            add(x.get("lat"), x.get("lon"))
            m = PLAN_SPOT.search(str(x.get("id") or x.get("plan_id") or ""))
            if m:
                add(int(m[1]) / 100 * (1 if m[2] == "n" else -1), int(m[3]) / 100 * (1 if m[4] == "e" else -1))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for c in cards:
        if str(c.get("card_id", "")).startswith(("now/", "trips/")):
            walk(c.get("payload"))
    kv = config.load("places")["places"]["kville"]
    add(kv["lat"], kv["lon"])
    return list(out.values())


RECORDS = "ops/runs/column"      # the run records that say which documents are on the page (bb.columnrun.record)


def wanted(now, root: Path | None = None) -> list[tuple[float, float]]:
    """Every spot the app draws land for, from the repo's own state"""
    from bb import plans, watch
    root = root or config.ROOT
    kv = config.load("places")["places"]["kville"]
    try:
        from bb import minutelink
        mine = [s] if (s := minutelink._spot(now, root)) else []
    except Exception:  # noqa: BLE001
        mine = []
    seen = mine + [x for x in watch.places(now, root)[0]] + [x for p in plans.upcoming(now, root) for x in (p.get("place"), p.get("to")) if x] + [kv]
    out: dict[str, tuple[float, float]] = {}
    for x in seen:
        if x.get("lat") is not None and x.get("lon") is not None:
            out.setdefault(doc_id(x["lat"], x["lon"]), (float(x["lat"]), float(x["lon"])))
    return list(out.values())


def skies(now, root: Path | None = None) -> list[tuple[float, float]]:
    """The spots with a 3D sky to open now (bb.columnrun): plans under way and the places briefings are about. Each stands
    on its own land, the wider area included."""
    from bb import columnrun
    try:
        return [(t["lat"], t["lon"]) for t in columnrun.targets(now, root or config.ROOT)]
    except Exception:  # noqa: BLE001 - a drawing never stops the run
        return []


def under_radar(spots: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Those the national radar reaches: the radar map (bb/radarmap.py) opens for them."""
    from bb.minute.radar import covered
    return [x for x in spots if covered(*x, 50)]


def on_page(root: Path | None = None) -> set[str]:
    """The places whose land a run has already written: land never changes, so each is written once."""
    have: set[str] = set()
    for f in sorted(((root or config.ROOT) / RECORDS).glob("*.json")):
        try:
            have |= set(json.loads(f.read_text()).get("land") or [])
        except ValueError:
            continue
    return have


def due(now, out_dir: Path, root: Path | None = None, get=None) -> tuple[list[dict], list[str]]:
    """Bake the land the app still lacks, `per_run` places a run: ([{doc_id, file}], errors). A place that fails is tried
    next hour and never uses up another's turn; a silent host is left alone after one request (`down_for_s`)."""
    from bb import radarmap                 # it names its documents as this module does
    have, docs, errors = on_page(root), [], []
    spots = wanted(now, root)
    order = [(x, n) for x in spots[:1] for n in (0, 1)] + [(x, n) for x in skies(now, root) for n in (0, 1, 2)] + [(x, n) for n in (0, 1) for x in spots[1:]]
    order += [(x, 3) for x in under_radar(spots)]
    todo = [((doc_id, box_id, far_id, radarmap.doc_id)[n](*x), (bake, bake_box, bake_far, radarmap.bake)[n], *x) for x, n in dict.fromkeys(order)]
    for k, make, lat, lon in todo:
        if k in have:
            continue
        if len(docs) >= int(settings()["per_run"]):
            break
        try:
            text = json.dumps(make(lat, lon, get), separators=(",", ":"))
        except Exception as e:  # noqa: BLE001 - a drawing failing never stops the run; the page shows plain hills
            errors.append(f"land {k}: {type(e).__name__}: {str(e)[:100]}")
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{k}.json").write_text(text)
        docs.append({"doc_id": k, "file": str(out_dir / f"{k}.json")})
    return docs, errors


def missing(now, root: Path | None = None) -> bool:
    """"""
    have = on_page(root)
    return any(doc_id(*x) not in have for x in wanted(now, root))


def for_request(run: str, now, wrote: str | None = None, root: Path | None = None, get=None) -> dict:
    """"""
    root = root or config.ROOT
    listed = root / "out" / "scenes.json"
    if wrote:
        from bb import columnrun
        ids = [d["doc_id"] for d in json.loads(listed.read_text())]
        columnrun.record(run, now, {"land": ids}, {"parts": wrote}, root)
        return {"ok": True, "land": ids if wrote == "written" else []}
    docs, errors = due(now, root / "out" / "land" / run, root, get)
    listed.parent.mkdir(parents=True, exist_ok=True)
    listed.write_text(json.dumps([{"doc_id": d["doc_id"], "file_path": d["file"]} for d in docs], indent=1) + "\n")
    return {"ok": True, "docs": len(docs), **({"errors": errors} if errors else {})}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.land")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--out", help="the file for one place")
    ap.add_argument("--cards", help="a JSON list of the app's cards: bake every place they name")
    ap.add_argument("--out-dir", help="with --cards: one <id>.json a place; a file already there is kept, since land never changes")
    ap.add_argument("--request", metavar="RUN", help="a desk request that added a place: list the land the app lacks in out/scenes.json")
    ap.add_argument("--wrote", choices=("written", "failed"), help="with --request: record how the writes went")
    a = ap.parse_args(argv)
    if a.request:
        from datetime import datetime, timezone
        print(json.dumps(for_request(a.request, datetime.now(timezone.utc), a.wrote)))
        return 0
    if a.cards and a.out_dir:
        todo = [(la, lo, Path(a.out_dir) / f"{doc_id(la, lo)}.json") for la, lo in places(json.loads(Path(a.cards).read_text()))]
    elif a.lat is not None and a.lon is not None and a.out:
        todo = [(a.lat, a.lon, Path(a.out))]
    else:
        ap.error("give --lat, --lon and --out, or --cards and --out-dir")
    for lat, lon, path in todo:
        if a.cards and path.exists():
            continue
        text = json.dumps(bake(lat, lon), separators=(",", ":"))
        path.write_text(text)
        print(f"{doc_id(lat, lon)}: {len(text):,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
