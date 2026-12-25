"""V7 The Storm Table: what the page draws for each way, taken from that way's middle run: its sea-level pressure, rain and snow
over a flat map around the place, on the model's own six-hour steps.

    bake(table, now) -> {"steps": [hours on the table's clock], "n", "km", "ways": [{"p", "r", "s"} | None]}"""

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


def one(fam: str, member: str, init: datetime, steps: list[int], flat: Flat, area: tuple, c: dict, get) -> dict:
    """{"p": hPa, "r": mm in six hours, "s": the share of it falling as snow} on the flat map, one layer a step."""
    every, stride = int(c["steps"]["every_h"]), int(c["sources"][fam].get("stride", 1))
    with ThreadPoolExecutor(int(c["workers"])) as pool:
        js = [(f, *j) for f, got in zip([steps[0] - every, *steps], pool.map(lambda f: jobs(fam, member, init, f, c, get), [steps[0] - every, *steps])) for j in got]
        read = dict(zip([(j[0], j[1]) for j in js], pool.map(lambda j: (j[2], flat(*stormtrack.decode(grib.fetch_one((j[3], j[4]), get), area, stride))), js)))
    p, r, s = [], [], []
    for f in steps:
        p.append(read[(f, "p")][1] / 100)
        hours, water = read[(f, "r")]
        if hours > every:                    # counted from the run's start: take away what had fallen a step ago
            water = water - read[(f - every, "r")][1]
        elif hours != every:
            raise ValueError(f"{fam} step {f}: {hours} h of water, not {every}")
        r.append(np.maximum(0, water * (1000 if fam == "ecmwf" else 1)))
        air = (read[(f, "t")][1] + read[(f - every, "t")][1]) / 2 - 273.15
        s.append(np.clip((1.6 - air) / 1.2, 0, 1))
    return {"p": np.stack(p), "r": np.stack(r), "s": np.stack(s)}


def pack(q: dict) -> dict:
    """Pressure as hundredths of a hPa from 1000, water as 28 times its square root (mm), the snow share as a byte."""
    b = lambda a: base64.b64encode(a.tobytes()).decode()
    return {"p": b(np.rint((q["p"] - 1000) * 100).astype("<i2")), "r": b(np.rint(np.clip(np.sqrt(q["r"]) * 28, 0, 255)).astype("u1")),
            "s": b(np.rint(q["s"] * 255).astype("u1"))}


def bake(table: dict, get=None) -> dict:
    """Each way's middle run."""
    out, draw = _drawer(table, get)
    return out | {"ways": [q.get("middle") and draw(q["middle"], q["name"]) or None for q in table["ways"]]}


def models(table: dict, get=None, left=lambda: True) -> dict | None:
    """The same for each centre's own middle run of a way, for the page's model switch: {"by": {centre: [one a way, None where the way's
    own picture will do or too few of its runs go that way]}}. `left`: is there time for another? `short` when there wasn't."""
    from bb import stormcone
    out, draw = _drawer(table, get)
    by: dict = {}
    for i, q in enumerate(table["ways"]):
        for fam, k in (q.get("by") or {}).items():
            row = by.setdefault(fam, [None] * len(table["ways"]))
            if k["runs"] < stormcone.cfg()["least_runs"] or not k.get("middle") or k["middle"] == q["middle"]:
                continue
            if not left():
                out["short"] = True
                continue
            row[i] = draw(k["middle"], f"{q['name']}, {fam}")
    return out | {"by": by} if any(x for row in by.values() for x in row) or out.get("short") else None


def _drawer(table: dict, get):
    """(what every document of fields says, a function that reads one run's)."""
    c, get = stormtrack.cfg(), get or natens._fetch
    d, every = c["fields"], int(c["steps"]["every_h"])
    t0, runs = cards.parse_utc(table["start_utc"], "start"), {r["model"]: cards.parse_utc(r["cycle_utc"], "cycle") for r in table["model_runs"]}
    a, b = ((cards.parse_utc(x, "window") - t0).total_seconds() / 3600 for x in table["window_utc"])
    steps = [h for h in range(int(a // every) * every, int(b // every) * every + 1, every) if h >= every][: int(d["most_steps"])]
    flat, area = Flat(table["lat"], table["lon"], int(d["cells"]), float(d["km"])), stormtrack.box(table["lat"], table["lon"], c)
    gaps: list[str] = []

    def draw(middle, name: str) -> dict | None:
        fam, member = middle
        add = round((runs[fam] - t0).total_seconds() / 3600)
        g = ens.with_mirrors(get, ens.mirror_bases("ecmwf", runs[fam])) if fam == "ecmwf" else get
        try:
            return pack(one(fam, member, runs[fam], [h - add for h in steps], flat, area, c, g))
        except net.Throttled:
            raise
        except (OSError, KeyError, ValueError) as x:      # a way without a picture still has its words and its path
            gaps.append(f"{name}: no map ({type(x).__name__}: {x})"[:160])
            return None
    return {"steps": steps, "n": int(d["cells"]), "km": d["km"], "gaps": gaps}, draw
