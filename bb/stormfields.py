"""V7 The Storm Table: what the page draws for each way, taken from that way's middle run: its sea-level pressure, rain and snow
over a flat map around the place, on the model's own six-hour steps.

    bake(table, now) -> {"steps": [hours on the table's clock], "n", "km", "ways": [{"p", "r", "s"} | None], "missing": pictures there should have been}"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

from bb import cards, ens, grib, natens, net, stormland, stormtrack

WANT = {"ecmwf": {"msl": "p", "tp": "r", "2t": "t"}, "gefs": {"PRMSL": "p", "APCP": "r", "TMP": "t"}, "geps": {"PRMSL": "p", "APCP": "r", "TMP": "t"}}


def span(acc: str) -> int:
    """How many hours of water a message holds: '114-120 hour acc fcst' is 6, '0-5 day acc fcst' 120."""
    a, b = acc.split()[0].split("-")
    return (int(b) - int(a)) * (24 if acc.split()[1].startswith("day") else 1)


def jobs(fam: str, member: str, init: datetime, f: int, c: dict, get) -> list[tuple]:
    """[(what, hours of water, url, byte range)] of one run's fields at one step."""
    out = []
    if fam == "ecmwf":
        u = ens.url("ecmwf", init, f, base=ens.mirror_bases("ecmwf", init)[0])
        for r in ens.parse_ecmwf_index(get(u.replace(".grib2", ".index"), None).decode()):
            if r.get("param") in WANT[fam] and f"{r['type']}{int(r.get('number', 0)):02d}" == member:
                off = int(r["_offset"])
                out.append((WANT[fam][r["param"]], f, u, grib.IdxEntry(0, off, off + int(r["_length"]) - 1, r["date"], r["param"], "sfc", r["step"], "")))
        return out
    u = stormtrack.url(fam, init, member, f, c)
    for e in grib.parse_idx(get(u + ".idx", None).decode()):
        if e.var in WANT[fam] and (e.var != "TMP" or e.level == "2 m above ground"):
            out.append((WANT[fam][e.var], span(e.forecast) if e.var == "APCP" else 0, u, e))
    return out


def messages(fam: str, member: str, init: datetime, f: int, c: dict, get, raw=None) -> dict[str, tuple[int, bytes]]:
    """{what"""
    if fam == "geps" and c["sources"]["geps"].get("cut_all"):
        try:
            got = {k: v for m in natens.split_messages(get(c["sources"]["geps"]["cut_all"].format(mem=member, f3=f"{f:03d}", ymd=f"{init:%Y%m%d}", hh=f"{init:%H}"), None)) for k, v in [_what(m)] if k}
            if {"p", "t"} <= got.keys() and ("r" in got or not f):
                return got
        except net.Throttled:
            raise
        except OSError:
            pass
    js = jobs(fam, member, init, f, c, get)
    got = {}
    if fam == "ecmwf" and raw:
        got = stormtrack.together([(w, hours, u, e) for w, hours, u, e in js], c, raw, lambda m: m)
    return {w: (hours, got.get((w, hours)) or grib.fetch_one((u, e), get)) for w, hours, u, e in js}


def _what(msg: bytes) -> tuple[str | None, tuple[int, bytes]]:
    """(p, r or t, (hours of water, the message)) of a message the server cut out for us."""
    import eccodes
    h = eccodes.codes_new_from_message(msg)
    try:
        k = {(0, 3, 1): "p", (0, 1, 8): "r", (0, 0, 0): "t"}.get(tuple(eccodes.codes_get(h, q, int) for q in ("discipline", "parameterCategory", "parameterNumber")))
        a, _, b = eccodes.codes_get(h, "stepRange", str).partition("-")
        return k, (int(b) - int(a) if b else 0, msg)
    finally:
        eccodes.codes_release(h)


def remember(get):
    """A getter that keeps the weather centres' index files (ECMWF's are 2 MB a step, the same for all its runs) while this process lives."""
    kept: dict[str, bytes] = {}

    def fetch(url: str, rng: str | None = None) -> bytes:
        if rng or not url.endswith(".index"):
            return get(url, rng)
        if url not in kept:
            kept[url] = get(url, rng)
        return kept[url]
    return fetch


class Flat:
    """Reads a latitude-longitude field onto the flat map (bilinear in space)."""

    def __init__(self, lat: float, lon: float, n: int, km: float):
        side = np.linspace(-km / 2, km / 2, n)
        self.la, self.lo = stormland.unproject(side[None, :], side[::-1, None], lat, lon)

    def __call__(self, lats, lons, v):
        y = np.clip((lats[0] - self.la) / (lats[0] - lats[1]), 0, len(lats) - 1.001)
        x = np.clip((self.lo - lons[0]) / (lons[1] - lons[0]), 0, len(lons) - 1.001)
        j, i = y.astype(int), x.astype(int)
        a, b = y - j, x - i
        return (v[j, i] * (1 - b) + v[j, i + 1] * b) * (1 - a) + (v[j + 1, i] * (1 - b) + v[j + 1, i + 1] * b) * a


def source(fam: str, init: datetime, f: int, c: dict) -> tuple[datetime, int]:
    """(run, step) that a six-hour field `f` hours after `init` is read from."""
    every = int(c["steps"]["every_h"])
    if f >= every:
        return init, f
    t = init + timedelta(hours=f)
    run = t - timedelta(hours=every)
    while run.hour not in c["sources"][fam]["cycles"]:
        run -= timedelta(hours=1)
    return run, round((t - run).total_seconds() / 3600)


def reach(fam: str, init: datetime, c: dict) -> int:
    """The last step this run has."""
    return int((c["sources"][fam].get("ends_h") or {}).get(init.hour, 10**6))


def one(fam: str, member: str, init: datetime, steps: list[int], flat: Flat, area: tuple, c: dict, get, raw=None) -> dict:
    """{"p": hPa, "r": mm in six hours, "s": the share of it falling as snow} on the flat map, one layer a step."""
    every, stride = int(c["steps"]["every_h"]), int(c["sources"][fam].get("stride", 1))
    src = [source(fam, init, f, c) for f in steps]
    files = list(dict.fromkeys(q for run, f in src for q in ((run, f - every), (run, f))))
    with ThreadPoolExecutor(int(c["workers"])) as pool:
        got = zip(files, pool.map(lambda q: messages(fam, member, q[0], q[1], c, get, raw), files))
        js = [(q, w, hours, msg) for q, by in got for w, (hours, msg) in by.items() if q in src or w != "p"]
        read = dict(zip([(j[0], j[1]) for j in js], pool.map(lambda j: (j[2], flat(*stormtrack.decode(j[3], area, stride))), js)))
    p, r, s = [], [], []
    for run, f in src:
        q, before = (run, f), (run, f - every)
        p.append(read[(q, "p")][1] / 100)
        hours, water = read[(q, "r")]
        if hours > every:                    # counted from the run's start: take away what had fallen a step ago
            water = water - read[(before, "r")][1]
        elif hours != every:
            raise ValueError(f"{fam} step {f}: {hours} h of water, not {every}")
        r.append(np.maximum(0, water * (1000 if fam == "ecmwf" else 1)))
        air = (read[(q, "t")][1] + read[(before, "t")][1]) / 2 - 273.15
        s.append(np.clip((1.6 - air) / 1.2, 0, 1))
    return {"p": np.stack(p), "r": np.stack(r), "s": np.stack(s)}


def pack(q: dict) -> dict:
    """Pressure as hundredths of a hPa from 1000, water as 28 times its square root (mm), the snow share as a byte."""
    b = lambda a: base64.b64encode(a.tobytes()).decode()
    return {"p": b(np.rint((q["p"] - 1000) * 100).astype("<i2")), "r": b(np.rint(np.clip(np.sqrt(q["r"]) * 28, 0, 255)).astype("u1")),
            "s": b(np.rint(q["s"] * 255).astype("u1"))}


def bake(table: dict, get=None) -> dict:
    """Each way's middle run."""
    out, draw, can = _drawer(table, get)
    ways = [q.get("middle") and draw(q["middle"], q["name"]) or None for q in table["ways"]]
    return out | {"ways": ways, "missing": sum(bool(q.get("middle")) and not w and can(q["middle"][0]) for q, w in zip(table["ways"], ways))}


def models(table: dict, get=None, left=lambda fam=None: True, have: dict | None = None) -> dict | None:
    """The same for each centre's own middle run of a way, for the page's model switch: {"by": {centre: [one a way, None where the way's
    own picture will do or none of its runs go that way]}}. `left(centre)`: is there time for one of its pictures? The quick centres are
    drawn first, and ways with too few runs for a cone last. `short` when there wasn't time for all;
    given back as `have`, only what is missing is drawn. `missing`: how many there should have been and aren't."""
    from bb import stormcone
    out, draw, can = _drawer(table, get)
    by: dict = have["by"] if have else {f: [None] * len(table["ways"]) for q in table["ways"] for f in q.get("by") or {}}
    cost = lambda fam: stormtrack.cfg()["sources"][fam].get("draw_s", 0)                    # noqa: E731
    want = [(k["runs"] < stormcone.cfg()["least_runs"], cost(fam), i, fam, k["middle"]) for i, q in enumerate(table["ways"])
            for fam, k in (q.get("by") or {}).items() if k.get("middle") and k["middle"] != q["middle"] and not by[fam][i]]
    for _, _, i, fam, middle in sorted(want, key=lambda q: q[:3]):
        if not left(fam):
            out["short"] = True
            continue
        by[fam][i] = draw(middle, f"{table['ways'][i]['name']}, {fam}")
    out["missing"] = sum(not by[fam][i] and can(fam) for _, _, i, fam, _ in want)
    return out | {"by": by} if any(x for row in by.values() for x in row) or out["missing"] else None


def _drawer(table: dict, get):
    """(what every document of fields says, a function that reads one run's, whether a centre's run reaches the storm at all)."""
    c, get = stormtrack.cfg(), get or natens._fetch
    d, every = c["fields"], int(c["steps"]["every_h"])
    t0, runs = cards.parse_utc(table["start_utc"], "start"), {r["model"]: cards.parse_utc(r["cycle_utc"], "cycle") for r in table["model_runs"]}
    a, b = ((cards.parse_utc(x, "window") - t0).total_seconds() / 3600 for x in table["window_utc"])
    steps = [h for h in range(int(a // every) * every, int(b // every) * every + 1, every)][: int(d["most_steps"])]
    flat, area = Flat(table["lat"], table["lon"], int(d["cells"]), float(d["km"])), stormtrack.box(table["lat"], table["lon"], c)
    gaps: list[str] = []

    add_ = lambda fam: round((runs[fam] - t0).total_seconds() / 3600)                         # noqa: E731
    reached = lambda fam: [h for h in steps if h - add_(fam) <= reach(fam, runs[fam], c)]    # noqa: E731

    def draw(middle, name: str) -> dict | None:
        """One run's fields. Steps past the run's end are blank, and `to` is the last hour it has: the page fades out there and says so."""
        fam, member = middle
        add, has = add_(fam), reached(fam)
        g = ens.with_mirrors(get, ens.mirror_bases("ecmwf", runs[fam])) if fam == "ecmwf" else get
        if not has:
            gaps.append(f"{name}: no map (its run ends before the storm)")
            return None
        try:
            q, more = one(fam, member, runs[fam], [h - add for h in has], flat, area, c, g, get if fam == "ecmwf" else None), len(steps) - len(has)
            if more:
                q = {k: np.concatenate([v, np.repeat(v[-1:] if k == "p" else 0 * v[-1:], more, 0)]) for k, v in q.items()}
            return pack(q) | ({"to": has[-1]} if more else {})
        except net.Throttled:
            raise
        except (OSError, KeyError, ValueError) as x:      # a way without a picture still has its words and its path
            gaps.append(f"{name}: no map ({type(x).__name__}: {x})"[:160])
            return None
    return {"steps": steps, "n": int(d["cells"]), "km": d["km"], "gaps": gaps}, draw, lambda fam: bool(reached(fam))
