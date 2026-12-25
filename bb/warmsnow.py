"""    drop = warmsnow.steps(snowy, init, pts)     # {(member, hour, place)} to count as no snow
"""

from __future__ import annotations

import sys
from datetime import datetime

from bb import config, grib, net, tripgefs, tripnbm, valleysnow

LAPSE_C_M = 0.0065


def cfg() -> dict:
    return config.load("events")["warm_snow"]


def above_m(lat: float, lon: float) -> float:
    """How far the place stands above the model's ground (m); 0 when lower, or when the terrain map can't be read."""
    from bb import towntemp
    try:
        return max(0.0, float(towntemp.relief(lat, lon)["z"]) - valleysnow.ground("gefs", lat, lon))
    except Exception as e:  # noqa: BLE001 - the height only makes the rule gentler
        print(f"bb.warmsnow: height not read ({type(e).__name__})", file=sys.stderr)
        return 0.0


ABOVE = above_m


def steps(snowy: set[tuple[str, int, str]], init: datetime, pts: dict[str, tuple[float, float]], idx_getter=None, msg_getter=None,
          workers: int = 32) -> set[tuple[str, int, str]]:
    """Of the (member, hour its 6-hour step ends, place) that have snow, those in air too warm for it. Only their temperatures are pulled."""
    if not snowy or not cfg()["enabled"]:
        return set()
    line, b = float(cfg()["line_c"]) + 273.15, int(tripgefs.cfg()["bucket_h"])
    get = idx_getter or (lambda u: net.default().get(u, None, cache=False))
    files = sorted({(m, h) for m, f, _ in snowy for h in (f - b, f)})
    try:
        texts = grib.fetch_text_many([tripgefs.url(m, init, h) + ".idx" for m, h in files], workers, lambda u, r=None: tripgefs._safe(get, u))
        jobs = []
        for (m, h), t in zip(files, texts):
            e = next((x for x in (grib.parse_idx(t) if t else []) if x.var == "TMP" and x.level == "2 m above ground"), None)
            if e is not None:
                jobs.append(((m, h), tripgefs.url(m, init, h), e))
        msgs = grib.fetch_messages([(u, e) for _, u, e in jobs], workers, msg_getter or (lambda u, r: net.default().get(u, r, cache=False)))
        near = {p: pts[p] for p in {p for _, _, p in snowy}}
        air = {k: tripnbm.values(x, near) for (k, _, _), x in zip(jobs, msgs)}
    except (OSError, ValueError) as e:
        print(f"bb.warmsnow: temperatures not read, snow counted as the model gave it ({type(e).__name__})", file=sys.stderr)
        return set()
    up = {p: ABOVE(*at) * LAPSE_C_M for p, at in near.items()}
    warm = lambda m, h, p: (m, h) in air and air[(m, h)][p] - up[p] > line
    return {(m, f, p) for m, f, p in snowy if warm(m, f - b, p) and warm(m, f, p)}
