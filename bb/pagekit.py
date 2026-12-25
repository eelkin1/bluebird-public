"""    python -m bb.pagekit gather --case CASE --run RUN     # the slow part: weather hour by hour, the map, rivers. Runs beside the forecasters.
    python -m bb.pagekit facts  --case CASE --run RUN     # the fast part, once the briefing is written: its words, odds and amounts

Both write to <folder>/<case>/<run>/kit/ (config/briefpage.yaml). Every file is plain data in the units a reader uses, named in
the key (`rain_in`, `gust_mph`), with the source and the time it was read. Each part stands alone: a source that doesn't answer is
named in `kit.json` under `missing`, and the page is designed from the rest.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import case as bbcase
from bb import config, ground, roads

UTC = timezone.utc
MI = 0.62137
BIRDS = config.ROOT / "app" / "longsky" / "birds"
STATIC = config.ROOT / "bb" / "pagekit_static"
# the Blend's variable -> (key, unit change, decimals, one byte in a map frame is this much of the unit)
BLEND = {"APCP": ("rain_in", lambda v: v / 25.4, 2, 0.01), "ASNOW": ("snow_in", lambda v: v * 39.3701, 1, 0.05),
         "GUST": ("gust_mph", lambda v: v * 2.23694, 0, 0.5), "TMP": ("temp_f", lambda v: v * 1.8 - 459.67, 0, None)}
LEVEL = {"APCP": "surface", "ASNOW": "surface", "GUST": "10 m above ground", "TMP": "2 m above ground"}
SUMMED = ("APCP", "ASNOW")


def cfg() -> dict:
    return config.load("briefpage")


def folder(case: str, run: str, root: Path | None = None) -> Path:
    return (root or config.ROOT) / cfg()["folder"] / case / run


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _z(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, separators=(",", ":"), ensure_ascii=False) + "\n")


def _question(case: str) -> dict:
    return json.loads((bbcase.case_path(case) / "question.json").read_text())


def tz_of(q: dict) -> str:
    return next((e["window"]["tz"] for e in q.get("events") or [] if (e.get("window") or {}).get("tz")), "America/New_York")


# ---- places and the way between them -------------------------------------------------------------------------------------

def where(q: dict) -> dict:
    """{places: [{name, lat, lon, mile?}], route: {line, miles} | None}: a drive's stops in order, else each place once."""
    legs = ground.legs(q)
    drive = max((leg for leg in legs if len(leg) > 1), key=len, default=None)
    way = roads.route(drive) if drive else None
    places = [{"name": s.get("name") or "", "lat": round(float(s["lat"]), 3), "lon": round(float(s["lon"]), 3)} for s in drive or []]
    for p, m in zip(places, (way or {}).get("stops") or []):
        p["mile"] = m
    places += [{"name": leg[0].get("name") or "", "lat": round(float(leg[0]["lat"]), 3), "lon": round(float(leg[0]["lon"]), 3)}
               for leg in legs if len(leg) == 1]
    return {"places": places, "route": {k: way[k] for k in ("line", "miles")} | {"steady_mph": int(cfg()["drive_mph"])} if way else None}


def box(w: dict, c: dict) -> list[float]:
    """[west, east, south, north] around everything, at the map's shape."""
    pts = [(p["lon"], p["lat"]) for p in w["places"]] + [(x, y) for x, y, _ in (w["route"] or {}).get("line") or []]
    lo, la = [p[0] for p in pts], [p[1] for p in pts]
    mx, my = (min(lo) + max(lo)) / 2, (min(la) + max(la)) / 2
    k = math.cos(math.radians(my))
    wide = max((max(lo) - min(lo)) * k * (1 + 2 * c["pad"]), c["min_km"] / 111.2)
    tall = (max(la) - min(la)) * (1 + 2 * c["pad"])
    wide = max(wide, tall * c["aspect"])
    half_w, half_h = wide / k / 2, wide / c["aspect"] / 2
    return [round(v, 4) for v in (mx - half_w, mx + half_w, my - half_h, my + half_h)]


# ---- the map ----------------------------------------------------------------------------------------------------------------

def _tiles(b: list[float], w: int, h: int, c: dict, get) -> np.ndarray:
    """Heights (m) on the map's own grid: longitude and latitude both even, row 0 in the north."""
    from bb import land
    url = config.load("longsky")["land"]["tiles"]
    z = int(c["zoom"])
    while (b[1] - b[0]) / 360 * 2 ** z * 256 > float(c["max_zoom_px"]):
        z -= 1
    x = land._tile_xy(0.0, np.linspace(b[0], b[1], w), z)[0]
    y = land._tile_xy(np.clip(np.linspace(b[3], b[2], h), -84, 84), 0.0, z)[1]
    x0, y0, n = int(x.min()), int(y.min()), 2 ** z
    need = [(j, i) for j in range(y0, int(y.max()) + 1) for i in range(x0, int(x.max()) + 1)]
    big = np.zeros(((int(y.max()) - y0 + 1) * 256, (int(x.max()) - x0 + 1) * 256), np.float32)

    def one(at):
        a = land.read_png(get(url.format(z=z, x=at[1] % n, y=at[0]))).astype(np.float32)
        return at, a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    with ThreadPoolExecutor(8) as pool:
        for (j, i), a in pool.map(one, need):
            big[(j - y0) * 256:(j - y0 + 1) * 256, (i - x0) * 256:(i - x0 + 1) * 256] = a
    yi = np.clip(((y - y0) * 256).astype(int), 0, big.shape[0] - 1)
    xi = np.clip(((x - x0) * 256).astype(int), 0, big.shape[1] - 1)
    return big[np.ix_(yi, xi)]


def draw_map(b: list[float], c: dict, get) -> tuple["object", np.ndarray]:
    """The land at dusk in Long Sky's blues, lit from the northwest, no words on it."""
    from PIL import Image, ImageDraw, ImageFilter

    from bb import stormmap
    k = math.cos(math.radians((b[2] + b[3]) / 2))
    w = int(c["px"])
    h = round(w * (b[3] - b[2]) / ((b[1] - b[0]) * k))
    z = _tiles(b, w, h, c, get)

    def rings(kind: str) -> np.ndarray:
        im = Image.new("L", (w // 2, h // 2), 0)
        d = ImageDraw.Draw(im)
        for r in stormmap.world()[kind]:
            if r[:, 0].max() < b[0] or r[:, 0].min() > b[1] or r[:, 1].max() < b[2] or r[:, 1].min() > b[3]:
                continue
            d.polygon([((x - b[0]) / (b[1] - b[0]) * w / 2, (b[3] - y) / (b[3] - b[2]) * h / 2) for x, y in r], fill=255)
        return np.asarray(im.filter(ImageFilter.GaussianBlur(6)).resize((w, h))).astype(np.float32) / 255
    inland = rings("land")                                        # low ground behind the coast (the Netherlands) is still land
    dry = np.where(((z > 0.4) | (inland > 0.97)) & (rings("lakes") < 0.5), 1.0, 0.0).astype(np.float32)
    soft = lambda a, r: np.asarray(Image.fromarray((a * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(r))).astype(np.float32) / 255  # noqa: E731
    dry, shore = soft(dry, 0.7), soft(dry, 26)
    hz = np.clip(z, 0, None)
    for _ in range(2):
        hz = sum(np.roll(np.roll(hz, i, 0), j, 1) for i in (-1, 0, 1) for j in (-1, 0, 1)) / 9
    gy, gx = np.gradient(hz)
    metres = (b[3] - b[2]) * 111200 / h
    lit = np.tanh((-gx - gy) * 10 / metres)
    top = max(500.0, float(np.percentile(hz, 99.5)))
    mix = lambda p, q, t: np.array(p, np.float32) * (1 - t[..., None]) + np.array(q, np.float32) * t[..., None]  # noqa: E731
    ground_ = mix((74, 104, 128), (132, 156, 166), np.clip(hz / top, 0, 1) ** 0.6) + lit[..., None] * np.array([46, 48, 46], np.float32)
    im = ground_ * dry[..., None] + mix((14, 34, 82), (34, 68, 130), np.clip(shore, 0, 1)) * (1 - dry[..., None])
    im[:3], im[-3:] = im[3], im[-4]
    im[:, :3], im[:, -3:] = im[:, 3:4], im[:, -4:-3]
    return Image.fromarray(im.clip(0, 255).astype(np.uint8)), z


def lines_in(b: list[float]) -> dict:
    """State and country lines, main roads and towns inside the map, as [lon, lat]."""
    from bb import stormmap
    pad = 0.05 * (b[1] - b[0])
    inside = lambda x, y: b[0] - pad < x < b[1] + pad and b[2] - pad < y < b[3] + pad  # noqa: E731

    def cut(pts) -> list:
        out, now = [], []
        for x, y in pts:
            if inside(x, y):
                now.append([round(float(x), 3), round(float(y), 3)])
            elif now:
                out.append(now)
                now = []
        return [p for p in out + [now] if len(p) > 1]
    way = {"i": [], "f": []}
    for kind, name, pts in roads.inside(b):
        if kind in way:
            way[kind] += [{"name": name, "line": p} for p in cut(pts)]
    wide = (b[1] - b[0]) * math.cos(math.radians(b[2])) * 111.2
    if wide > 450:
        way["f"] = []
    towns = []
    for n, la, lo, pop in sorted(stormmap.world()["cities"], key=lambda q: -q[3]):
        if b[0] < lo < b[1] and b[2] < la < b[3] and all(math.hypot(lo - t["lon"], la - t["lat"]) > 0.05 * (b[1] - b[0]) for t in towns):
            towns.append({"name": n, "lat": la, "lon": lo})
    return {"borders": [p for r in stormmap.world()["lines"] for p in cut(r)], "freeways": way["i"], "roads": way["f"], "towns": towns[:int(cfg()["map"]["cities"])]}


# ---- the Blend, hour by hour ------------------------------------------------------------------------------------------------

def steps(cycle: datetime, start: datetime, end: datetime, c: dict) -> list[tuple[int, int]]:
    """[(forecast hour, hours its totals cover)]: one-hour steps while the Blend has them, then its six-hour ones, which end at 00, 06,
    12 and 18 UTC whatever hour the run began."""
    a, z = (start - cycle).total_seconds() / 3600, (end - cycle).total_seconds() / 3600
    last = int(c["hourly_to"])
    if z > last:
        last = max(f for f in range(last - 5, last + 1) if (cycle.hour + f) % 6 == 0)      # so the two kinds meet with no hour counted twice
    out = [(f, 1) for f in range(1, last + 1) if a < f <= z + 0.99]
    out += [(f, 6) for f in range(last + 6, 265, 6) if a < f <= z + 5.99]
    return out[:int(c["max_steps"])]


def blend_url(cycle: datetime, f: int, c: dict) -> str:
    return f"{c['bucket']}/blend.{cycle:%Y%m%d}/{cycle:%H}/core/blend.t{cycle:%H}z.core.f{f:03d}.co.grib2"


def newest(now: datetime, start: datetime, end: datetime, c: dict, get) -> tuple[datetime, list[tuple[int, int]]]:
    """The newest run that already has every step of the window, and those steps."""
    t = now.replace(minute=0, second=0, microsecond=0)
    for back in range(1, int(c["back_h"]) + 1):
        cyc = t - timedelta(hours=back)
        todo = steps(cyc, start, end, c)
        if not todo:
            raise ValueError("the window is past the Blend's reach")
        try:
            if all(_entry(grib_idx(get(blend_url(cyc, f, c) + ".idx")), "APCP", f, h) for f, h in (todo[0], todo[-1])):
                return cyc, todo
        except Exception:  # noqa: BLE001 - not out yet, or a short run
            continue
    raise ValueError("no Blend run answered")


def grib_idx(raw: bytes) -> list:
    from bb import grib
    return grib.parse_idx(raw.decode())


def _entry(idx: list, var: str, f: int, h: int):
    want = f"{f - h}-{f} hour acc fcst" if var in SUMMED else f"{f} hour fcst"
    return next((e for e in idx if e.var == var and e.level == LEVEL[var] and e.forecast == want and not e.extra.strip(": ")), None)


def _field(msg: bytes) -> tuple[np.ndarray, "object"]:   # pragma: no cover - needs a real GRIB file
    import eccodes as ec
    h = ec.codes_new_from_message(msg)
    nx, ny = ec.codes_get(h, "Nx"), ec.codes_get(h, "Ny")
    v = ec.codes_get_values(h).reshape(ny, nx)
    if ec.codes_get(h, "alternativeRowScanning"):          # the Blend writes every other row backwards
        v[1::2] = v[1::2, ::-1]
    v = v.ravel()
    v[v == ec.codes_get(h, "missingValue")] = np.nan
    return v, h


def blend(b: list[float], pts: list[tuple[float, float]], start: datetime, end: datetime, now: datetime, c: dict, get, field=_field) -> dict:
    """{cycle, steps, at: {key: [step][point]}, maps: {key: array[step, row, col]}} from the newest Blend run, as issued."""
    cyc, todo = newest(now, start, end, c, get)
    k = math.cos(math.radians((b[2] + b[3]) / 2))
    geo: dict = {}

    def place(h) -> None:
        import eccodes as ec
        la, lo = ec.codes_get_array(h, "latitudes"), ec.codes_get_array(h, "longitudes")
        lo = np.where(lo > 180, lo - 360, lo)
        pad = 0.15
        keep = np.flatnonzero((lo > b[0] - pad) & (lo < b[1] + pad) & (la > b[2] - pad) & (la < b[3] + pad))
        if not len(keep):
            raise ValueError("outside the Blend's map (lower 48)")
        la, lo = la[keep], lo[keep]
        near = lambda x, y: int(keep[np.argmin(((lo - x) * k) ** 2 + (la - y) ** 2)])  # noqa: E731
        off = lambda x, y: float(np.sqrt(np.min(((lo - x) * k) ** 2 + (la - y) ** 2)))  # noqa: E731
        geo["at"] = [near(*p) for p in pts]
        nx, ny = c["grid"]
        gx = b[0] + (np.arange(nx) + 0.5) / nx * (b[1] - b[0])
        gy = b[3] - (np.arange(ny) + 0.5) / ny * (b[3] - b[2])
        geo["map"] = np.array([[near(x, y) for x in gx] for y in gy])
        geo["out"] = np.array([[off(x, y) > 0.1 for x in gx] for y in gy])

    def one(job):
        f, hours = job
        url = blend_url(cyc, f, c)
        idx = grib_idx(get(url + ".idx"))
        out = {}
        for var in BLEND:
            e = _entry(idx, var, f, hours)
            if e is None:
                continue
            v, h = field(get(url, e.range_header()))
            if not geo:
                place(h)
            out[var] = (v[geo["at"]], v[geo["map"]])
            if h is not None and field is _field:
                import eccodes as ec
                ec.codes_release(h)
        return job, out
    first = one(todo[0])
    with ThreadPoolExecutor(int(c["workers"])) as pool:
        got = [first] + list(pool.map(one, todo[1:]))
    at, maps = {}, {}
    for var, (key, conv, nd, unit) in BLEND.items():
        rows = [None if var not in o else [None if np.isnan(x) else round(float(conv(x)), nd) + 0.0 for x in o[var][0]] for _, o in got]
        if all(r is None for r in rows):
            continue
        at[key] = [[int(x) if nd == 0 and x is not None else x for x in r] if r else None for r in rows]
        if unit:
            maps[key] = np.array([np.where(geo["out"], np.nan, conv(o[var][1])) if var in o else np.full(geo["map"].shape, np.nan) for _, o in got])
    return {"cycle": cyc, "steps": todo, "at": at, "maps": maps}


def save_blend(out: Path, got: dict, pts: list[dict], tz: str, b: list[float]) -> dict:
    from PIL import Image
    z = ZoneInfo(tz)
    times = [got["cycle"] + timedelta(hours=f) for f, _ in got["steps"]]
    say = lambda t: f"{t.astimezone(z):%a} {t.astimezone(z).strftime('%I').lstrip('0')} {t.astimezone(z):%p}".replace("AM", "am").replace("PM", "pm")  # noqa: E731
    head = {"source": "National Blend of Models (NOAA), the middle of its forecasts, not a chance", "run_utc": _z(got["cycle"]), "tz": tz,
            "ends_utc": [_z(t) for t in times], "ends_local": [say(t) for t in times], "covers_h": [h for _, h in got["steps"]]}
    maps = {}
    for key, a in got["maps"].items():
        unit = next(u for k, _, _, u in BLEND.values() if k == key)
        if key == "snow_in" and np.nanmax(np.nan_to_num(a)) < 0.05:
            continue
        px = np.clip(np.rint(np.nan_to_num(a) / unit), 0, 255).astype(np.uint8)
        Image.fromarray(px.reshape(-1, px.shape[2])).save(out / f"{key}.png")
        maps[key] = {"file": f"{key}.png", "each": unit}
    hours = head | {"points": pts, **got["at"]}
    if "snow_in" in hours and "snow_in" not in maps:
        hours.pop("snow_in")
    _write(out / "hours.json", hours)
    if maps:
        ny, nx = next(iter(got["maps"].values())).shape[1:]
        _write(out / "frames.json", head | {"box": b, "cols": nx, "rows": ny, "maps": maps})
    return {"hours": len(times), "maps": sorted(maps)}


# ---- rivers and tides that are forecast to flood -------------------------------------------------------------------------------

def rivers(b: list[float], w: dict, c: dict, get, start: datetime | None = None) -> list[dict]:
    """Gauges near the way with a forecast, those due to flood first: observed and forecast levels, flood stages, past crests, and
    the Weather Service's own words for what floods at each height."""
    api = c["api"]
    url = f"{api}/gauges?bbox.xmin={b[0]}&bbox.ymin={b[2]}&bbox.xmax={b[1]}&bbox.ymax={b[3]}&srid=EPSG_4326"
    leg = [{"lat": y, "lon": x} for x, y, _ in (w["route"] or {}).get("line") or []]
    near = []
    for g in json.loads(get(url)).get("gauges") or []:
        fc = (g.get("status") or {}).get("forecast") or {}
        if fc.get("floodCategory") not in ("minor", "moderate", "major", "action"):
            continue
        la, lo = float(g["latitude"]), float(g["longitude"])
        d = min([ground.km_to_leg(la, lo, [p]) for p in w["places"]] + ([ground.km_to_leg(la, lo, leg)] if leg else [])) * MI
        if d <= float(c["near_mi"]):
            near.append(({"major": 0, "moderate": 1, "minor": 2, "action": 3}[fc["floodCategory"]], d, g))
    near.sort(key=lambda r: r[:2])

    def one(row):
        _, d, g = row
        lid = g["lid"]
        meta, flow = json.loads(get(f"{api}/gauges/{lid}")), json.loads(get(f"{api}/gauges/{lid}/stageflow"))
        fl = meta.get("flood") or {}
        cats = {k: v["stage"] for k, v in (fl.get("categories") or {}).items() if (v or {}).get("stage", -9999) > -999}
        level = lambda part: [[p["validTime"], p["primary"]] for p in (flow.get(part) or {}).get("data") or [] if p.get("primary", -999) > -90]  # noqa: E731
        obs, fc = level("observed"), level("forecast")
        out = {"name": g["name"], "gauge": lid, "lat": round(float(g["latitude"]), 3), "lon": round(float(g["longitude"]), 3), "miles_off": round(d, 1),
               "level_ft": "height at the gauge, feet", "flood_ft": cats, "observed": obs[::max(1, len(obs) // 48)][-48:], "forecast": fc,
               "issued": (flow.get("forecast") or {}).get("issuedTime"),
               "floods": [{"at_ft": i["stage"], "words": i["statement"]} for i in fl.get("impacts") or [] if i.get("statement")][:14],
               "past_crests": [[x["stage"], x["occurredTime"][:10]] for x in sorted(((fl.get("crests") or {}).get("historic") or []), key=lambda x: -x["stage"])[:int(c["crests"])]]}
        if fc:
            top = max(fc, key=lambda p: p[1])
            out["peak"] = {"ft": top[1], "at": top[0]}
        if leg:
            i = min(range(len(leg)), key=lambda j: ground.km_to_leg(out["lat"], out["lon"], [leg[j]]))
            out["mile"] = w["route"]["line"][i][2]
        return out
    out = []
    with ThreadPoolExecutor(4) as pool:
        for f in [pool.submit(one, r) for r in near[:int(c["most"])]]:
            try:
                r = f.result()
            except Exception:  # noqa: BLE001 - one gauge that won't answer leaves the others
                continue
            low = min(r["flood_ft"].values(), default=0)
            if start is None or not r["forecast"] or any(v >= low and _t(t) >= start - timedelta(hours=12) for t, v in r["forecast"]):
                out.append(r)
    return out


# ---- all of it ----------------------------------------------------------------------------------------------------------------

def _get(url: str, range_header: str | None = None) -> bytes:   # pragma: no cover - network
    from bb import net
    return net.default().get(url, range_header, cache=False)


def window(q: dict, now: datetime, c: dict) -> tuple[datetime, datetime]:
    ends = [_t(e["window"]["end_utc"]) for e in q.get("events") or [] if (e.get("window") or {}).get("end_utc")]
    starts = [_t(e["window"]["start_utc"]) for e in q.get("events") or [] if (e.get("window") or {}).get("start_utc")]
    a = max(now, min(starts, default=now)) - timedelta(hours=float(c["lead_h"]))
    return a, max(max(ends, default=now), now + timedelta(hours=24)) + timedelta(hours=float(c["tail_h"]))


def gather(case: str, run: str, now: datetime | None = None, get=None, root: Path | None = None) -> dict:
    now, get, c = now or datetime.now(UTC), get or _get, cfg()
    q = _question(case)
    out = folder(case, run, root) / "kit"
    out.mkdir(parents=True, exist_ok=True)
    w, tz = where(q), tz_of(q)
    if not w["places"]:
        raise ValueError("no place on the map in this question")
    b = box(w, c["map"])
    _write(out / "places.json", w | {"box": b, "tz": tz})
    missing: dict[str, str] = {}

    def part(name: str, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - the page is made from the rest
            missing[name] = f"{type(e).__name__}: {str(e)[:160]}"
            traceback.print_exc(file=sys.stderr)
            return None

    def the_map():
        im, z = draw_map(b, c["map"], get)
        im.save(out / "map.webp", quality=74, method=4)
        h = im.size[1]
        high = lambda lon, lat: float(z[min(h - 1, max(0, int((b[3] - lat) / (b[3] - b[2]) * h))), min(im.size[0] - 1, max(0, int((lon - b[0]) / (b[1] - b[0]) * im.size[0])))])  # noqa: E731
        for p in w["places"]:
            p["height_ft"] = round(max(0.0, high(p["lon"], p["lat"])) * 3.281)
        _write(out / "places.json", w | {"box": b, "tz": tz})
        _write(out / "map.json", {"file": "map.webp", "box": b, "size": list(im.size)} | lines_in(b))
        return True

    def the_blend():
        pts = [{k: p[k] for k in ("name", "lat", "lon", "mile") if k in p} for p in w["places"]]
        if w["route"]:
            line, n = w["route"]["line"], int(c["blend"]["route_points"])
            miles = np.array([p[2] for p in line])
            own = [{k: p[k] for k in ("name", "lat", "lon")} for p in w["places"] if "mile" not in p]
            pts = [{"lon": line[i][0], "lat": line[i][1], "mile": line[i][2]} for i in dict.fromkeys(int(np.argmin(abs(miles - m))) for m in np.linspace(0, miles[-1], n))] + own
        a, z = window(q, now, c["blend"])
        return save_blend(out, blend(b, [(p["lon"], p["lat"]) for p in pts], a, z, now, c["blend"], get), pts, tz, b)

    def the_rivers():
        got = rivers(b, w, c["rivers"], get, window(q, now, c["blend"])[0])
        if got:
            _write(out / "rivers.json", {"source": "National Water Prediction Service (NOAA)", "read_utc": _z(now), "rivers": got})
        return len(got)

    def the_models():
        from bb import pictures
        got = []
        for p in w["places"][:4]:
            try:
                got.append(models_view(pictures.asked(p["name"], p["lat"], p["lon"], tz, now, "pagekit")["payload"]))
            except ValueError as e:
                missing[f"models at {p['name']}"] = str(e)[:160]
        if got:
            _write(out / "models.json", {"read_utc": _z(now), "places": got})
        return len(got)
    with ThreadPoolExecutor(4) as pool:
        past = datetime.now(UTC) - now > timedelta(hours=12)          # a replay of an old question: these two only know today
        todo = [("map", the_map), ("hours", the_blend)] + ([] if past else [("rivers", the_rivers), ("models", the_models)])
        jobs = {n: pool.submit(part, n, f) for n, f in todo}
        got = {n: j.result() for n, j in jobs.items()}
    for f in STATIC.iterdir():
        if f.is_file():
            shutil.copy(f, out / f.name)
    for f in ("bluebird.svg", "flying.svg"):
        shutil.copy(BIRDS / f, out / f)
    doc = {"schema": "pagekit.v1", "case": case, "run": run, "made_utc": _z(now), "tz": tz, "got": got, "missing": missing}
    _write(out / "kit.json", doc)
    return doc


def models_view(p: dict) -> dict:
    """The hours card in the units a reader uses: every three hours, and each model's ten futures a day."""
    f = lambda k: None if k is None else round(k * 1.8 - 459.67)  # noqa: E731
    mph = lambda v: None if v is None else round(v * 2.23694)  # noqa: E731
    inch = lambda v: None if v is None else round(v * 39.3701, 2)  # noqa: E731
    how = {"high_k": ("high_f", f), "low_k": ("low_f", f), "precip_m": ("rain_in", inch), "snow_m": ("snow_in", inch), "gust_ms": ("gust_mph", mph)}

    def day(d: dict) -> dict:
        out = {}
        for m, got in d["models"].items():
            out[m] = {how[k][0]: ([how[k][1](x) for x in v] if isinstance(v, list) else how[k][1](v)) for k, v in got.items() if k in how}
        return {"date": d["date"], "part_day": bool(d.get("partial")), "models": out}
    return {"name": p["name"], "lat": p["lat"], "lon": p["lon"], "tz": p["tz"], "models": [{k: m[k] for k in ("id", "label", "run_utc", "ensemble")} for m in p["models"]],
            "steps": [{"at_utc": s[0], "temp_f": [f(x) for x in s[1]], "gust_mph": [mph(x) for x in s[2]] if s[2] else None, "cloud_pct": s[3],
                       "wet_pct": round(s[4] * 100), "snowing_pct": round(s[5] * 100)} for s in p["steps"]],
            "days": [day(d) for d in p["days"]]}


def opening(md: str) -> str:
    """The written briefing's answer: its first two paragraphs under the title, whole."""
    parts = [p.strip() for p in md.split("## Details")[0].split("\n\n")]
    return "\n\n".join([p for p in parts if p and not p.startswith("#")][:2])


def facts(case: str, run: str, root: Path | None = None) -> dict:
    """The briefing's own words and numbers: what the page has to agree with."""
    from bb import briefing, render
    q, rd, out = _question(case), bbcase.run_dir(case, run), folder(case, run, root) / "kit"
    out.mkdir(parents=True, exist_ok=True)
    md = (rd / "briefing.md").read_text()
    read = lambda n: json.loads((rd / n).read_text()) if (rd / n).is_file() else {}  # noqa: E731
    team = {e["event"]: e for e in read("assembled.json").get("events") or []}
    base = {e["event"]: e for e in read("baseline.json").get("events") or []}
    pct = lambda p: None if p is None else render.display_pct(p)  # noqa: E731 - as every other page of Bluebird rounds it
    ev = []
    for e in q.get("events") or []:
        t, m = team.get(e["id"]) or {}, base.get(e["id"]) or {}
        votes = (m.get("snow_blend") or {}).get("votes") or {}
        ev.append({"id": e["id"], "asks": e.get("wording"), "place": e["place"].get("name"), "window": e.get("window"),
                   "team_pct": pct(t.get("p_team")), "models_pct": pct(m.get("p_base")), "confidence": (t.get("confidence") or {}).get("label"),
                   "each_model_pct": {{"noaa": "American", "ecmwf": "European", "canada": "Canadian"}.get(k, k): pct(v) for k, v in votes.items()},
                   "american_runs_amount_in": {n: round(m[k] * 39.3701, 2) for n, k in (("low", "members_total_p10_m"), ("middle", "members_total_p50_m"), ("high", "members_total_p90_m")) if m.get(k) is not None} or None})
    doc = {"question": q.get("question"), "asked_utc": q.get("asked_utc"), "bottom_line": opening(md) or briefing.bottom_line(md), "events": ev, "tz": tz_of(q)}
    _write(out / "facts.json", doc)
    (out / "briefing.md").write_text(md)
    if (rd / "ground.md").is_file():
        shutil.copy(rd / "ground.md", out / "ground.md")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.pagekit")
    ap.add_argument("do", choices=["gather", "facts"])
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--now", type=_t, help="gather as of this UTC time (a replay)")
    a = ap.parse_args(argv)
    try:
        got = gather(a.case, a.run, a.now) if a.do == "gather" else facts(a.case, a.run)
    except Exception as e:  # noqa: BLE001 - the written briefing never waits on this
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}))
        return 1
    print(json.dumps({"ok": True, "missing": got.get("missing"), "got": got.get("got")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
