"""The town snow formula, live (level D2, part 2; ops/prereg/d2-snow.md, bb.townsnow).

A model run's water becomes snow by the wet bulb at the place's own height, not at ten to one. This rewrites the `snowfall`
columns of an Open-Meteo ensemble pull, so every reader of those columns (starting number, trip days, hour-by-hour dots) counts
the same snow. Used only when `config/events.yaml` town_snow is on and `config/town_snow_fit.json` holds the fit, and only in
the lower 48, where it was tested. `heights` gives the same storm at the valley floor, the town and the hills around it.

    columns = snowlive.columns("ecmwf", lat, lon, get, times)     # {"snowfall_member01": [cm at 7 to 1, hour by hour], ...}
"""

from __future__ import annotations

import functools
import json
import math
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import numpy as np

from bb import config, townsnow

UTC = timezone.utc
URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
MODELS = {"ecmwf": "ecmwf_ifs025", "geps": "gem_global_ensemble", "gefs": "ncep_gefs025"}
BLOCK_H = {"ecmwf": ((3, 144), (6, 360)), "geps": ((3, 192), (6, 384)), "gefs": ((3, 240),)}     # Open-Meteo keeps the American 3 h steps (the test read them 6 h at a time)
CM_7TO1 = 0.07                                 # mm of snow depth -> Open-Meteo's snowfall cm, which its readers turn back with x 10/7
UPPER = ("temperature_850hPa", "temperature_700hPa")


def cfg() -> dict:
    return config.load("events").get("town_snow") or {}


@functools.lru_cache(maxsize=1)
def _fit() -> dict:
    p = config.ROOT / "config" / "town_snow_fit.json"
    return json.loads(p.read_text()) if p.exists() else {}


def on(fam: str, lat: float, lon: float) -> bool:
    from bb import townlive, usmap
    return bool(cfg().get("enabled")) and fam in cfg().get("families", []) and bool(_fit()) \
        and usmap.state(lat, lon) is not None and not townlive.kville(lat, lon)


def _show() -> float:
    """The members' raw amounts run high, and the tested curve allows for that. The columns carry them times this, so that what is shown per
    member is right on average; `chance` takes it out again."""
    return float(_fit().get("show", 1.0))


def chance(totals_m: list[float], line_m: float) -> float:
    """The tested chance of `line_m` or more from the members' totals (m deep, from `columns`)."""
    inches = np.maximum(np.asarray(totals_m, float), 0.0)[None, :] / 0.0254 / _show()
    return float(townsnow.chances(inches, _fit()["par"], [max(line_m, 1e-5) / 0.0254])[0, 0])


def amount(totals_m: list[float], share: float) -> float:
    """The amount (m) with this share of the chances below it: 0.5 is the middle one. It agrees with `chance`; the members' own spread doesn't."""
    if chance(totals_m, 0.00025) <= 1 - share:
        return 0.0
    lo, hi = 0.00025, 5.0
    for _ in range(40):
        mid = math.sqrt(lo * hi)
        lo, hi = (mid, hi) if chance(totals_m, mid) > 1 - share else (lo, mid)
    return round(lo, 5)


def block_ends(fam: str, init: datetime, times: list[datetime]) -> list[tuple[datetime, int]]:
    """The model's own steps that the pulled hours hold whole: (end, hours). Hours before the run come from earlier runs' first steps."""
    out, first = [], BLOCK_H[fam][0][0]
    t = init
    while t - timedelta(hours=first) >= times[0]:
        out.append((t, first))
        t -= timedelta(hours=first)
    out.reverse()
    lead = 0
    for step, to in BLOCK_H[fam]:
        while lead + step <= to and init + timedelta(hours=lead + step) <= times[-1]:
            lead += step
            out.append((init + timedelta(hours=lead), step))
    return out


def snow_blocks(par, hourly: dict, m: str, ends: list[tuple[datetime, int]], at: dict[datetime, int], gap_km: float) -> list[float | None]:
    """Snow depth (mm) of each step for one member; None where the step isn't whole."""
    g = lambda k, i: (hourly.get(k + m) or [None] * len(at))[i]
    out: list[float | None] = []
    for e, h in ends:
        i, j = at.get(e - timedelta(hours=h)), at.get(e)
        if i is None or j is None:
            out.append(None)
            continue
        water = [g("precipitation", x) for x in range(i + 1, j + 1)]
        ends_ = [(g("temperature_2m", x), g("dew_point_2m", x)) for x in (i, j)]
        if None in water or any(None in p for p in ends_):
            out.append(None)
            continue
        wet = sum(float(townsnow.wet_bulb(np.float64(t), np.float64(d))) for t, d in ends_) / 2 - townsnow.WET_LAPSE * gap_km
        out.append(float(townsnow.step_snow(par, sum(max(w, 0.0) for w in water), wet, gap_km)))
    return out


def pull(fam: str, lat: float, lon: float, get, past_days: int, forecast_days: int) -> dict:
    """The grid square's own water, temperature and dew point: no height step (elevation=nan), the nearest square, as in the test."""
    q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "models": MODELS[fam], "hourly": "precipitation,temperature_2m,dew_point_2m",
         "timezone": "UTC", "elevation": "nan", "cell_selection": "nearest", "past_days": past_days, "forecast_days": forecast_days}
    return json.loads(get(f"{URL}?{urlencode(q)}").decode())


def event_chance(totals_m: list[float], ev) -> float:
    p = chance(totals_m, max(ev.threshold, 1e-5))
    return round(p if ev.op in (">", ">=") else 1 - p, 4)


def recut(fam: str, body: dict, q: dict, get, init: datetime) -> dict:
    """The formula's columns for the place `body` was pulled for, or {} (off, outside the lower 48, or the second pull failed:
    the snow is then counted the old way, and its label says so)."""
    lat, lon, z = body.get("latitude"), body.get("longitude"), body.get("elevation")
    if None in (lat, lon, z) or not on(fam, lat, lon):
        return {}
    try:
        got = pull(fam, lat, lon, get, int(q["past_days"]), int(q["forecast_days"]))
        out = columns(fam, got, float(z), init)
        return out if got["hourly"]["time"] == body["hourly"]["time"] else {}
    except (OSError, ValueError, KeyError) as x:
        print(f"snowlive: {fam}: {type(x).__name__}: {x}"[:160])
        return {}


def columns(fam: str, body: dict, z_m: float, init: datetime) -> dict:
    """{snowfall column: hourly cm} from `pull`'s answer, for a place `z_m` high."""
    from bb import valleysnow
    hourly = body["hourly"]
    times = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in hourly["time"]]
    at = {t: i for i, t in enumerate(times)}
    gap = (z_m - valleysnow.ground(fam, body["latitude"], body["longitude"])) / 1000
    ends = block_ends(fam, init, times)
    par, show = _fit()["par"], _show()
    out = {}
    for k in [k for k in hourly if k.startswith("precipitation")]:
        m = k[len("precipitation"):]
        col: list[float | None] = [None] * len(times)
        for (e, h), s in zip(ends, snow_blocks(par, hourly, m, ends, at, gap)):
            if s is not None:
                for x in range(h):              # spread evenly in the step only so that whole steps add up; nothing reads inside one
                    col[at[e] - x] = s * show * CM_7TO1 / h
        out["snowfall" + m] = col
    return out


# ----- the same storm at three heights ------------------------------------------------------------------------
HILL_KM, LEAST_M = 10.0, 150.0                 # how far round to look for the valley floor and the hills; the test's smallest height gap


@functools.lru_cache(maxsize=64)
def three_heights(lat: float, lon: float) -> dict | None:
    """{"valley", "town", "hills"} in m: the low tenth and the high tenth of the ground within HILL_KM, and the place. None where it is flat."""
    from bb import towntemp
    z, near = towntemp.around(lat, lon, HILL_KM)
    lo, hi = (float(np.quantile(near, q)) for q in (0.1, 0.9))
    return {"valley": round(min(lo, z)), "town": round(z), "hills": round(max(hi, z))} if hi - lo >= LEAST_M else None


def by_height(ev, now: datetime, get=None) -> dict | None:
    """The window's snow at the valley floor, the place and the hills: {name: {z_m, p, p10_m, p50_m, p90_m}}, each ensemble with one
    equal vote. None where the ground is flat, the formula is off or an ensemble is missing: heights are only comparable from the same members."""
    from bb import snowfamilies as sf
    fams = [f for f in cfg().get("families", []) if on(f, ev.lat, ev.lon)]
    if ev.kind != "snow_total" or not fams or not (zs := three_heights(round(ev.lat, 4), round(ev.lon, 4))):
        return None
    get = get or sf._get
    got: dict[str, list[list[float]]] = {n: [] for n in zs}
    for fam in fams:
        f = sf.QUICK_FAMILIES[fam]
        try:
            init = sf._meta(f["meta"], get)
            ends = init and sf.window_ends(init, ev.start, ev.end, f["native"])
            if not ends:
                return None
            body = pull(fam, ev.lat, ev.lon, get, sf._past_days(ends[0][0] - timedelta(hours=ends[0][1]), now), max(1, min(16, (ends[-1][0].date() - now.date()).days + 1)))
            for n, z in zs.items():
                got[n].append(list(sf.member_totals(body["hourly"] | columns(fam, body, z, init), ends, "snowfall").values()))
        except (OSError, ValueError, KeyError):
            return None
    if any(not t for ts in got.values() for t in ts):
        return None
    out = {}
    for n, ts in got.items():
        q = [np.mean([amount([v * sf.OM_SNOW_10TO1 / 100 for v in t], x) for t in ts]) for x in (0.1, 0.5, 0.9)]
        p = np.mean([event_chance([v * sf.OM_SNOW_10TO1 / 100 for v in t], ev) for t in ts])
        out[n] = {"z_m": zs[n], "p": round(float(p), 3), "p10_m": round(float(q[0]), 4), "p50_m": round(float(q[1]), 4), "p90_m": round(float(q[2]), 4)}
    return out
