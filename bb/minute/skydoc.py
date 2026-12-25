"""The look at the sky as the app gets it: one JSON document with small gzipped grids and a few plain sentences.

    python -m bb.minute.skydoc --lat 39.7 --lon -105.0 --tz America/Denver --place Denver [--at ...] --out look.json

Measured: where the cloud is, its top and thickness (satellite), its underside (the nearest airports' ceilometers), rain and
snow (radar), the top of the falling part (radar), ground strikes. Worked out: what stands under a thick cloud's top
(bb.minute.skyunder), and until that is at hand its depth, from how thick it is to light; `words.guess` says so. Every height is above sea level:
an airport measures from its own ground, so its height is added.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from pathlib import Path

import numpy as np

from bb.minute import lightning as L
from bb.minute import radar as R
from bb.minute import sky as K
from bb.minute import skyunder

UTC = dt.timezone.utc
FT = 0.3048
ECHO_TOP = "EchoTop_18_00.50"
SHARE = {"FEW": 0.19, "SCT": 0.44, "BKN": 0.75, "OVC": 1.0, "OVX": 1.0, "VV": 1.0}
POINTS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
METARS = "https://aviationweather.gov/api/data/metar?format=json&bbox={s:.2f},{w:.2f},{n:.2f},{e:.2f}"


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def offset(lat: float, lon: float, lat2: float, lon2: float) -> tuple[float, float]:
    """(km east, km north) of the second point from the first."""
    return (lon2 - lon) * K.KM_PER_DEG * math.cos(math.radians(lat)), (lat2 - lat) * K.KM_PER_DEG


def airports(lat: float, lon: float, at: dt.datetime, cfg: dict, get) -> list[dict]:
    """The nearest airports' latest reports, nearest first."""
    c = cfg["airports"]
    d, e = c["km"] / K.KM_PER_DEG, c["km"] / K.KM_PER_DEG / math.cos(math.radians(lat))
    url = METARS.format(s=lat - d, n=lat + d, w=lon - e, e=lon + e)
    if abs((dt.datetime.now(UTC) - at).total_seconds()) > 3600:
        url += f"&date={at:%Y%m%d_%H%M}"
    text = get(url).decode() or "[]"
    out = []
    for m in json.loads(text) if text.strip() else []:
        when = dt.datetime.fromtimestamp(m["obsTime"], UTC)
        x, y = offset(lat, lon, m["lat"], m["lon"])
        if math.hypot(x, y) > c["km"] or not -10 <= (at - when).total_seconds() / 60 <= c["max_age_min"]:
            continue
        if not (m.get("clouds") or m.get("cover")):
            continue                       # no sky sensor, or it is broken: not the same as clear
        lay = [[k["cover"], round(k["base"] * FT)] for k in m.get("clouds") or [] if k.get("cover") in SHARE and k.get("base") is not None]
        vis = str(m.get("visib") or "").replace("+", "")
        out.append({"id": m["icaoId"], "name": str(m.get("name") or m["icaoId"]).split(",")[0].split("/")[0].strip(), "at": iso(when), "x": round(x, 1), "y": round(y, 1),
                    "elev": round(float(m.get("elev") or 0)), "layers": lay, "clear": not lay, "vis_m": round(float(vis) * 1609.344) if vis.replace(".", "", 1).isdigit() else None,
                    "wx": m.get("wxString") or "", "auto": "AUTO" in str(m.get("rawOb", "")), "t_c": m.get("temp"), "w": [m.get("wdir") if isinstance(m.get("wdir"), (int, float)) else None, m.get("wspd")]})
    out.sort(key=lambda a: math.hypot(a["x"], a["y"]))
    seen = {a["id"]: a for a in reversed(out)}
    return sorted(seen.values(), key=lambda a: math.hypot(a["x"], a["y"]))[:c["most"]]


def depth_guess(thick: np.ndarray, kind: np.ndarray) -> np.ndarray:
    """How tall a cloud is when nobody measured its underside, metres. Water cloud: liquid grows with height, so its light
    thickness goes as height to the 5/3 (about 45 for 700 m); ice is thin stuff spread over a kilometre or more."""
    return np.where(kind == K.ICE, 700 + 900 * np.log1p(thick), 150 + 700 * (np.clip(thick, 0, 160) / 45) ** 0.6)


def bases(c: dict, cell_km: float, aps: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """The underside of each cell's cloud, metres, and whether an airport measured it. The nearest airport that has a layer under
    this top speaks for it; thin high ice keeps its own height, because a lower layer there is another cloud (`lower`)."""
    n = (c["top"].shape[0] - 1) // 2
    y, x = np.mgrid[n:-n - 1:-1, -n:n + 1] * cell_km
    base = np.maximum(c["top"] - depth_guess(c["thick"], c["kind"]), 60)
    said, far = np.zeros(base.shape, bool), np.full(base.shape, 60.0)
    deep = (c["kind"] != K.ICE) | (c["thick"] > 12)
    for a in aps:
        lay = [h + a["elev"] for s, h in a["layers"] if SHARE[s] >= 0.4]
        if not lay:
            continue
        d = np.hypot(x - a["x"], y - a["y"])
        h = np.full(base.shape, np.nan)
        for v in sorted(lay, reverse=True):
            h = np.where(v < c["top"] - 100, v, h)
        ok = deep & np.isfinite(h) & (d < far)
        base, said, far = np.where(ok, h, base), said | ok, np.where(ok, d, far)
    return base, said


def stand(c: dict, cell_km: float, aps: list[dict], prof: dict | None, rain: dict | None, cfg: dict) -> tuple[np.ndarray, dict | None]:
    """Where the clouds stand: the underside of the cloud the satellite sees (m), and the layers under it (bb.minute.skyunder), None
    while the model's cloud isn't there. Thin cloud keeps its own depth; the airports' say for deep cloud is `bases`."""
    old, _ = bases(c, cell_km, aps)
    if prof is None:
        return old, None
    own = np.maximum(c["top"] - depth_guess(c["thick"], c["kind"]), 60)
    echo = None if rain is None or rain["top"] is None or rain["top"].shape != c["top"].shape else np.where(rain["dbz"] > 5, rain["top"], np.nan)
    return skyunder.share_out(c, cell_km, prof, aps, echo, own, SHARE, cfg["under"], prof["cell_km"])


def lower(c: dict, cell_km: float, aps: list[dict]) -> dict | None:
    """A cloud layer the nearest airport has well under the cloud the satellite sees: the satellite can't place it."""
    if not aps or math.hypot(aps[0]["x"], aps[0]["y"]) > 30:
        return None
    a, o = aps[0], K.over(c, cell_km, 12)
    if not a["layers"] or not o.get("cover") or not o.get("top_m") or o["thick"] > 12:
        return None
    lay = [(SHARE[s], h + a["elev"]) for s, h in a["layers"] if h + a["elev"] < o["top_m"] - depth_guess(np.array(o["thick"]), np.array(K.ICE if o["ice"] else K.WATER)) - 1200]
    return {"share": max(s for s, _ in lay), "base_m": round(min(h for s, h in lay)), "from": a["name"]} if lay else None


def near_grid(g: np.ndarray, box: R.Box, half_km: float, cell_km: float) -> np.ndarray:
    """A radar crop on the look's own cells: the pixel each cell's middle falls in."""
    n = round(half_km / cell_km)
    k = np.arange(-n, n + 1) * cell_km
    j = np.clip(np.rint(k / box.km[0]).astype(int) + box.half_rows, 0, g.shape[0] - 1)
    i = np.clip(np.rint(k / box.km[1]).astype(int) + box.half_cols, 0, g.shape[1] - 1)
    return g[np.ix_(j, i)]


def newest(product: str, at: dt.datetime, minutes: float, get):
    ks = R.listing(product, at - dt.timedelta(minutes=minutes), at, get)
    return list(ks.items())[-1] if ks else (None, None)


def falling(lat: float, lon: float, at: dt.datetime, cfg: dict, get, scan: dict | None = None) -> dict | None:
    """Radar near `at`: {at, dbz, snow, top (m), strikes}; None where the national radar doesn't reach. `scan` is the
    alert program's own latest, so nothing is read twice."""
    if not R.covered(lat, lon, 50):
        return None
    half, cell = cfg["grids"]["near"]["half_km"], cfg["grids"]["near"]["cell_km"]
    box = R.Box(lat, lon, math.ceil(half / 1.1) + 2, math.ceil(half / (1.112 * math.cos(math.radians(lat)))) + 2)
    pick = lambda prod, fill, mins=10: (lambda t, k: (t, R.crop(R.decode(get(f"{R.BUCKET}/{k}")), box, fill)) if k else (None, None))(*newest(prod, at, mins, get))
    if scan:
        cut = lambda g: g[(g.shape[0] - 1) // 2 - box.half_rows:(g.shape[0] - 1) // 2 + box.half_rows + 1, (g.shape[1] - 1) // 2 - box.half_cols:(g.shape[1] - 1) // 2 + box.half_cols + 1]
        t, z, f = scan["t"], cut(scan["z"]), cut(scan["f"])
    else:
        (t, z), (_, f) = pick(R.HSR, -999.0), pick(R.FLAG, R.NO_COVER)
    if z is None or f is None:
        return None
    e = R.echo(z, f)
    wet = np.nan_to_num(e, nan=R.NO_ECHO) > 5
    out = {"at": t, "dbz": near_grid(np.where(wet, e, -99.0), box, half, cell), "snow": near_grid(f == R.SNOW, box, half, cell), "top": None, "strikes": []}
    if wet.any():
        _, top = pick(ECHO_TOP, -999.0)
        if top is not None:
            out["top"] = near_grid(np.where(top > 0, top * 1000, np.nan), box, half, cell)
    _, s = pick(L.STRIKES, L.fill(L.STRIKES))
    if s is not None:
        yy, xx = L.offsets(s.shape, box.km)
        jj, ii = np.nonzero(s > 0)
        order = np.argsort(np.hypot(yy[jj, 0], xx[0, ii]))[:60]
        out["strikes"] = [[round(float(xx[0, ii[k]]), 1), round(float(-yy[jj[k], 0]), 1)] for k in order]
    return out


# in words -----------------------------------------------------------------------------------------------------------
def feet(m: float) -> str:
    f = m / FT
    return f"{round(f, -3 if f >= 10000 else -2):,.0f} feet"


def toward(x: float, y: float) -> str:
    return POINTS[int((math.degrees(math.atan2(x, y)) % 360 + 22.5) // 45) % 8]


def said_time(t: dt.datetime, tz: str) -> str:
    from zoneinfo import ZoneInfo
    q = t.astimezone(ZoneInfo(tz))
    return f"{q.hour % 12 or 12}:{q.minute:02d} {'am' if q.hour < 12 else 'pm'}"


def kind_words(over: dict) -> str:
    t, m = over["thick"], over["top_m"]
    how = "thin" if t < 1.5 else "thick" if t > 12 else ""
    lvl = "low" if m < 2000 else "mid-level" if m < 6000 else "high" if over["ice"] and t < 12 or t < 6 else "deep"
    return " ".join(w for w in (how if lvl != "deep" else "", lvl, "cloud") if w)


def sun_words(t: float) -> str:
    return "Thin enough for the sun to shine through." if t < 2 else "The sun is a pale disk through it, or a bright patch." if t < 7 else "Thick enough to hide the sun."


def miles(a: dict) -> int:
    return max(1, round(math.hypot(a["x"], a["y"]) / 1.609344))


def share_words(share: float) -> str:
    return "solid cloud" if share >= 0.9 else "broken cloud" if share >= 0.7 else "scattered cloud" if share >= 0.4 else "a few clouds"


def unlike(over: dict, aps: list[dict]) -> str | None:
    """The satellite sees little or no cloud, and the nearest airport reports a sky mostly or wholly covered: say so."""
    if not aps or math.hypot(aps[0]["x"], aps[0]["y"]) > 30 or over["cover"] >= 0.6:
        return None
    a = aps[0]
    lay = [(h + a["elev"], SHARE[s]) for s, h in a["layers"] if SHARE[s] >= 0.7]
    return f"But {a['name']}, {miles(a)} mile{'s' if miles(a) > 1 else ''} away, reports {share_words(max(s for _, s in lay))} at {feet(min(lay)[0])}." if lay else None


def words(near: dict, cell_km: float, over: dict, low: dict | None, aps: list[dict], rain: dict | None, sun_up: bool, said_base: float | None, tz: str = "UTC") -> dict:
    """The headline and what it rests on. Every number is measured; a thing nobody measured isn't given one."""
    if over.get("cover") is None:
        return {"line": "The satellite has no look at your sky right now.", "more": []}
    cov, more = over["cover"], []
    if cov < 0.1:
        line = "The satellite sees no cloud overhead."
        away = np.isfinite(near["top"])
        if away.any():
            n = (away.shape[0] - 1) // 2
            j, i = np.nonzero(away)
            d = np.hypot(j - n, i - n) * cell_km
            q = int(d.argmin())
            more.append(f"The nearest cloud is about {max(1, round(float(d[q]) / 1.609344))} miles to the {toward(i[q] - n, n - j[q])}.")
    else:
        name = kind_words(over)
        name = name[0].upper() + name[1:]
        line = f"{name} {'overhead' if cov >= 0.9 else 'over most of your sky' if cov >= 0.6 else 'over part of your sky'}, tops near {feet(over['top_m'])}."
        if sun_up:
            more.append(sun_words(over["thick"]))
    if cov < 0.6 and not sun_up:
        more.insert(0, "At night it can miss thin high cloud.")
    if said_base is not None and cov >= 0.1:
        a = next(q for q in aps if any(SHARE[s] >= 0.4 for s, _ in q["layers"]))
        more.append(f"{a['name']}{f', {miles(a)} miles away,' if math.hypot(a['x'], a['y']) > 15 else ''} measures the underside at {feet(said_base)}.")
    if not low and (but := unlike(over, aps)):
        more.insert(0, but)
    if not near["seen"].all():
        more.append(f"About {max(1, round(100 * (1 - near['seen'].mean())))}% of the block seen from above is outside the satellite's picture. It is drawn without cloud.")
    if low:
        more.append(f"{low['from']} also has {share_words(low['share'])} lower down, at {feet(low['base_m'])}. The satellite can't see where under the cloud above it.")
    if rain is not None:
        n = (rain["dbz"].shape[0] - 1) // 2
        here = rain["dbz"][n - 1:n + 2, n - 1:n + 2]
        if (here > 5).any():
            z = float(here.max())
            kind = "snow" if rain["snow"][n - 1:n + 2, n - 1:n + 2][here > 5].mean() > 0.5 else "rain"
            more.insert(0, f"Radar shows {'light' if z < (20 if kind == 'snow' else 30) else 'heavy' if z >= (32 if kind == 'snow' else 45) else 'moderate'} {kind} over you.")
        if rain["strikes"]:
            x, y = rain["strikes"][0]
            more.insert(0, f"Lightning struck {max(1, round(math.hypot(x, y) / 1.609344))} miles to the {toward(x, y)}, in the 5 minutes to {said_time(rain['at'], tz)}.")
    return {"line": line, "more": more}


# the document -------------------------------------------------------------------------------------------------------
def sun_height(at: dt.datetime, lat: float, lon: float) -> float:
    d = (at - dt.datetime(2000, 1, 1, 12, tzinfo=UTC)).total_seconds() / 86400
    g = math.radians(357.529 + 0.98560028 * d)
    q = 280.459 + 0.98564736 * d
    lam, e = math.radians(q + 1.915 * math.sin(g) + 0.02 * math.sin(2 * g)), math.radians(23.439)
    dec, ra = math.asin(math.sin(e) * math.sin(lam)), math.atan2(math.cos(e) * math.sin(lam), math.cos(lam))
    ha = math.radians((280.46062 + 360.98564737 * d + lon) % 360) - ra
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)))


def drawn_thick(depth: np.ndarray) -> np.ndarray:
    """How thick to light a layer nobody could measure is drawn: `depth_guess` for water cloud, the other way round."""
    return np.clip(45 * (np.maximum(depth, 0) / 700) ** (5 / 3), 6, 60)


def under_grid(under: dict, half_km: float, cfg: dict) -> dict:
    lay = {}
    for k in ("", "2"):
        t, b = under[f"top{k}"], under[f"base{k}"]
        dry = np.isnan(t)
        lay |= {f"top{k}": K.top_byte(t, cfg), f"base{k}": np.where(dry, 0, K.top_byte(np.where(dry, 0, b), cfg)),
                f"thick{k}": np.where(dry, 0, np.maximum(1, K.thick_byte(drawn_thick(np.where(dry, 0, t - b)))))}
    return {"half_km": half_km, **K.pack(lay)}


def guess_words(stack: list[tuple[float, float]], over: dict, prof: dict | None, cfg: dict) -> str | None:
    """What stands under the top the satellite sees, said as the estimate it is; None where the satellite sees through."""
    if over.get("cover") is None or over["cover"] < 0.6 or over.get("thick", 0) < cfg["under"]["see_through"]:
        return None
    if prof is None or not stack:
        return "The satellite can't see below the cloud's top, so its depth here is a rough guess."
    b = feet(stack[-1][0])
    say = f"cloud down to {b}" if stack[-1][0] > 150 else "cloud nearly down to the ground"
    rest = [f"{feet(lo).removesuffix(' feet')} to {feet(hi)}" for lo, hi in reversed(stack[:-1])]
    if rest:
        say += f", then {'a layer' if len(rest) == 1 else 'layers'} at {' and '.join(rest)}"
    return f"Estimated below: {say}."


def cloud_layers(c: dict, cell_km: float, aps: list[dict], cfg: dict, base: np.ndarray | None = None) -> tuple[dict, np.ndarray]:
    old, said = bases(c, cell_km, aps)
    base = old if base is None else base
    return {"top": K.top_byte(c["top"], cfg), "base": np.where(np.isnan(c["top"]), 0, K.top_byte(np.where(np.isnan(c["top"]), 0, base), cfg)),
            "thick": np.where(np.isnan(c["top"]), 0, np.maximum(1, K.thick_byte(c["thick"])))}, said


def document(look: dict, spot: dict, aps: list[dict], rain: dict | None, cfg: dict, prof: dict | None = None) -> dict:
    g = cfg["grids"]
    near, cell = look["near"], g["near"]["cell_km"]
    base, under = stand(near, cell, aps, prof and prof["near"], rain, cfg)
    far_base, far_under = stand(look["far"], g["far"]["cell_km"], aps, prof and prof["far"], None, cfg)
    layers, said = cloud_layers(near, cell, aps, cfg, base)
    over = K.over(near, cell, cfg["over"]["km"])
    n = (said.shape[0] - 1) // 2
    low = lower(near, cell, aps)
    sun = sun_height(look["at"], spot["lat"], spot["lon"])
    under_said = next((h + a["elev"] for a in aps if a["layers"] for s, h in a["layers"] if SHARE[s] >= 0.4), None) if said[n, n] and not low else None
    out = {"kind": "sky", "v": 1, "place": spot["place"], "lat": spot["lat"], "lon": spot["lon"], "tz": spot["tz"], "at": iso(look["at"]), "sat": look["sat"],
           "top_max_m": cfg["top_max_m"], "thick_max": K.THICK_MAX, "sun_deg": round(sun, 1), "over": over, "low": low, "base_said": bool(said[n, n]),
           "near": {"half_km": g["near"]["half_km"], **K.pack(layers)}, "far": {"half_km": g["far"]["half_km"], **K.pack(cloud_layers(look["far"], g["far"]["cell_km"], aps, cfg, far_base)[0])},
           "airports": aps, "words": words(near, cell, over, low, aps, rain, sun > 0, under_said, spot["tz"])}
    if under is not None:
        out["under"] = {"run": iso(prof["run"]), "valid": iso(prof["valid"]), **under_grid(under, cfg["model"]["near"]["half_km"], cfg)}
        out["far_under"] = under_grid(far_under, cfg["model"]["far"]["half_km"], cfg)
    stack = skyunder.column(under, base, near)
    guess = guess_words(stack, over, prof, cfg)
    if len(stack) > 1:
        out["low"] = None                 # it stands in `under`, drawn at its own height
    if guess:
        out["words"]["guess"] = guess
    vis = next((a["vis_m"] for a in aps if a.get("vis_m")), None)
    if vis:
        out["vis_m"] = vis
    if "photo" in look and sun > cfg["photo"]["min_sun_deg"]:
        out["photo"] = {"half_km": cfg["photo"]["half_km"], **K.pack({"red": np.rint(255 * np.sqrt(np.clip(np.nan_to_num(look["photo"]), 0, 1.2) / 1.2)).astype(np.uint8)})}
    if rain is not None:
        lay = {"dbz": np.where(rain["dbz"] > 5, np.clip(np.rint(rain["dbz"] * 3), 1, 255), 0), "snow": rain["snow"].astype(np.uint8)}
        if rain["top"] is not None:
            lay["top"] = K.top_byte(rain["top"], cfg)
        wet = bool((rain["dbz"] > 5).any())
        out["rain"] = {"at": iso(rain["at"]), "strikes": rain["strikes"], "wet": wet, **({"half_km": g["near"]["half_km"], **K.pack(lay)} if wet else {})}
    return out


def opened(g: dict, cfg: dict) -> dict:
    """A packed grid of a look as the numbers it was made from, to within its bytes."""
    q = K.unpack(g)
    top = np.where(q["top"] == 0, np.nan, q["top"] / 255 * cfg["top_max_m"])
    return {"top": top, "thick": np.expm1(q["thick"] / 255 * math.log1p(K.THICK_MAX)), "kind": np.where(np.isnan(top), K.CLEAR, np.where(np.nan_to_num(top) > 6000, K.ICE, K.WATER))}


def deepen(look: dict, prof: dict | None, cfg: dict) -> dict:
    """A finished look with what stands under its tops put in, for a look made without it (the hourly run's way)."""
    if not look.get("near") or not look.get("far") or look.get("under"):
        return look
    aps, out = look.get("airports") or [], {**look, "words": dict(look["words"])}
    near = opened(look["near"], cfg)
    base = near["top"]
    under = None
    if prof is not None:
        rain, g = None, look.get("rain") or {}
        if g.get("gz") and "top" in g["n"]:
            q = K.unpack(g)
            rain = {"dbz": q["dbz"] / 3.0, "top": np.where(q["top"] == 0, np.nan, q["top"] / 255 * cfg["top_max_m"])}
        for k, r in (("near", rain), ("far", None)):
            c = opened(look[k], cfg)
            b, u = stand(c, cfg["grids"][k]["cell_km"], aps, prof[k], r, cfg)
            lay = {**K.unpack(look[k])}
            lay["base"] = np.where(np.isnan(c["top"]), 0, K.top_byte(np.where(np.isnan(c["top"]), 0, b), cfg))
            out[k] = {**{q: v for q, v in look[k].items() if q not in ("n", "gz")}, **K.pack(lay)}
            if k == "near":
                base, under = b, u
                out["under"] = {"run": iso(prof["run"]), "valid": iso(prof["valid"]), **under_grid(u, cfg["model"]["near"]["half_km"], cfg)}
            else:
                out["far_under"] = under_grid(u, cfg["model"]["far"]["half_km"], cfg)
    stack = skyunder.column(under, base, near)
    if len(stack) > 1:
        out["low"] = None
    guess = guess_words(stack, look["over"], prof, cfg)
    if guess:
        out["words"]["guess"] = guess
    return out


def make(spot: dict, at: dt.datetime, cfg: dict, get, get_range, scan: dict | None = None, prof: dict | None = None, kept: dict | None = None) -> dict:
    """The whole look, with the model's cloud by height (`prof`) under the tops when it is at hand. `kept` holds the last airport
    reports (`aps`) between looks: their service refuses, or answers with nothing, now and then. The satellite is a must; an airport or radar that doesn't answer is left out and named in `missing`."""
    look = K.look(spot["lat"], spot["lon"], at, cfg, get, get_range)
    missing, aps, rain = [], [], None
    try:
        aps = airports(spot["lat"], spot["lon"], at, cfg, get)
    except Exception:  # noqa: BLE001
        missing.append("airports")
    if kept is not None:
        still = [a for a in kept.get("aps", []) if (at - dt.datetime.fromisoformat(a["at"].replace("Z", "+00:00"))).total_seconds() <= 60 * cfg["airports"]["max_age_min"]]
        if not aps and still:
            aps, missing = still, []
        kept["aps"] = aps
    try:
        rain = falling(spot["lat"], spot["lon"], at, cfg, get, scan)
        if rain is None and R.covered(spot["lat"], spot["lon"], 50):
            missing.append("radar")
    except Exception:  # noqa: BLE001 - nor a radar file that won't open
        missing.append("radar")
    return {**document(look, spot, aps, rain, cfg, prof), "missing": missing}


def main(argv: list[str] | None = None) -> int:
    import yaml
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for k in ("--lat", "--lon"):
        ap.add_argument(k, type=float, required=True)
    ap.add_argument("--tz", default="America/New_York")
    ap.add_argument("--place", default="Here")
    ap.add_argument("--at")
    ap.add_argument("--out", required=True)
    ap.add_argument("--plain", action="store_true", help="without the model's cloud under the tops")
    a = ap.parse_args(argv)
    from bb.minute.service import _get_range
    cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "minute.yaml").read_text())["sky"]
    at = dt.datetime.fromisoformat(a.at.replace("Z", "+00:00")) if a.at else dt.datetime.now(UTC)
    d = make({"place": a.place, "lat": a.lat, "lon": a.lon, "tz": a.tz}, at, cfg, R.http_get, _get_range, prof=None if a.plain else skyunder.fetch({"lat": a.lat, "lon": a.lon}, at, cfg, _get_range, 60))
    Path(a.out).write_text(json.dumps(d))
    print(json.dumps({**{k: d[k] for k in ("place", "at", "sat", "over", "low", "base_said", "sun_deg", "words", "missing")}, "kb": round(Path(a.out).stat().st_size / 1024), "airports": [[q["name"], q["layers"], q["wx"]] for q in d["airports"]]}, indent=None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
