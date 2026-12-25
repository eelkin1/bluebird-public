"""Is the weather Open-Meteo hands back really from the run it names? (JC-ST-12)

So a few members are read from the centre's own files, for one six-hour block, and compared.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta

from bb import ens, grib, natens, stormtrack
from bb.events import Event


def cfg() -> dict:
    return stormtrack.cfg()["fresh"]


def number(m: str) -> str:
    """A centre's member as Open-Meteo numbers it"""
    return "_control" if m in ("gec00", "cf00") else "_member" + m[-2:]


def own_name(fam: str, k: str) -> str:
    """The other way round."""
    if k == "_control":
        return "cf00" if fam == "ecmwf" else "gec00"
    return ("pf" if fam == "ecmwf" else "gep") + k[-2:]


def own(fam: str, init: datetime, kind: str, a: datetime, b: datetime, lat: float, lon: float, now: datetime, get=None, only=None, limit_s: float = 60) -> dict[str, float]:
    """{member, as Open-Meteo numbers it: metres of water, or m/s of gust} between two times, from the centre's own files of that run."""
    get, end = get or natens._fetch, time.monotonic() + limit_s
    names = only and [own_name(fam, k) for k in only]
    if fam == "gefs" and kind == "precip_total":
        got = _gefs_rain(init, a, b, lat, lon, names or ens._src("gefs")["members"], get, end)
    else:
        got = natens.READ[fam](Event("storm", kind, ">=", 0.0, a, b, lat, lon, "storm"), now, get, end, grib.point_value, init, names)[2]
    return {number(m): v for m, v in got.items()}


def _gefs_rain(init, a, b, lat, lon, members, get, end) -> dict[str, float]:
    """NOAA's files hold the water of each six hours whole at every sixth hour."""
    hours = range(round((a - init).total_seconds() / 3600) + 6, round((b - init).total_seconds() / 3600) + 1, 6)
    urls = {(m, f): ens.url("gefs", init, f, m) for m in members for f in hours}
    jobs = []
    for (m, f), text in zip(urls, grib.fetch_text_many([u + ".idx" for u in urls.values()], int(natens.cfg()["workers"]), get)):
        e = next((x for x in grib.parse_idx(text) if x.var == "APCP" and x.forecast == f"{f - 6}-{f} hour acc fcst"), None)
        if e is not None:
            jobs.append((m, f, urls[(m, f)], e))
    got = natens._whole(jobs, end, get)
    return {m: sum(float(grib.point_value(got[(m, f)], lat, lon).value) for f in hours) / 1000 for m in members if all((m, f) in got for f in hours)}


def probes(by: dict[str, float], n: int) -> list[str]:
    """The members to compare: the ones that stand out most, half at each end."""
    o = sorted(by, key=lambda k: by[k])
    return list(dict.fromkeys(o[-(n - n // 2):] + o[: n // 2]))


def agrees(fam: str, init: datetime, kind: str, blocks: list[tuple[datetime, datetime, dict[str, float]]], lat: float, lon: float, now: datetime, get=None) -> bool | None:
    """Do Open-Meteo's members match the centre's own files of run `init`? `blocks`"""
    c = cfg()
    lead = lambda q: (q[1] - init).total_seconds() / 3600                                        # noqa: E731
    edges = c["gust_edges_h"].get(fam, []) if kind == "gust_max" else []
    parts: dict[int, list] = {}
    for q in blocks:
        if q[2]:
            parts.setdefault(sum(lead(q) > e for e in edges), []).append(q)
    said = [_one_block(fam, init, kind, max(qs, key=lambda q: max(q[2].values()) - min(q[2].values())), lat, lon, now, get) for qs in parts.values()]
    return False if False in said else None if None in said or not said else True


def _one_block(fam, init, kind, block, lat, lon, now, get) -> bool | None:
    c, (a, b, by) = cfg(), block
    pick = probes(by, int(c["members"]))
    try:
        got = own(fam, init, kind, a, b, lat, lon, now, get, pick, c["limit_s"])
    except Exception:  # noqa: BLE001 - a check that can't be made stops nothing
        return None
    slack = c["gust_ms"] if kind == "gust_max" else c["rain_m"]
    same = [abs(got[k] - by[k]) <= slack + c["part"] * max(got[k], by[k]) for k in pick if k in got]
    return None if len(same) < c["members"] - 1 else sum(same) >= len(same) - 1


def snow_fits(snow: dict, rain: dict) -> bool:
    """Snow can't hold more water than all that fell. A run whose snow does, member by member, isn't the one its rain is from."""
    c = cfg()
    seen = [(v / 10, rain[k]) for k, v in snow.items() if k in rain and v / 10 > c["snow_water_m"]]
    return sum(s > r * (1 + c["part"]) + c["rain_m"] for s, r in seen) <= c["snow_part"] * len(seen)


def ask_again(get, n: int):
    """The same question put so that another copy of the page answers it (its own cache and ours both go by the address)."""
    extra = ("", "&cell_selection=land", "&timeformat=iso8601", "&cell_selection=land&timeformat=iso8601")[n]      # Open-Meteo's own defaults
    return lambda url: get(url + extra if "/v1/ensemble?" in url else url)
