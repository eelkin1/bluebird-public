"""The chance of freezing rain at a town, live (level D2, part 3; ops/prereg/d2-ice.md, bb.townice).

The American and European members' water that freezes on the ground, averaged half and half and put through the tested curve. It
answers only the lines that passed their test (0.10 in or more; any freezing rain, 0.01 in, missed by a hair), up to the days that passed. It is the number
where there was none, and half of it where the Weather Service's own ice odds reach the window. Used only when `config/events.yaml` town_ice is on and
`config/town_ice_fit.json` holds the fit; never at K-ville, never outside the lower 48.

    entry, why = icelive.entry(ev, now)
"""

from __future__ import annotations

import functools
import json
import math
from datetime import datetime, timedelta, timezone

import numpy as np

from bb import config, ens, events, grib, townice, townsnow, townlive, usmap

UTC = timezone.utc
LINES = {"any": 0.000254, "tenth": 0.00254}      # metres of ice: config/morningbrief.yaml asks these two
MEMBERS = {"ec": townsnow.EC_MEMBERS, "us": 31}   # as tested
STEP = {"ec": townsnow.EC_STEP, "us": townsnow.US_STEP}
SHORTEST, LONGEST = timedelta(hours=18), timedelta(hours=30)     # the test's day is 24 hours
JUDGED = 0.40
REACH_H = 144                                     # past it the European steps are 6 hours, which weren't tested
FEW = 20


def cfg() -> dict:
    return config.load("events").get("town_ice") or {}


@functools.lru_cache(maxsize=1)
def _fit() -> dict:
    p = config.ROOT / "config" / "town_ice_fit.json"
    return json.loads(p.read_text()) if p.exists() else {}


def line_of(ev: events.Event) -> str | None:
    """The tested line an event asks, or None."""
    return next((k for k, x in LINES.items() if abs(ev.threshold - x) < 2e-5 and k in _fit()), None) if ev.op in (">=", ">") else None


def wanted(ev: events.Event) -> str | None:
    if not cfg().get("enabled"):
        return "off"
    if ev.kind != "ice_total" or not _fit():
        return "no fit"
    if townlive.kville(ev.lat, ev.lon):
        return "K-ville has its own number"
    if usmap.state(ev.lat, ev.lon) is None:
        return "outside the lower 48"
    if line_of(ev) is None:
        return "any freezing rain just missed its test, so it has no number here; it is at least as likely as a tenth of an inch" if abs(ev.threshold - LINES["any"]) < 2e-5 \
            else "only a tenth of an inch passed its test" if "any" not in _fit() else "only any freezing rain and a tenth of an inch were tested"
    return None


def hours(init: datetime, a: datetime, b: datetime, step: int) -> list[int]:
    """The step ends covering the window, with the hour the first starts: a step counts when at least half of it is inside."""
    got = [f for f in range(step, REACH_H + 1, step)
           if (min(init + timedelta(hours=f), b) - max(init + timedelta(hours=f - step), a)) >= timedelta(hours=step / 2)]
    return [got[0] - step, *got] if got else []


def fields(src: str, own: bool) -> tuple:
    """What to download. The model's own type needs no temperatures, which halves a slow European download."""
    return (("tp", "ptype") if src == "ec" else ("tp", "ice")) if own else ("tp", "2t", "2d", "ptype") if src == "ec" else ("tp", "2t", "2d", "ice", "rain")


def jobs(src: str, init: datetime, fs: list[int], getter, base: str | None = None, own: bool = False) -> list[tuple]:
    """[(variable, hour, member), url, message entry]: the test's own fields (bb.townsnow), for one window."""
    out = []
    if src == "ec":
        us = [ens.url("ecmwf", init, f, base=base) for f in fs]
        for f, u, t in zip(fs, us, grib.fetch_text_many([u.replace(".grib2", ".index") for u in us], 8, getter)):
            rows = ens.parse_ecmwf_index(t)
            control = any(r.get("type") == "cf" for r in rows)
            for r in rows:
                m, p = int(r.get("number", 0)), r["param"]
                m = 0 if m == MEMBERS["ec"] and not control else m      # as the test filled it (bb.townsnow.ec_jobs)
                if m < MEMBERS["ec"] and p in fields("ec", own) and r.get("levtype") == "sfc":
                    o, n = int(r["_offset"]), int(r["_length"])
                    out.append(((p, f, m), u, grib.IdxEntry(0, o, o + n - 1, "", p, "", "", "")))
        return out
    files = [(i, f, ens.url("gefs", init, f, m)) for i, m in enumerate(ens._src("gefs")["members"]) for f in fs]
    for (i, f, u), t in zip(files, grib.fetch_text_many([u + ".idx" for _, _, u in files], 8, getter)):
        for e in grib.parse_idx(t):
            v = townsnow.US_VARS.get((e.var, e.level))
            if v not in fields("us", own) or (v in ("tp", "ice", "rain") and (f == fs[0] or not e.forecast.startswith(f"{f - 6}-{f} hour"))):
                continue
            out.append(((v, f, i), u, e))
    return out


def ice_mm(src: str, vals: dict, fs: list[int], ground: float, z: float, own: bool = False) -> dict:
    """{way: each member's mm of water frozen on the ground}, by the test's own code. A member missing anything is left out."""
    names = fields(src, own)
    need = {v: [f for f in fs if src == "ec" or v in ("2t", "2d") or f != fs[0]] for v in names}
    if fs[0] == 0 and src == "ec":                        # nothing has fallen at the start of the run
        for m in range(MEMBERS[src]):
            vals.setdefault(("tp", 0, m), 0.0)
            if ("ptype", 3, m) in vals:
                vals.setdefault(("ptype", 0, m), vals[("ptype", 3, m)])
    ms = [m for m in range(MEMBERS[src]) if all((v, f, m) in vals for v in names for f in need[v])]
    if len(ms) < FEW:
        return {}
    arr = {}
    for v in names:
        a = np.array([[[vals[(v, f, m)]] for m in ms] for f in need[v]], "f4")
        arr[f"{src}_{v}_1"] = a.astype("f2") if v in townsnow.FLAGS else np.round(a).astype("u1") if v == "ptype" else townsnow.pack(a, v, src)
    if own:                                               # not read, and not used for the model's own type
        n = len(fs) - (src == "us")
        arr |= {f"{src}_{v}_1": townsnow.pack(np.full((len(fs), len(ms), 1), 273.15, "f4"), v, src) for v in ("2t", "2d")}
        arr.setdefault(f"{src}_rain_1", np.zeros((n, len(ms), 1), "f2"))
    got = townice.member_ice(arr, src, 1, np.array([ground]), np.array([z]), 0)
    return {k: x[:, 0] for k, x in got.items() if k == "own" or not own}


def pull(ev: events.Event, now: datetime, g: dict, own: bool = False, getter=grib.http_get, decode=grib.point_value) -> tuple[dict, dict]:
    """({family: {way: mm by member}}, {family: run start})."""
    out, inits = {}, {}
    for src, name in (("us", "gefs"), ("ec", "ecmwf")):
        from bb import point
        init = ens.plan_cycle(name, now, ev.end, exists=point.idx_exists)
        fs = hours(init, ev.start, ev.end, STEP[src]) if init else []
        if not fs:
            continue
        base = ens.mirror_bases("ecmwf", init, now)[0] if src == "ec" else None
        get = ens.with_mirrors(getter, ens.mirror_bases("ecmwf", init, now)) if src == "ec" else getter
        js = jobs(src, init, fs, get, base, own)
        msgs = grib.fetch_messages([(u, e) for _, u, e in js], 16, get)
        vals = {k: decode(m, ev.lat, ev.lon).value for (k, _, _), m in zip(js, msgs)}
        got = ice_mm(src, vals, fs, g["ecmwf" if src == "ec" else "gefs"], g["z"], own)
        if got:
            out[src], inits[src] = got, init
    return out, inits


def entry(ev: events.Event, now: datetime, pull_fn=pull, ground_fn=townlive.ground) -> tuple[dict | None, str | None]:
    why = wanted(ev)
    if why:
        return None, None if why in ("off", "no fit") else f"freezing rain from the ensembles: {why}"
    if ev.end > now + timedelta(hours=REACH_H):
        return None, "freezing rain from the ensembles: tested to day 5 only"
    line, f = line_of(ev), _fit()[line_of(ev)]
    g = ground_fn(round(ev.lat, 4), round(ev.lon, 4))
    by, inits = pull_fn(ev, now, g, f["way"] == "own")
    if set(by) != {"ec", "us"}:
        return None, "freezing rain from the ensembles: a family of members is missing"
    way = "own" if f["way"] == "own" else tuple(f["way"])
    x = townice.LINES_MM[line]
    share = {k: float((v[way] >= x - 1e-6).mean()) for k, v in by.items()}
    lead = ((ev.start - max(inits.values())).total_seconds() / 3600 + 12) / 24
    if lead > max(f["leads"]) + 0.6:
        return None, f"freezing rain from the ensembles: tested to day {max(f['leads'])} only"
    p = float(townice.curved(np.array(f["curve"]), np.array([sum(share.values()) / 2]), np.array([max(lead, 1.0)]))[0])
    doubts = [w for w, on in (("tested on single days", not SHORTEST <= ev.end - ev.start <= LONGEST),
                              ("above 40% there were few cases, and it happened less often than said", p > JUDGED)) if on]
    return {"p": round(min(max(p, 0.0), 1.0), 4), "label": "uncalibrated" if doubts else "calibrated", "votes": {k: round(v, 3) for k, v in share.items()},
            "members": {k: len(v[way]) for k, v in by.items()}, "init_utc": {k: f"{t:%Y-%m-%dT%H:%M:%SZ}" for k, t in inits.items()}, "line": line,
            "fit": "config/town_ice_fit.json (level D2, reports/towns.md)"} | ({"why_uncalibrated": doubts} if doubts else {}), None
