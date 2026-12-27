"""Bluebird's own chance of an inch of snow in a day, at the snow trial's airports, from its frozen morning (bb/snowfreeze.py).

The live rule for a trip's day, on the centres' own files: each ensemble's share of members with an inch (snow at ten times its
water, none in air too warm for it), one equal vote each; tomorrow the National Blend has half the say (bb.snowstart). The day after
is beyond the Blend's chances, so there the ensembles' average stands alone, as it does live.

    rows = snowchance.chances(day, raw)       # raw: {"gefs": ..., "ecmwf": ..., "geps": ..., "blend": ...}, a missing one left out
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from functools import lru_cache

import numpy as np

from bb import config, snowfreeze, snowstart

INCH = 0.0254
CENTRE = {"gefs": "noaa", "ecmwf": "ecmwf", "geps": "canada"}
RATIO = 10.0
FROZEN_TYPES = (3, 8, 12)      # ECMWF's precipitation types: freezing rain, ice pellets, freezing drizzle


@lru_cache(maxsize=2)
def heights(path: str) -> dict:
    return json.loads((config.ROOT / path).read_text())


def _run(d: dict) -> datetime:
    return datetime.fromisoformat(d["run"].replace("Z", ":00+00:00"))


def _cols(fam: str, d: dict, day: date, tz: str) -> tuple[list[int], list[int]]:
    """Columns of the steps ending each block of the day, and of the hours those blocks begin."""
    ends, step = snowfreeze.blocks(fam, _run(d), day, tz), snowfreeze.NATIVE[fam][0][0]
    return [d["steps"].index(f) for f in ends], [d["steps"].index(f - step) for f in ends]


def _warm(fam: str, d: dict, code: str, i: int, on: list[int], off: list[int]) -> np.ndarray:
    """[member, block]: the air at the airport's own height is too warm for snow at both ends of the block. An unread temperature never drops snow."""
    c, h = snowfreeze.cfg()["warm"], heights(snowfreeze.cfg()["heights"])[code]
    t = snowfreeze.array(d, "t2")[:, :, i] - 273.15
    if fam == "gefs":
        t, line = t - (h["gefs_up_m"] or 0) * c["lapse_c_m"], c["gefs_c"]
        with np.errstate(invalid="ignore"):
            return (t[:, off] > line) & (t[:, on] > line)
    gap = h[f"{fam}_gap_m"]
    if abs(gap) <= c["rule_m"]:
        return np.zeros((len(t), len(on)), bool)
    t = t + gap * c["lapse_c_m"]
    with np.errstate(invalid="ignore"):
        return (t[:, off] >= c[f"{fam}_c"]) & (t[:, on] >= c[f"{fam}_c"])


def _amounts(fam: str, d: dict, i: int, on: list[int], off: list[int], kind: str) -> np.ndarray:
    """[member, block] metres of water falling as snow, as ice or sleet, or in all."""
    F = lambda n: snowfreeze.array(d, n)[:, :, i]  # noqa: E731
    if fam == "ecmwf":                       # runs on from the start
        v = F(kind)
        if kind == "water":                  # read only where the day begins and ends
            on, off = on[-1:], off[:1]
        return np.maximum(v[:, on] - v[:, off], 0.0)
    water = np.maximum(F("water")[:, on], 0.0) / 1000.0
    if kind == "water":
        return water
    part = F("snow") if kind == "snow" else F("zr") + F("sleet")
    return water * np.clip(part[:, on], 0.0, 1.0)


def by_block(fam: str, d: dict, day: date, code: str) -> tuple[list[int], np.ndarray]:
    """(forecast hour ending each block of the day, [member, block] snowfall in m), as `members` counts it."""
    i = snowfreeze.codes().index(code)
    on, off = _cols(fam, d, day, next(p[5] for p in snowfreeze.cfg()["places"] if p[0] == code))
    snow = _amounts(fam, d, i, on, off, "snow") * RATIO
    return [d["steps"][k] for k in on], np.where(_warm(fam, d, code, i, on, off) & np.isfinite(snow), 0.0, snow)


def members(fam: str, d: dict, day: date, code: str) -> dict[str, np.ndarray]:
    """{"snow": each whole member's snowfall that day (m), "water": all its water (m), "ice": whether it has ice or sleet}."""
    i = snowfreeze.codes().index(code)
    tz = next(p[5] for p in snowfreeze.cfg()["places"] if p[0] == code)
    on, off = _cols(fam, d, day, tz)
    snow = by_block(fam, d, day, code)[1].sum(axis=1)
    water = _amounts(fam, d, i, on, off, "water").sum(axis=1)
    if fam == "ecmwf":
        t = snowfreeze.array(d, "type")[:, :, i][:, on]
        # Europe names a type even when next to nothing falls, so the day must also bring some water (its water is read only at the day's ends)
        icy = np.isin(np.round(t), FROZEN_TYPES).any(axis=1) & (water >= snowfreeze.cfg()["ice_water_m"])
        ice = np.where(np.isfinite(t).all(axis=1) & np.isfinite(water), icy.astype(float), np.nan)
    else:
        w = _amounts(fam, d, i, on, off, "ice")
        ice = np.where(np.isfinite(w).all(axis=1), (w >= snowfreeze.cfg()["ice_water_m"]).any(axis=1).astype(float), np.nan)
    return {"snow": snow[np.isfinite(snow)], "water": water[np.isfinite(water)], "ice": ice[np.isfinite(ice)]}


def in_doubt(p: float | None) -> bool:
    lo, hi = snowfreeze.cfg()["doubt"]
    return p is not None and lo - 1e-9 <= p <= hi + 1e-9


def chances(day: date, raw: dict) -> list[dict]:
    """One row an airport and day: {"place", "date", "ahead", "votes", "blend", "start", "doubt", "ice_votes", "ice_start"}."""
    c, out = snowfreeze.cfg(), []
    for ahead in (1, 2):
        d1 = day + timedelta(days=ahead)
        for i, p in enumerate(c["places"]):
            row = {"place": p[0], "date": str(d1), "ahead": ahead, "votes": {}, "blend": None, "ice_votes": {}, "ice_blend": None}
            for fam in CENTRE:
                if not raw.get(fam):
                    continue
                m = members(fam, raw[fam], d1, p[0])
                if len(m["snow"]) >= c["least"][fam]:
                    row["votes"][CENTRE[fam]] = round(float(np.mean(m["snow"] >= INCH * c["line_in"] - 1e-9)), 4)
                if len(m["ice"]) >= c["least"][fam]:
                    row["ice_votes"][CENTRE[fam]] = round(float(m["ice"].mean()), 4)
            if ahead == 1 and raw.get("blend"):
                for k, name in (("blend", "p_snow"), ("ice_blend", "p_ice")):
                    v = [x[i] for x in raw["blend"]["fields"][name][:4] if x is not None]
                    if len(v) == 4 and None not in v:
                        row[k] = round(max(v) / 100.0, 4)
            snow = [v for k, v in ((raw.get("center") or {}).get("fields") or {}).items() if k.startswith("snow 1 ")]
            row["center"] = snow[ahead - 1][i] if len(snow) == 2 else None         # the Weather Service's own chance, shown beside
            enough = len(row["votes"]) >= c["families"]
            row["start"] = round(snowstart.combine(row["votes"], row["blend"])[0], 4) if enough else None
            row["ice_start"] = round(snowstart.combine(row["ice_votes"], row["ice_blend"])[0], 4) if len(row["ice_votes"]) >= c["families"] else None
            row["doubt"] = in_doubt(row["start"])
            row["ice_doubt"] = bool(p[6]) and in_doubt(row["ice_start"])
            out.append(row)
    return out
