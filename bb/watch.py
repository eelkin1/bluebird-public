"""bb watch: the Standing Watch screen (Product Document section 18; level 4.5 segment 4).

    watch/runs/<run>.json     (run-unique; schema watch.v1)

What it screens, per place and local day (06Z-06Z as the replay):
- **Fitted wires** (snow, ice, ice_hi, wind, cold, rain) built EXACTLY as the 2.6/4.5 replay built
  them (prereg 4.5-tripwires item 4): `bb.tripnbm.issuance_rows` on today's NBM (core 06Z, qmd 00Z),
  and in snow season the GEFS member share for snow days 3-7 (`bb.tripgefs`, the JC-36 recipe). The
  largest odds of any source per wire, as `bb.tripscore`. Lines from `bb.tripwires.trip_p` with the
  valid range (Y-a): a place or day outside the tuned range gets odds shown and no line.
- **Severe**: SPC slight or higher on days 1-3, any area on days 4-8 (as the replay).
- **Official wires** (heat, tropical; ops/prereg/4.5-yearround-wires.md rule B): NWS heat or tropical
  watches and warnings in effect at the point; the NWS gridpoint heat index at the office's Heat
  Advisory criterion (days 1-7); the point inside an NHC forecast cone.
- **Model jump**: a wire's NBM odds for the same day moving 25 points since the last screen (B11:
  same wire, same target day, the previous run's own number).
- **Heads-up**: p_base 0.30 or more for the same wire on two consecutive screens (section 18).

Nothing here pushes: `bb.watchpush` (segment 6) reads the record. WeatherNext is SHOWN on cards
until rule C passes (segment 5). Sources that fail become gaps; the screen always finishes.

    python -m bb.watch screen --run RUN [--at UTC] [--root DIR]
    python -m bb.watch show [--run RUN]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from bb import cards, config, render, tripscore, tripwires, units

SCHEMA = "watch.v1"
TZ = ZoneInfo("America/New_York")
HEAT_EVENTS = ("Heat Advisory", "Excessive Heat Watch", "Excessive Heat Warning", "Extreme Heat Watch",
               "Extreme Heat Warning")
FLOOD_EVENTS = ("Flood Watch", "Flash Flood Watch")
SPC_WORD = {"SLGT": "slight", "ENH": "enhanced", "MDT": "moderate", "HIGH": "high"}
TROP_EVENTS = ("Tropical Storm Watch", "Tropical Storm Warning", "Hurricane Watch", "Hurricane Warning",
               "Storm Surge Watch", "Storm Surge Warning")


def cfg() -> dict:
    return config.load("tripwires")


def wcfg() -> dict:
    return cfg()["watch"]


# ---------------------------------------------------------------- where to screen


def _in_box(lat: float, lon: float) -> bool:
    (la0, la1), (lo0, lo1) = wcfg()["box"]["lat"], wcfg()["box"]["lon"]
    return la0 <= lat <= la1 and lo0 <= lon <= lo1


def line_place(lat: float, lon: float) -> str | None:
    """The replay place whose tuned lines apply here: within `valid.near_deg` of it, else None."""
    v = cfg()["valid"]
    near = float(v.get("near_deg", 0.3))
    for p in cfg()["replay"]["places"]:
        pl = config.place(p)
        if abs(pl["lat"] - lat) <= near and abs(pl["lon"] - lon) <= near:
            return p
    return None


def at_station(lat: float, lon: float) -> str | None:
    """"""
    from bb import anyplace
    p = line_place(lat, lon)
    return p if p and anyplace.km(lat, lon, config.place(p)["lat"], config.place(p)["lon"]) <= float(config.load("near")["at_station_km"]) else None


def towns(rec: dict) -> set[str]:
    """The screen's places that aren't an airport: there the Blend's chance of strong wind reads far too low."""
    return {p["id"] for p in rec.get("places") or [] if p.get("lat") is not None and not at_station(p["lat"], p["lon"])}


def wind_words(rec: dict) -> dict[tuple[str, str], list[str]]:
    """{(town, day)"""
    at = towns(rec)
    out: dict[tuple[str, str], list[str]] = {}
    for f in sorted(rec.get("flags") or [], key=lambda f: f["source"] == "nws_grid"):       # a product's name before the forecast
        if f["group"] == "wind" and f["source"] not in ("airports", "town_wind") and f["place"] in at \
                and f["what"] not in out.setdefault((f["place"], f["date"]), []):
            out[(f["place"], f["date"])].append(f["what"])
    return out


def gust_words(ms: float) -> str:
    return f"gusts to {units.render(ms, 'speed', 0)} (Weather Service)"


def wind_airports(p: dict) -> list[dict]:
    """The inland airports whose chance of strong wind speaks for this town: [nearest, ...], or none when none is near."""
    from bb import anyplace
    c = wcfg()["airport_wind"]
    got = sorted((anyplace.km(p["lat"], p["lon"], a["lat"], a["lon"]), a["id"], a) for a in c["airports"])
    return [a for _, _, a in got] if got and got[0][0] <= float(c["near_km"]) and not at_station(p["lat"], p["lon"]) else []


def row_at(rec: dict, lat: float, lon: float) -> dict | None:
    """The record's row for a point: the nearest one close enough to be the same town."""
    from bb import anyplace
    rows = [p for p in rec.get("places") or [] if p.get("lat") is not None and _near(p, {"lat": lat, "lon": lon})]
    return min(rows, key=lambda p: anyplace.km(lat, lon, p["lat"], p["lon"]), default=None)


def _near(a: dict, b: dict, within: str = "same_town_km") -> bool:
    from bb import anyplace
    return anyplace.km(a["lat"], a["lon"], b["lat"], b["lon"]) <= float(config.load("near")[within])


def plan_there(where: dict, now: datetime, root: Path | None = None) -> dict | None:
    """"""
    from bb import plans
    if where.get("source") != "manual" or where.get("base"):
        return None
    types = (wcfg().get("trip_daily") or {}).get("types", [])
    try:
        wp = plans.watch_places(now, root)
    except Exception:  # noqa: BLE001
        return None
    for w in wp:
        try:
            soon = datetime.fromisoformat(str(w["start"]).replace("Z", "+00:00")) <= now + timedelta(days=int(wcfg()["days"]))
        except (TypeError, ValueError):
            continue
        if soon and w.get("type") in types and _in_box(w["lat"], w["lon"]) and _near(where, w):
            return w
    return None


def places(now: datetime, root: Path | None = None) -> tuple[list[dict], dict, list[str]]:
    """"""
    from bb import plans, whereabouts
    where = whereabouts.at(now, root=root)
    out: list[dict] = []
    notes: list[str] = []
    seen: set[str] = set()
    base = whereabouts.at(now, root=root, trips=False)
    trip = plan_there(where, now, root)
    towns = []
    if where.get("source") == "manual":
        towns.append(where.get("town") or {"id": where["id"], "name": where["place"], "lat": where["lat"], "lon": where["lon"]})
    towns += [base["town"]] if base.get("town") else []
    if trip and base.get("town") and _near(base["town"], trip):
        trip = None
    for t in towns:
        if any(_near(t, p) for p in out) or (trip and t is towns[0]):
            continue
        if not _in_box(t["lat"], t["lon"]):
            notes.append(f"{t['name']} isn't covered (the screen covers the US only)")
            continue
        out.append({"id": t["id"], "name": t["name"], "lat": t["lat"], "lon": t["lon"], "role": "home",
                    "line_place": line_place(t["lat"], t["lon"]), "base": t["name"]})
        seen.add(t["id"])
    for st in [] if base.get("town") else base.get("stations", []):      # a home base with no town of its own: its station
        if st not in cfg()["replay"]["places"]:
            continue                      # kville: the K-ville tab covers it; krdu is the Durham wire
        pl = config.place(st)
        if any(_near(pl, p) for p in out):
            continue
        out.append({"id": st, "name": pl["name"], "lat": pl["lat"], "lon": pl["lon"], "role": "home", "line_place": st, "base": base.get("place")})
        seen.add(st)
    homes, coming = list(out), []
    if not out:
        notes.append(f"{base.get('place', 'unknown')} isn't covered (the screen needs US weather stations)")
    horizon = now + timedelta(days=int(wcfg()["days"]))
    for row, t in whereabouts.switches():
        n = whereabouts.town(row)
        if n and now < t <= horizon and n["id"] not in seen and _in_box(n["lat"], n["lon"]):
            seen.add(n["id"])
            out.append({"id": n["id"], "name": n["name"], "lat": n["lat"], "lon": n["lon"], "role": "plan", "next_home": True,
                        "line_place": line_place(n["lat"], n["lon"]), "from": t.astimezone(TZ).date().isoformat()})
            coming.append(out[-1])
    try:
        wp = plans.watch_places(now, root)
    except Exception as e:  # noqa: BLE001 - a broken registry must not stop the screen
        wp = []
        notes.append(f"plans registry unreadable: {type(e).__name__}")
    for w in wp:
        try:
            start = datetime.fromisoformat(str(w["start"]).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if start > horizon:
            continue
        if not _in_box(w["lat"], w["lon"]):
            notes.append(f"{w['name']} isn't covered (the screen covers the US only)")
            continue
        lp = line_place(w["lat"], w["lon"])
        first = start.astimezone(TZ).date().isoformat()
        home = next((h for h in homes + [n for n in coming if n["from"] <= first] if _near(h, w)), None)
        cover = home and home["id"]
        same = home and _near(home, w, "same_point_km")
        if same and not (w["id"] == w["plan_id"] and w.get("type") in (wcfg().get("trip_daily") or {}).get("types", [])):
            continue
        key = w["id"] if cover else at_station(w["lat"], w["lon"]) or w["id"]      # a flight is at the airport; a town is itself
        if key in seen:
            for q in out:
                if q["id"] == key and q.get("from") and first < q["from"]:
                    q["from"] = first
                if q["id"] == key and q.get("to_date"):   # two plans at one place: the later end wins
                    try:
                        end = datetime.fromisoformat(str(w["end"]).replace("Z", "+00:00")).astimezone(TZ).date().isoformat()
                        q["to_date"] = max(q["to_date"], end)
                    except (KeyError, TypeError, ValueError):
                        q.pop("to_date")              # an open-ended plan: no end for this place
            continue
        seen.add(key)
        at = home if same else w          # the same point, the same number
        q = {"id": key, "name": w["name"], "lat": at["lat"], "lon": at["lon"], "role": "plan",
             "plan_id": w["plan_id"], "line_place": lp, "from": first, **({"covered_by": cover} if cover else {})}
        if w.get("type"):
            q["plan_type"] = w["type"]
        if trip and w["id"] == trip["id"]:
            q["here"] = True
        if w.get("start") and w.get("end"):
            q["window"] = [str(w["start"]), str(w["end"])]   # step 3 3.1: the plan's own window, its question's
        try:
            q["to_date"] = datetime.fromisoformat(str(w["end"]).replace("Z", "+00:00")).astimezone(TZ).date().isoformat()
        except (KeyError, TypeError, ValueError):
            pass
        out.append(q)
    for p in [*homes, *coming]:
        if not p.get("here") and (gone := whereabouts.away(p, now, int(wcfg()["days"]), float(config.load("near")["same_town_km"]), root=root)):
            p["away"] = gone
    out += _spots(root, seen, notes, homes)
    return out, where, notes


def _spots(root: Path | None, seen: set[str], notes: list[str], homes: list[dict] = ()) -> list[dict]:
    """Step 4 V3"""
    from bb import watchspots
    out: list[dict] = []
    try:
        spots = watchspots.active(root)
    except Exception as e:  # noqa: BLE001 - a broken log must not stop the screen
        notes.append(f"watched places unreadable: {type(e).__name__}")
        return out
    for s in spots:
        lp = line_place(s["lat"], s["lon"])
        key = at_station(s["lat"], s["lon"]) or s["id"]
        if key in seen or any(_near(h, s, "same_point_km") for h in homes):
            continue
        seen.add(key)
        q = {"id": key, "name": s["name"], "lat": s["lat"], "lon": s["lon"], "role": "place", "spot_id": s["id"], "line_place": lp}
        cover = next((h["id"] for h in homes if _near(h, s)), None)
        if cover:
            q["covered_by"] = cover
        if isinstance(s.get("snow_station"), dict):
            q["snow_station"] = s["snow_station"]
        if s.get("also"):
            q["also"] = s["also"]
        out.append(q)
    return out


# ---------------------------------------------------------------- sources (live; tests pass fakes)


@dataclass
class Sources:
    nbm: Callable[[date, dict], list[dict]]
    gefs: Callable[[date, dict], list[dict]]
    spc: Callable[[float, float, date], list[dict]]          # [{date, day, threshold}]
    alerts: Callable[[float, float], list[dict]]             # NWS active alerts (bb.nwsapi fields)
    heat_index: Callable[[float, float], dict[str, float]]   # {local date: max heat index K}
    cones: Callable[[float, float], list[str]]               # storm names whose cone holds the point
    wn3: Callable[[str], object] = lambda place: None        # newest WN3 surface PointSeries, or None
    wpc: Callable[[float, float, datetime], dict] | None = None
    families: Callable[[float, float, list, dict], tuple] = lambda lat, lon, wins, thr: ({}, [])
    split_families: Callable[[float, float, list, dict], tuple] | None = None
    scorecard: bool = True          # the replay places' daily scorecard rows (blend_votes); the morning screen only
    gusts: Callable[[float, float], dict[str, float]] = lambda lat, lon: {}    # NWS forecast: {local date: top gust, m/s}
    rain: Callable[[float, float, list, dict], tuple] = lambda lat, lon, wins, thr: ({}, [])      # ensemble members' rain over a storm
    tide: Callable[[float, float, datetime, datetime], dict | None] = lambda lat, lon, now, until: None    # bb.tide.reading
    town_wind: Callable[[list, dict, date], list[dict]] = lambda places, gusts, today: []       # bb.townwind.rows
    rivers: Callable[[float, float], list[dict]] = lambda lat, lon: []      # bb.rivers.near: rivers under a flood warning around the point
    keep: object | None = None      # bb.enskeep.Keep: the last good ensemble pull, saved into the record
    last: object | None = None      # bb.lastgood.LastGood: the last good answer of the Blend and the Weather Service, saved too
    beside: Callable[[float, float, list, dict], tuple] = lambda lat, lon, wins, thr: ({}, [])


def live_sources(refresh_at: datetime | None = None, keep=None) -> Sources:
    """The live fetchers. `refresh_at` (the hourly Now refresh, bb.nowrefresh): NBM and GEFS from
    the newest runs out by then instead of the 7:12 am recipe's fixed runs."""
    from bb import net, nwsapi, official, tripgefs, tripnbm
    s = net.default()

    def nbm(d: date, pts: dict) -> list[dict]:
        if refresh_at is not None:
            return tripnbm.issuance_rows(d, pts=pts, cycles=tripnbm.refresh_cycles(refresh_at))
        return tripnbm.issuance_rows(d, pts=pts)

    def town_wind(places: list, gusts_: dict, today: date) -> list[dict]:
        from bb import townwind
        at = refresh_at or datetime.now(timezone.utc)
        return townwind.rows(places, gusts_, today, at, lambda day, pts: townwind.blend(day, pts, at))

    def _exists(u: str) -> bool:
        try:
            s.get(u, None, cache=False)
            return True
        except OSError:
            return False

    def gefs(d: date, pts: dict) -> list[dict]:
        mem: dict = {}
        if refresh_at is not None:
            run = tripgefs.refresh_run(refresh_at, _exists)
            if run is None:
                return [{"hazard": "gap"}]
            rows = tripgefs.issuance_rows(d, pts=pts, run=run, members_out=mem, warm=True)
        else:
            rows = tripgefs.issuance_rows(d, pts=pts, members_out=mem, warm=True)
        # members' day totals (no "p": never a wire), for the trip line's whole-stay count
        return rows + [{"hazard": "members", "date": dt, "place": pl, "totals": {m: round(v, 5) for m, v in t.items()}}
                       for (dt, pl), t in sorted(mem.items())]

    def spc(lat: float, lon: float, today: date) -> list[dict]:
        oc = config.load("official")["spc"]
        got, _ = official.spc_point(lat, lon, s, oc)
        out = []
        for n in (1, 2, 3):
            cat = ((got.get(f"day{n}") or {}).get("cat") or {}).get("category")
            if cat:
                out.append({"date": (today + timedelta(days=n - 1)).isoformat(), "day": n, "threshold": cat})
        for n in range(4, 9):
            u = wcfg()["spc_day48"].format(n=n)
            doc = json.loads(s.get(u, cache=False))
            for f in doc.get("features") or []:
                p = f.get("properties") or {}
                if official.contains(f.get("geometry"), lat, lon) and p.get("VALID_ISO"):
                    v = datetime.fromisoformat(p["VALID_ISO"]).date()
                    if v >= today:
                        out.append({"date": v.isoformat(), "day": n, "threshold": p.get("LABEL")})
        return out

    def alerts(lat: float, lon: float) -> list[dict]:
        return nwsapi.alerts(lat, lon, s)

    flooded: dict = {}

    def rivers_(lat: float, lon: float) -> list[dict]:
        from bb import rivers
        if "doc" not in flooded:           # one list for the country, read once a run: rivers don't stop at a state line
            flooded["doc"] = json.loads(s.get(rivers.URL, cache=False))
        return rivers.near(flooded["doc"], lat, lon)

    grids: dict = {}

    def grid(lat: float, lon: float) -> dict:
        if (lat, lon) not in grids:
            pt = json.loads(s.get(f"{nwsapi.API}/points/{lat:.4f},{lon:.4f}", cache=False))
            grids[(lat, lon)] = json.loads(s.get(pt["properties"]["forecastGridData"], cache=False))
        return grids[(lat, lon)]

    def heat_index(lat: float, lon: float) -> dict[str, float]:
        return heat_by_day(grid(lat, lon))

    def gusts(lat: float, lon: float) -> dict[str, float]:
        return gust_by_day(grid(lat, lon))

    def cones(lat: float, lon: float) -> list[str]:
        out = []
        for layer in wcfg()["nhc"]["cone_layers"]:
            u = (f"{wcfg()['nhc']['base']}/{layer}/query?geometry={lon},{lat}&geometryType=esriGeometryPoint"
                 "&inSR=4326&spatialRel=esriSpatialRelIntersects&outFields=stormname&returnGeometry=false&f=json")
            doc = json.loads(s.get(u, cache=False))
            out += [str((f.get("attributes") or {}).get("stormname") or "a storm") for f in doc.get("features") or []]
        return out

    def tides(lat: float, lon: float, now: datetime, until: datetime) -> dict | None:
        from bb import tide
        return tide.reading(lat, lon, now, until, s)

    cache = {}

    def wn3s(place: str):
        from bb import wn3cache
        if place not in config.load("wn3")["fetch"]["places"]:
            return None
        if "c" not in cache:
            cache["c"] = wn3cache.load()
        return cache["c"].newest(place, "surface")

    def wpcs(lat: float, lon: float, now: datetime) -> dict:
        from bb import wpc
        return wpc.point(lat, lon, now, s)

    def families(lat: float, lon: float, wins: list, thr: dict) -> tuple:
        from bb import snowfamilies
        return snowfamilies.windows(lat, lon, wins, thr, fams=dict(snowfamilies.FAMILIES, gefs=snowfamilies.GEFS_OM),
                                    timing_keys=("stay",), keep=keep)

    def rain(lat: float, lon: float, wins: list, thr: dict) -> tuple:
        from bb import snowfamilies
        return snowfamilies.windows(lat, lon, wins, thr, fams=snowfamilies.QUICK_FAMILIES, var="precipitation", keep=keep)

    def beside(lat: float, lon: float, wins: list, thr: dict) -> tuple:
        from bb import snowfamilies
        return snowfamilies.windows(lat, lon, wins, thr, get=snowfamilies.beside_get(), fams=snowfamilies.BESIDE, keep=keep)

    def split_families(lat: float, lon: float, wins: list, thr: dict) -> tuple:
        from bb import snowfamilies     # the scorecard only (N1): both ways of making snow, from one pull
        return snowfamilies.windows(lat, lon, wins, thr, split=True,
                                    fams=dict(snowfamilies.FAMILIES, gefs=snowfamilies.GEFS_OM))

    return Sources(nbm, gefs, spc, alerts, heat_index, cones, wn3s, wpcs, families, split_families,
                   scorecard=refresh_at is None, gusts=gusts, tide=tides, rain=rain, town_wind=town_wind, rivers=rivers_, keep=keep, beside=beside)


def wn3_days(series, tz: str = "America/New_York", wet_m_per_h: float | None = None) -> dict:
    """WeatherNext's newest run as local days (shown, not counted"""
    import math
    wet = wet_m_per_h if wet_m_per_h is not None else config.load("wn3")["seat"]["wet_m_per_h"]
    z = ZoneInfo(tz)
    v = series.values

    def col(name):
        return v.get(name)

    days: dict[str, dict] = {}
    for i, h in enumerate(series.lead_h):
        t = (series.init + timedelta(hours=int(h))).astimezone(z)
        d = days.setdefault(t.date().isoformat(), {"hours": 0, "t50": [], "t10": [], "t90": [], "w90": [], "wet": 0})
        d["hours"] += 1

        def num(name):
            c = col(name)
            x = None if c is None else float(c[i])
            return None if x is None or not math.isfinite(x) else x
        for key, name in (("t50", "temperature_2m_p50"), ("t10", "temperature_2m_p10"),
                          ("t90", "temperature_2m_p90"), ("w90", "wind_speed_10m_p90")):
            x = num(name)
            if x is not None:
                d[key].append(x)
        r = num("total_precipitation_1hr_p50")
        if r is not None and r >= wet - 1e-12:
            d["wet"] += 1
    out = []
    for day, d in sorted(days.items()):
        if not d["t50"]:
            continue
        out.append({"date": day, "hours": d["hours"], "low_k": round(min(d["t50"]), 2), "low_p10_k": round(min(d["t10"]), 2)
                    if d["t10"] else None, "high_k": round(max(d["t50"]), 2),
                    "high_p90_k": round(max(d["t90"]), 2) if d["t90"] else None,
                    "wind_p90_ms": round(max(d["w90"]), 2) if d["w90"] else None, "wet_hours": d["wet"]})
    return {"init_utc": series.init.astimezone(timezone.utc).strftime("%Y-%m-%dT%HZ"), "days": out,
            "label": "WeatherNext, not scored"}


def heat_by_day(grid: dict) -> dict[str, float]:
    """The NWS gridpoint heatIndex series (degC, ISO interval) -> {local date: daily max, K}."""
    hi = ((grid.get("properties") or {}).get("heatIndex") or {})
    out: dict[str, float] = {}
    for v in hi.get("values") or []:
        if v.get("value") is None:
            continue
        t = datetime.fromisoformat(v["validTime"].split("/")[0])
        d = t.astimezone(TZ).date().isoformat()
        k = float(v["value"]) + 273.15
        out[d] = max(out.get(d, k), k)
    return out


def gust_by_day(grid: dict) -> dict[str, float]:
    """The NWS gridpoint windGust series -> {local date: top gust, m/s}. A value counts on every day its hours touch."""
    g = (grid.get("properties") or {}).get("windGust") or {}
    kmh = str(g.get("uom") or "wmoUnit:km_h-1").endswith("km_h-1")
    out: dict[str, float] = {}
    for v in g.get("values") or []:
        if v.get("value") is None:
            continue
        t, _, dur = v["validTime"].partition("/")
        m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?", dur)
        hours = (24 * int(m[1] or 0) + int(m[2] or 0)) if m else 1
        ms = float(v["value"]) / (3.6 if kmh else 1.0)
        for h in range(max(hours, 1)):
            d = (datetime.fromisoformat(t) + timedelta(hours=h)).astimezone(TZ).date().isoformat()
            out[d] = max(out.get(d, ms), ms)
    return out


# ---------------------------------------------------------------- the screen


def _dates(today: date) -> set[str]:
    return {(today + timedelta(days=i)).isoformat() for i in range(int(wcfg()["days"]))}


def group_for(lp: str | None, hazard: str) -> str | None:
    """Which wire a row feeds (one mapping with the replay: 1 in is snow, 4 in a major snowstorm)."""
    return tripscore.group_of(lp or "", hazard)


CENTRES = {"gefs": "noaa", "ecmwf": "ecmwf", "geps": "canada"}


def home_days() -> int:
    """Days of day-by-day snow chances at the home base (config/homebase.yaml); 0 turns it off."""
    try:
        return int(config.load("homebase").get("snow_days") or 0)
    except (FileNotFoundError, KeyError, TypeError, ValueError):
        return 0


def _trip_plans(pls: list[dict], dates: set[str]) -> list[tuple[dict, list[str]]]:
    """"""
    td = wcfg().get("trip_daily") or {}
    out, home = [], []
    n = home_days()
    for p in pls:
        if p.get("role") in ("home", "place"):
            days = sorted(dates)[:n] if n > 0 else []
            if days:
                home.append((p, days))
            continue
        if p.get("role") != "plan" or p.get("plan_type") not in td.get("types", []) or not p.get("from"):
            continue
        last = p.get("to_date") or p["from"]
        days = sorted(x for x in dates if p["from"] <= x <= last)
        if days:
            out.append((p, days))
    return [x for x in out if not x[0].get("covered_by")] + home + [x for x in out if x[0].get("covered_by")]


def _day_window(d: str) -> tuple[datetime, datetime]:
    """A trip day as GEFS counts it (bb.tripgefs): 06Z on the date to 06Z the next day."""
    a = datetime.fromisoformat(d).replace(hour=6, tzinfo=timezone.utc)
    return a, a + timedelta(days=1)


def _own_window(p: dict) -> tuple[datetime, datetime] | None:
    """A plan place's own window (the plan's start and end, its question's window, bb.answers), or None."""
    w = p.get("window")
    if p.get("role") != "plan" or not isinstance(w, list) or len(w) != 2:
        return None
    try:
        a, b = (datetime.fromisoformat(str(x).replace("Z", "+00:00")).astimezone(timezone.utc) for x in w)
    except ValueError:
        return None
    return (a, b) if b > a else None


def _stay_shares(day_members: list[dict], thr: dict, town: bool = False) -> dict | None:
    """Whole-stay shares from per-day member totals"""
    from bb import snowlive
    if not day_members or any(not m for m in day_members):
        return None
    ms = set.intersection(*(set(m) for m in day_members))
    if not ms:
        return None
    out = {}
    for hz, t in thr.items():
        tot = [(max if hz == "snow_hi" else sum)(d[m] for d in day_members) for m in ms]
        out[hz] = snowlive.chance(tot, t) if town else sum(1 for v in tot if v >= t - 1e-9) / len(ms)
    return out


def trip_ensembles(pls: list[dict], odds: list[dict], dates: set[str], src: "Sources", now: datetime,
                   gaps: list[str]) -> dict:
    """"""
    td = wcfg().get("trip_daily") or {}
    thr = {hz: v for hz, v in cfg()["gefs"]["hazards"].items() if hz in td.get("hazards", [])}
    out: dict = {}
    asks: list[tuple] = []
    for p, days in _trip_plans(pls, dates):
        votes: dict = {}
        for r in odds:                                    # GEFS per day (already counted by the screen)
            if r.get("source") == "gefs" and r.get("place") == p["id"] and r.get("date") in days \
                    and r.get("hazard") in thr and r.get("p") not in ("", None):
                votes.setdefault(r["date"], {}).setdefault("noaa", {})[r["hazard"]] = float(r["p"])
        mem = {r["date"]: r["totals"] for r in odds if r.get("hazard") == "members" and r.get("place") == p["id"]}
        stay_m: dict = {}                                 # step 3 C2: each member's whole-stay total, for the 20 dots
        stay_t: dict = {}                                 # step 3 C2: which blocks have snow falling, for the band
        own = _own_window(p)                              # step 3 3.1: the stay is the plan's own window
        if own is None and all(d in mem for d in days):   # GEFS over the whole stay from the GRIB members
            st = _stay_shares([mem[d] for d in days], thr)
            if st:
                votes["stay"] = {"noaa": st}
                common = set.intersection(*(set(mem[d]) for d in days))
                stay_m["noaa"] = [sum(mem[d][m] for d in days) for m in sorted(common)]
        wins = [(d, *_day_window(d)) for d in days] + \
            [("stay", *(own or (_day_window(days[0])[0], _day_window(days[-1])[1])))]
        stay_runs: dict = {}
        try:
            fam, g = src.families(p["lat"], p["lon"], wins, thr)
        except Exception as e:  # noqa: BLE001
            fam, g = {}, [f"ensembles: {type(e).__name__}: {e}"[:160]]
        gaps += [f"trip {p['id']} {x}"[:160] for x in g]
        for key, by in fam.items():
            for f, ps in by.items():
                c = CENTRES.get(f, f)
                if key == "stay" and ps.get("init_utc") and c not in stay_runs:
                    stay_runs[c] = ps["init_utc"]
                if key == "stay" and isinstance(ps.get("timing"), dict) and c not in stay_t:
                    stay_t[c] = ps["timing"]              # timing from all three (the GRIB GEFS has no 3-hour blocks)
                if c in votes.get(key, {}) and not ps.get("town"):      # the GRIB GEFS vote stands where it exists, but for the town formula
                    continue
                share = {hz: ps[hz] for hz in thr if hz in ps}
                if key == "stay" and "snow_hi" in thr:    # major storm over the stay: 4 in within one day
                    dm = [(fam.get(d) or {}).get(f, {}).get("members") for d in days]
                    st = _stay_shares(dm, thr, bool(ps.get("town"))) if all(dm) else None
                    if st:
                        share["snow_hi"] = st["snow_hi"]
                votes.setdefault(key, {})[c] = share
                if key == "stay" and isinstance(ps.get("members"), dict) and (c not in stay_m or ps.get("town")):
                    stay_m[c] = [float(v) for v in ps["members"].values() if v is not None]
        if stay_m and p.get("role") == "plan":
            asks.append((p, wins[-1:], votes))
        if stay_t:
            votes["stay_timing"] = stay_t
        if stay_runs:
            votes["stay_runs"] = stay_runs
        if own is not None and votes.get("stay"):
            votes["stay_window"] = [cards.utc_text(own[0]), cards.utc_text(own[1])]
        if stay_m:
            votes["stay_members"] = {c: sorted(round(v, 4) for v in vs) for c, vs in stay_m.items() if vs}
        out[p["id"]] = votes
    for p, stay, votes in asks:                           # WeatherNext last: it is counted in nothing, so it may cost nothing
        try:
            side, g = src.beside(p["lat"], p["lon"], stay, thr)
        except Exception as e:  # noqa: BLE001
            side, g = {}, [f"beside: {type(e).__name__}: {e}"[:160]]
        gaps += [f"trip {p['id']} {x}"[:160] for x in g]
        votes["stay_beside"] = {f: sorted(round(float(v), 4) for v in e["members"].values())
                                for f, e in (side.get("stay") or {}).items() if e.get("members")}
    return out


def _short_share(odds: list[dict], place: str, d: str, hz: str) -> float | None:
    """The National Blend's chance for a trip day (its largest 6-hour block"""
    ps = [float(r["p"]) for r in odds if r.get("source") == "nbm" and r.get("place") == place and not r.get("partial")
          and r.get("date") == d and r.get("hazard") == hz and r.get("p") not in ("", None)]
    return max(ps) if ps else None


def _mean_votes(v: dict, hz: str) -> float | None:
    ps = [x[hz] for x in v.values() if x.get(hz) is not None]
    return sum(ps) / len(ps) if ps else None


def blend_votes(today: date, odds: list[dict], src: "Sources", gaps: list[str]) -> list[dict]:
    """"""
    bc = wcfg().get("blend_score") or {}
    if not bc.get("places"):
        return []
    thr = {hz: v for hz, v in cfg()["gefs"]["hazards"].items() if hz in ("snow_lo", "snow_hi")}
    pl = config.load("places")["places"]
    days = [(today + timedelta(days=i)).isoformat() for i in range(1, int(bc.get("days", 7)) + 1)]
    out = []
    extra = {x["id"]: x for x in bc.get("extra") or []}      # scored only: never screened, never shown (step 4 Q4)
    for pid in list(bc["places"]) + list(extra):
        st = extra.get(pid) or pl.get(pid) or {}
        if st.get("lat") is None:
            gaps.append(f"blend {pid}: no coordinates")
            continue
        wins = [(d, *_day_window(d)) for d in days]
        try:
            fam, g = (src.split_families or src.families)(st["lat"], st["lon"], wins, thr)
        except Exception as e:  # noqa: BLE001
            fam, g = {}, [f"ensembles: {type(e).__name__}: {e}"[:160]]
        gaps += [f"blend {pid} {x}"[:160] for x in g]
        for i, d in enumerate(days):
            votes: dict = {}
            for r in odds:
                if r.get("source") == "gefs" and r.get("place") == pid and r.get("date") == d \
                        and r.get("hazard") in thr and r.get("p") not in ("", None):
                    votes.setdefault("noaa", {})[r["hazard"]] = float(r["p"])
            for f, ps in (fam.get(d) or {}).items():
                c = CENTRES.get(f, f)
                if c not in votes:
                    votes[c] = {hz: ps[hz] for hz in thr if ps.get(hz) is not None}
            if not votes:
                continue
            split = {CENTRES.get(f, f): ps["split"] for f, ps in (fam.get(d) or {}).items() if ps.get("split")}
            ways = {CENTRES.get(f, f): ps["ways"] for f, ps in (fam.get(d) or {}).items() if ps.get("ways")}
            nbm = {hz: _short_share(odds, pid, d, hz) for hz in thr}
            out.append({"place": pid, "date": d, "lead_days": i + 1, "votes": votes,
                        "nbm": {k: v for k, v in nbm.items() if v is not None},
                        **({"votes_split": split} if split else {}),
                        **({"votes_ways": ways} if ways else {}),
                        **({"at": {k: st[k] for k in ("name", "lat", "lon", "snow_station")}} if pid in extra else {})})
    return out


def trip_days(pls: list[dict], odds: list[dict], dates: set[str], ens: dict | None = None) -> list[dict]:
    """"""
    from bb import snowstart
    td = wcfg().get("trip_daily") or {}
    out = []
    for p, days in _trip_plans(pls, dates):
        votes = (ens or {}).get(p["id"]) or {}
        for d in days + (["stay"] if votes.get("stay") else []):
            row = {"place": p["id"], "plan_id": p.get("plan_id"), "date": d}
            v = votes.get(d) or {}
            if v:
                short_used = False
                for hz in td.get("hazards", []):
                    sh = None if d == "stay" else _short_share(odds, p["id"], d, hz)
                    row[hz], _ = snowstart.combine({c: x.get(hz) for c, x in v.items()}, sh)
                    short_used = short_used or sh is not None
                row |= {"basis": "ensembles+nbm" if short_used else "ensembles", "votes": v,
                        "families": sorted(v)}
                if d == "stay" and votes.get("stay_members"):
                    row["members_m"] = votes["stay_members"]       # each member's stay total (m), per centre
                if d == "stay" and votes.get("stay_beside"):
                    row["beside_m"] = votes["stay_beside"]         # shown in "What each model says", in no number
                if d == "stay":
                    for k in ("runs", "window"):
                        if votes.get(f"stay_{k}"):
                            row[k] = votes[f"stay_{k}"]
                if d == "stay" and votes.get("stay_timing"):
                    row["timing"] = votes["stay_timing"]           # snow-falling blocks per member, per centre
            elif d == "stay":
                continue
            else:
                for hz in td.get("hazards", []):
                    ps = [float(r["p"]) for r in odds if r.get("place") == p["id"] and r.get("date") == d
                          and not r.get("partial")
                          and r.get("hazard") == hz and r.get("p") not in ("", None)]
                    row[hz] = max(ps) if ps else None
                row["basis"] = "nbm_gefs_max"
            out.append(row)
        if p.get("role") in ("home", "place"):
            mine = [r for r in out if r["place"] == p["id"]]
            for r in mine:
                if r["date"] == "stay":
                    for hz in td.get("hazards", []):
                        by = [x[hz] for x in mine if x["date"] != "stay" and x.get(hz) is not None]
                        if by and r.get(hz) is not None:
                            r[hz] = max(r[hz], *by)
    return out


def is_warning(name: str | None) -> bool:
    """An official product named "... Warning" (a watch, an outlook or a forecast cone is not one)."""
    return "warning" in str(name or "").lower().split()


def default_line(group: str) -> float | None:
    """"""
    return (cfg()["hazards"].get(group) or {}).get("trip_p")


def _line(lp: str | None, group: str, d: str, today: date) -> float | None:
    if lp is None:
        return default_line(group)
    start = datetime.combine(date.fromisoformat(d), datetime.min.time(), TZ)
    lead_h = max(0.0, (date.fromisoformat(d) - today).days * 24.0)
    return tripwires.trip_p(lp, group, start=start, lead_h=lead_h)


def spc_high(o: dict) -> bool:
    """SPC enhanced risk or higher on days 1-3; a 30% (or higher) area on days 4-8 (D1)."""
    if o["day"] <= 3:
        return o["threshold"] in ("ENH", "MDT", "HIGH")
    try:
        v = float(str(o["threshold"]).rstrip("%"))
    except ValueError:
        return False
    return (v / 100.0 if v > 1 else v) >= 0.30 - 1e-9


def spc_what(o: dict) -> str:
    if o["day"] <= 3:
        return f"SPC {SPC_WORD.get(o['threshold'], o['threshold'])} risk of severe storms"
    try:
        v = float(str(o["threshold"]).rstrip("%"))
        return f"SPC {round(v * 100 if v <= 1 else v)}% severe area"
    except ValueError:
        return f"SPC day {o['day']} {o['threshold']}"


def _alert_flags(alerts: list[dict], pid: str, today: date, now: datetime) -> list[dict]:
    """The NWS products in force at a place that the screen follows."""
    out = []
    for a in alerts:
        ev = a.get("event") or ""
        g = "heat" if ev in HEAT_EVENTS else "tropical" if ev in TROP_EVENTS else \
            "rain" if ev in FLOOD_EVENTS and today.month in wcfg()["flood_months"] else \
            wcfg()["warning_groups"].get(ev) or ("wind" if ev in wcfg()["wind_products"] else "coastal" if ev in wcfg()["coastal_products"] else None)
        if g:
            on = (a.get("onset") or a.get("sent") or now.isoformat())
            d = max(datetime.fromisoformat(on.replace("Z", "+00:00")).astimezone(TZ).date(), today)
            # Every day it covers, so one that starts before a trip and runs into it still counts there. The screen's days
            # end at 06Z (1 am in winter), so an advisory "until 1 am Friday" is Thursday's.
            last = max(d, (datetime.fromisoformat(a["ends"].replace("Z", "+00:00")) - timedelta(hours=1, seconds=1)).astimezone(TZ).date()
                       if a.get("ends") else d)
            for i in range((min(last, d + timedelta(days=int(wcfg()["days"]) - 1)) - d).days + 1):
                out.append({"place": pid, "group": g, "date": (d + timedelta(days=i)).isoformat(), "source": "nws",
                            "what": ev, "rise": None if ev in wcfg()["wind_products"] else "first"})
    return out


def _rivers(rec: dict, pls: list[dict], src: "Sources", today: date, gaps: list[str]) -> None:
    """rec["rivers"]"""
    from bb import rivers
    got = {}
    for p in rivers.his_places(pls, today):
        try:
            rows = src.rivers(p["lat"], p["lon"])
            if rows:
                got[p["id"]] = rows
        except Exception as e:  # noqa: BLE001 - a warnings list that didn't come in: no card may call it clear (bb.lastgood.blind)
            gaps.append(f"nws alerts rivers {p['id']}: {type(e).__name__}"[:160])
    if got:
        rec["rivers"] = got


def _tides(cards_: list[dict], pls: list[dict], src: "Sources", now: datetime, gaps: list[str]) -> None:
    """Each coastal flooding card gets the nearest tide gauge's highest water ahead (bb.tide). No gauge, or no answer: the
    card still names the product."""
    at = {p["id"]: p for p in pls}
    for c in cards_:
        p = at.get(c["place"])
        if c["group"] != "coastal" or not p:
            continue
        start, end = _day_window(c["first"])[0], _day_window(c["last"])[1]
        try:
            got = src.tide(p["lat"], p["lon"], max(now, start), end)
            if got:
                c["tide"] = got
        except Exception as e:  # noqa: BLE001
            gaps.append(f"tide {c['place']}: {type(e).__name__}"[:160])


def _rain_more(cards_: list[dict], odds: list[dict]) -> None:
    """Each heavy-rain card with a percentage also carries the chance of the bigger amount, on the days it was tested for. A Flood
    Watch alone gets none: the Blend saying little there would read as an answer to the Watch."""
    m = wcfg()["rain_more"]
    for c in cards_:
        ps = [float(r["p"]) for r in odds if r["hazard"] == m["hazard"] and r["place"] == c["place"] and r["source"] == "nbm"
              and c["first"] <= r["date"] <= c["last"] and int(r["day"]) <= m["days"]] if c["group"] == "rain" and c.get("p_max") is not None else []
        if ps:
            c["more"] = {"p": max(ps), "event_m": m["event_m"]}


def _storm_first(c: dict, back: int) -> str:
    """The storm's first day: the one in the case's id, which stays as days pass, at most `back` days before the card's."""
    began = c["id"][-10:] if re.fullmatch(r"\d{4}-\d\d-\d\d", c["id"][-10:]) else c["first"]
    return min(c["first"], max(began, (date.fromisoformat(c["first"]) - timedelta(days=back)).isoformat()))


def _storm_tested(p: dict, used: list[str], first: str, last: str, today: date) -> bool:
    """The past-storm test covers this number: its two ensembles, near its airports, one or two days not yet begun, up to four days out."""
    from bb import anyplace
    t = wcfg()["rain_storm"]["tested"]
    a, b = date.fromisoformat(first), date.fromisoformat(last)
    if sorted(used) != sorted(wcfg()["rain_storm"]["vote"]) or a < today or (b - a).days >= t["days"] or (b - today).days >= t["ahead_days"]:
        return False
    spots = json.loads((config.ROOT / t["airports"]).read_text())
    return any(anyplace.km(p["lat"], p["lon"], la, lo) <= float(t["near_km"]) for la, lo in spots.values())


def rain_storms(cards_: list[dict], pls: list[dict], src: "Sources", gaps: list[str], today: date) -> None:
    """Each heavy-rain card gets the chance of each amount over all its days together: a storm that crosses midnight can bring
    3 inches with no single day near 2. It counts from the day the case began, so "in all" doesn't drop as the storm goes by (the hours already
    past are the same models' own short-range estimate). The American and European average where both answer, else whatever did. Fewer than `least_votes` ensembles: the card stands as it was, and the gap is written down."""
    m = wcfg()["rain_storm"]
    at = {p["id"]: p for p in pls}
    thr = {str(a): float(a) for a in m["amounts_m"]}
    for c in cards_:
        p = at.get(c["place"])
        if c["group"] != "rain" or not p or c.get("storm"):
            continue
        first = _storm_first(c, int(m["back_days"]))
        start, end = _day_window(first)[0], _day_window(c["last"])[1]
        try:
            got, g = src.rain(p["lat"], p["lon"], [("storm", start, end)], thr)
        except Exception as e:  # noqa: BLE001 - the card stands without it
            got, g = {}, [f"{type(e).__name__}: {e}"]
        gaps += [f"rain {c['place']} {x}"[:160] for x in g]
        votes = {CENTRES.get(f, f): v for f, v in (got.get("storm") or {}).items()}
        if len(votes) < int(m["least_votes"]):
            continue
        used = [f for f in m["vote"] if f in votes]
        used = used if len(used) == len(m["vote"]) else sorted(votes)
        c["storm"] = {"first": first, "last": c["last"], "start_utc": cards.utc_text(start), "end_utc": cards.utc_text(end), "used": used,
                      "tested": _storm_tested(p, used, first, c["last"], today),
                      "odds": [{"m": a, "p": round(sum(votes[f][k] for f in used) / len(used), 4)} for k, a in thr.items()],
                      "votes": {f: {k: round(v[k], 4) for k in thr} for f, v in votes.items()},
                      "runs": {f: v["init_utc"] for f, v in votes.items()}}


def _home_has(f: dict, home: list[dict]) -> bool:
    """"""
    return any(h["group"] == f["group"] and abs((date.fromisoformat(h["date"]) - date.fromisoformat(f["date"])).days) <= 1
               and (h["what"] == f["what"] or (is_warning(h["what"]) and not is_warning(f["what"]))) for h in home if h["source"] == "nws")


def _airport_wind(by_airport: dict[str, list[dict]], rows: list[dict], dates: list[str]) -> list[dict]:
    """Each town's nearby inland airports, a day at a time"""
    at = {(r["place"], r["date"]): float(r["p"]) for r in rows if r.get("p") not in ("", None) and not r.get("partial")}
    out = []
    for pid, got in sorted(by_airport.items()):
        for d in sorted(dates):
            ps = [at.get((a["id"], d)) for a in got]
            if None not in ps:
                mean = sum(ps) / len(ps)
                line = float(wcfg()["airport_wind"]["say_from"]) - 1e-9
                out.append({"place": pid, "date": d, "p": round(mean, 4), "airport": got[0]["name"], "airport_p": ps[0],
                            "said": mean >= line and ps[0] >= line})        # the words quote the nearest one, so it must agree
    return out


def airport_words(x: dict) -> str:
    of = units.render(cfg()["hazards"]["wind"]["event_gust_ms"], "speed", 0)
    return f"{x['airport']}, nearby: {render.pct_text(x['airport_p'])} chance of gusts over {of}. Expect a little less in town"


def town_wind_words(x: dict, pls: list[dict]) -> str:
    """What the tested town chance is a chance of (JC-FL-4): an open spot, as an airport's gauge is, not a street."""
    of = units.render(cfg()["hazards"]["wind"]["event_gust_ms"], "speed", 0)
    name = next((str(p.get("name") or "").split(",")[0] for p in pls if p["id"] == x["place"]), "")
    return f"{render.pct_text(x['p'])} chance of gusts over {of} {date.fromisoformat(x['date']):%a} in the open{' near ' + name if name else ''}"


def heat_line(lp: str | None) -> dict | None:
    return ((cfg()["hazards"].get("heat") or {}).get("criteria") or {}).get(lp) if lp else None


def screen(now: datetime, run: str, src: Sources, root: Path | None = None,
           prev: dict | None = None, use_gefs: bool | None = None) -> dict:
    """One morning's screen. `prev` is the previous screen's record (for jumps and Heads-ups)."""
    today = now.astimezone(TZ).date()
    pls, where, notes = places(now, root)
    gaps: list[str] = []
    odds: list[dict] = []
    dates = _dates(today)
    pts = {p["id"]: (p["lat"], p["lon"]) for p in pls}
    lp_of = {p["id"]: p["line_place"] for p in pls}
    quiet = {p["id"] for p in pls if p.get("covered_by")}      # numbers only: its home base's row does the watching
    # The tested station near home keeps its own scores going (JC-HM-2): its odds go to the ledger, never to a card or a push.
    scored = {p["line_place"] for p in pls if p["role"] == "home" and p["line_place"]} - set(pts)
    if src.scorecard:
        pts |= {s: (config.place(s)["lat"], config.place(s)["lon"]) for s in scored}
        lp_of |= {s: s for s in scored}
    by_airport = {p["id"]: a for p in pls if p["id"] not in quiet and (a := wind_airports(p))}
    airports = {a["id"]: (a["lat"], a["lon"]) for got in by_airport.values() for a in got if a["id"] not in pts}
    air: list[dict] = []
    if pts:
        try:
            rows = src.nbm(today, pts | airports)
            air = [r for r in rows if r.get("hazard") == "gust" and r.get("place") in {a["id"] for got in by_airport.values() for a in got}]
            rows = [r for r in rows if r.get("place") not in airports]
            if rows and rows[0].get("hazard") == "gap":
                gaps.append("nbm: no run pair had every file (7:12 am core 06Z / qmd 00Z, and 6 h back)")
            odds += [dict(r, source="nbm") for r in rows if r.get("hazard") not in ("gap", None)]
        except Exception as e:  # noqa: BLE001
            gaps.append(f"nbm: {type(e).__name__}: {e}"[:160])
        if use_gefs if use_gefs is not None else today.month in wcfg()["gefs_snow_months"]:
            try:
                odds += [dict(r, source="gefs") for r in src.gefs(today, pts) if r.get("hazard") != "gap"]
            except Exception as e:  # noqa: BLE001
                gaps.append(f"gefs: {type(e).__name__}: {e}"[:160])
    # largest odds per wire, as the replay (tripscore.load_forecasts)
    wire: dict[tuple, dict] = {}
    for r in odds:
        if r.get("date") not in dates or r.get("p") in ("", None):
            continue
        lp = lp_of.get(r["place"])
        g = group_for(lp, r["hazard"])
        if g is None:
            continue
        k = (r["place"], g, r["date"])
        p = float(r["p"])
        if k not in wire or p > wire[k]["p"]:
            wire[k] = {"place": r["place"], "group": g, "date": r["date"], "p": p, "source": r["source"],
                       "nbm_p": None, **({"partial": True} if r.get("partial") else {})}
        if r["source"] == "nbm":
            wire[k]["nbm_p"] = max(wire[k]["nbm_p"] or 0.0, p)
    trips: list[dict] = []
    shown: list[dict] = []
    station_wires = [dict(w, line=_line(k[0], w["group"], w["date"], today)) for k, w in sorted(wire.items()) if k[0] in scored]
    wire = {k: w for k, w in wire.items() if k[0] not in scored}
    for k, w in sorted(wire.items()):
        line = _line(lp_of[w["place"]], w["group"], w["date"], today)
        w["line"] = line
        untested = lp_of[w["place"]] is None
        w["untested"] = untested
        if line is None:
            shown.append(dict(w, why="no tuned line here (valid range, Y-a)"))
        elif w["p"] >= line - 1e-9 and w["place"] not in quiet:
            trips.append(dict(w, why=f"{w['group']} odds {w['p']:.2f} at or above {line:.2f}"
                                    + (" (line not tested here)" if untested else "")))
    flags: list[dict] = []
    gusts: dict[str, dict[str, float]] = {}
    heard: set[str] = set()                    # the places whose NWS alerts were read
    for p in sorted(pls, key=lambda p: p["id"] in quiet):
        lat, lon, pid = p["lat"], p["lon"], p["id"]
        if pid in quiet:
            try:
                own = _alert_flags(src.alerts(lat, lon), pid, today, now)
                if p["covered_by"] in heard:   # home unread: wait an hour, rather than say home's own warning twice
                    flags += [f for f in own if not _home_has(f, [h for h in flags if h["place"] == p["covered_by"]])]
            except Exception as e:  # noqa: BLE001
                gaps.append(f"nws alerts {pid}: {type(e).__name__}"[:160])
            continue
        try:
            for o in src.spc(lat, lon, today):
                if o["date"] in dates and (o["day"] >= 4 or o["threshold"] in tripscore.SPC_SLIGHT):
                    flags.append({"place": pid, "group": "severe", "date": o["date"], "source": "spc",
                                  "what": spc_what(o), "rise": "two" if spc_high(o) else None})
        except Exception as e:  # noqa: BLE001
            gaps.append(f"spc {pid}: {type(e).__name__}"[:160])
        try:
            flags += _alert_flags(src.alerts(lat, lon), pid, today, now)
            heard.add(pid)
        except Exception as e:  # noqa: BLE001
            gaps.append(f"nws alerts {pid}: {type(e).__name__}"[:160])
        try:
            gusts[pid] = {d: round(ms, 2) for d, ms in sorted(src.gusts(lat, lon).items()) if d in dates}
            for d, ms in gusts[pid].items():
                if ms >= cfg()["hazards"]["wind"]["event_gust_ms"]:
                    flags.append({"place": pid, "group": "wind", "date": d, "source": "nws_grid", "rise": "two", "gust_ms": ms,
                                  "what": gust_words(ms)})
        except Exception as e:  # noqa: BLE001
            gaps.append(f"nws gusts {pid}: {type(e).__name__}"[:160])
        crit = heat_line(p["line_place"])
        if crit and today.month in wcfg()["heat_months"]:
            try:
                hi = src.heat_index(lat, lon)
                two = crit.get("two_day_k")

                def warm(x: date) -> bool:
                    return two is not None and hi.get(x.isoformat(), 0.0) >= two - 1e-9

                for d in sorted(x for x in hi if x in dates):
                    dd = date.fromisoformat(d)
                    if hi[d] >= crit["advisory_k"] - 1e-9 or (warm(dd) and (warm(dd - timedelta(days=1))
                                                                          or warm(dd + timedelta(days=1)))):
                        flags.append({"place": pid, "group": "heat", "date": d, "source": "nws_grid",
                                      "what": f"forecast heat index at the {crit['office']} advisory level",
                                      "k": round(hi[d], 2)})
            except Exception as e:  # noqa: BLE001
                gaps.append(f"heat index {pid}: {type(e).__name__}"[:160])
        if today.month in wcfg()["nhc"]["months"]:
            try:
                for name in src.cones(lat, lon):
                    flags.append({"place": pid, "group": "tropical", "date": today.isoformat(), "source": "nhc",
                                  "what": f"inside NHC's forecast cone for {name}", "rise": "two"})
            except Exception as e:  # noqa: BLE001
                gaps.append(f"nhc cone {pid}: {type(e).__name__}"[:160])
    # model jump and Heads-up need the previous screen on the same footing (B11)
    jumps: list[dict] = []
    headups: list[dict] = []
    pts_jump = cfg()["hazards"]["model_jump"]["points"] / 100.0
    airport_wind = _airport_wind(by_airport, air, dates)
    in_town = towns({"places": pls})
    town_wind: list[dict] = []
    try:
        town_wind = src.town_wind([p for p in pls if p["id"] in in_town and p["id"] not in quiet], gusts, today)
    except Exception as e:  # noqa: BLE001
        gaps.append(f"town wind: {type(e).__name__}: {e}"[:160])
    said_town = town_wind if wcfg()["town_wind"]["shown"] else []         # off: still worked out and scored, on no card or push
    for x in said_town:
        if x["p"] >= cfg()["hazards"]["wind"]["trip_p"] - 1e-9:
            flags.append({"place": x["place"], "group": "wind", "date": x["date"], "source": "town_wind", "rise": None, "what": town_wind_words(x, pls)})
    fitted = {(x["place"], x["date"]) for x in said_town}
    spoken = wind_words({"places": pls, "flags": flags})
    for x in airport_wind:
        if x["said"] and (x["place"], x["date"]) not in spoken and (x["place"], x["date"]) not in fitted:
            flags.append({"place": x["place"], "group": "wind", "date": x["date"], "source": "airports", "rise": None,       # never a push
                          "what": airport_words(x)})
    p_base = cfg()["heads_up"]["p_base"]
    prev_wire = {(w["place"], w["group"], w["date"]): w for w in (prev or {}).get("wires", [])}
    prev_day = (prev or {}).get("local_date")
    homes_at = {p["id"]: p["line_place"] for p in pls if p["role"] == "home"}
    consecutive = prev_day == (today - timedelta(days=1)).isoformat()
    for k, w in sorted(wire.items()):
        pw = prev_wire.get(k)
        if not pw and w["place"] in homes_at:
            pw = prev_wire.get((homes_at[w["place"]], w["group"], w["date"]))
            pw = pw and dict(pw, nbm_p=None)      # enough for a second morning running, never for a shift
        if not (pw and consecutive) or w["place"] in quiet or w.get("partial") or pw.get("partial"):
            continue                      # what is left of a day isn't the same question as the whole day
        if w.get("nbm_p") is not None and pw.get("nbm_p") is not None \
                and abs(w["nbm_p"] - pw["nbm_p"]) >= pts_jump - 1e-9 and w["line"] is not None \
                and not (w["group"] == "wind" and w["place"] in in_town):          # a chance no one is shown can't shift
            jumps.append({"place": w["place"], "group": w["group"], "date": w["date"],
                          "from": pw["nbm_p"], "to": w["nbm_p"]})
        if w["line"] is not None and w["p"] >= p_base - 1e-9 and pw["p"] >= p_base - 1e-9:
            headups.append({"place": w["place"], "group": w["group"], "date": w["date"], "p": w["p"],
                            "prev_p": pw["p"]})
    def standing(f: dict) -> tuple:              # a gust forecast names its day; the others stand for the place
        return f["place"], f["group"], f["source"], f["date"] if f.get("gust_ms") else None
    prev_flags = {standing(f) for f in (prev or {}).get("flags", []) if f.get("rise") == "two"}
    for f in flags:
        if f.get("rise") == "first" or (f.get("rise") == "two" and consecutive
                                        and standing(f) in prev_flags):
            headups.append({"place": f["place"], "group": f["group"], "date": f["date"], "p": None,
                            "official": f["what"]})
    wn3_shown: dict = {"label": "WeatherNext, not scored (Owner 13 Dec: show only; the Scorekeeper scores it live)"}
    for p in pls:
        key = None if p["id"] in quiet else p["line_place"]
        try:
            s = src.wn3(key) if key else None
            if s is not None:       # WeatherNext is fetched at the stations: its card and its scores name the one it read
                wn3_shown[p["id"]] = wn3_days(s) | ({} if key == p["id"] else {"station": key})
        except Exception as e:  # noqa: BLE001
            gaps.append(f"wn3 {p['id']}: {type(e).__name__}"[:160])
    ens: dict = {}
    if today.month in wcfg()["gefs_snow_months"]:
        ens = trip_ensembles(pls, odds, dates, src, now, gaps)
        blend = blend_votes(today, odds, src, gaps) if src.scorecard else []
    else:
        blend = []
    wpc_shown: dict = {}
    if src.wpc is not None and today.month in wcfg()["gefs_snow_months"]:
        for p in pls:
            if p["id"] in quiet:
                continue
            try:
                r = src.wpc(p["lat"], p["lon"], now)
                wpc_shown[p["id"]] = {"cycle_utc": r.get("cycle_utc"), "periods": r.get("periods", [])}
            except Exception as e:  # noqa: BLE001
                gaps.append(f"wpc {p['id']}: {type(e).__name__}"[:160])
    rec = {"schema": SCHEMA, "run": run, "at_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "local_date": today.isoformat(), "where": where, "places": pls, "notes": notes,
           "wires": [wire[k] for k in sorted(wire)], "trips": trips, "flags": flags, "jumps": jumps,
           "headups": headups, "shown": shown, "gaps": gaps,
           "wn3": wn3_shown, "wpc_shown": wpc_shown, "trip_days": trip_days(pls, odds, dates, ens),
           "blend_days": blend, "nws_gusts": gusts, **({"airport_wind": airport_wind} if airport_wind else {}), **({"town_wind": town_wind} if town_wind else {}), **({"station_wires": station_wires} if station_wires else {})}
    rec["cards"] = cards_from(rec, prev)
    _rivers(rec, pls, src, today, gaps)
    _tides(rec["cards"], pls, src, now, gaps)
    _rain_more(rec["cards"], odds)
    rain_storms(rec["cards"], pls, src, gaps, today)
    save_pull(rec, src)
    return rec


def save_pull(rec: dict, src: "Sources") -> None:
    if src.last is not None:
        rec["last_good"] = src.last.dump()
        rec["kept"] = src.last.kept()
        rec["gaps"] += [e for e in src.last.errors if e not in rec["gaps"]]
    pull = src.keep.dump() if src.keep is not None else {}
    if pull:
        rec["ens_pull"] = pull


def cards_from(rec: dict, prev: dict | None = None) -> list[dict]:
    """Watching cases: one per place and hazard, consecutive dates merged (a two-day storm is one
    case, as tripscore). Level: heads_up if any date in it is a Heads-up, else watching."""
    hits: dict[tuple, dict[str, dict]] = {}
    for t in rec["trips"]:
        hits.setdefault((t["place"], t["group"]), {})[t["date"]] = {"why": t["why"], "p": t["p"],
                                                                     "source": t.get("source"),
                                                                     "partial": t.get("partial")}
    for f in rec["flags"]:
        hits.setdefault((f["place"], f["group"]), {}).setdefault(f["date"], {"why": f["what"], "p": None})
    since = {p["id"]: p["from"] for p in rec.get("places", []) if p.get("from") and not p.get("here")}
    # step 1 F2 1.4: ...and only up to its last day; a watch never outlives the plan that brought the place in
    until = {p["id"]: p["to_date"] for p in rec.get("places", []) if p.get("role") == "plan" and p.get("to_date") and not p.get("here")}
    folded: dict[tuple, dict] = {}
    for j in rec["jumps"]:
        if j["date"] in hits.get((j["place"], j["group"]), {}) and j["date"] >= since.get(j["place"], ""):
            folded[(j["place"], j["group"], j["date"])] = {"date": j["date"], "from": j["from"], "to": j["to"]}
            continue
        hits.setdefault((j["place"], "jump"), {}).setdefault(
            j["date"], {"why": f"{j['group']} odds moved {render.pct_text(j['from'])} to {render.pct_text(j['to'])}", "p": None})
    for key in list(hits):
        by = {d: h for d, h in hits[key].items() if since.get(key[0], "") <= d <= until.get(key[0], "9999-12-31")}
        if by:
            hits[key] = by
        else:
            del hits[key]
    hu = {(h["place"], h["group"], h["date"]) for h in rec["headups"]}
    official = {(h["place"], h["group"], h["date"]): h["official"] for h in rec["headups"] if h.get("official")}
    warned: dict[tuple, list[str]] = {}        # every warning by name: two flags on one date must not hide one
    for h in rec["headups"]:
        if is_warning(h.get("official")):
            warned.setdefault((h["place"], h["group"], h["date"]), []).append(h["official"])
    untested = {(t["place"], t["group"]) for t in rec["trips"] if t.get("untested")}
    in_town, windy = towns(rec), wind_words(rec)
    near = {(x["place"], x["date"]): x for x in rec.get("airport_wind") or [] if x["said"]}
    fitted = {(x["place"], x["date"]): x for x in (rec.get("town_wind") or [] if wcfg()["town_wind"]["shown"] else [])}       # tomorrow's tested chance, where there is one
    gust = {(f["place"], f["date"]): f["gust_ms"] for f in rec["flags"] if f.get("gust_ms")}
    out = []
    old_cases = [c for c in (prev or {}).get("cards", [])]
    taken: set[str] = set()

    def case_id(pl: str, g: str, first: str, last: str) -> str:
        """The same case keeps its id from screen to screen (B11: compare the same thing): a run of
        dates for this place and hazard that overlaps or touches yesterday's case is that case,
        even as its first day passes or the spell grows. Otherwise a new id from its first date."""
        a, b = date.fromisoformat(first), date.fromisoformat(last)
        for c in old_cases:
            if c["place"] == pl and c["group"] == g and c["id"] not in taken \
                    and date.fromisoformat(c["first"]) <= b + timedelta(days=1) \
                    and date.fromisoformat(c["last"]) >= a - timedelta(days=1):
                taken.add(c["id"])
                return c["id"]
        return f"sw-{pl}-{g}-{first}"

    for (pl, g), by in sorted(hits.items()):
        run: list[str] = []
        for d in sorted(by) + [None]:
            if run and (d is None or date.fromisoformat(d) - date.fromisoformat(run[-1]) > timedelta(days=1)):
                ps = [by[x]["p"] for x in run if by[x]["p"] is not None]
                c = {"id": case_id(pl, g, run[0], run[-1]), "place": pl, "group": g, "first": run[0], "last": run[-1],
                     "level": "heads_up" if any((pl, g, x) in hu for x in run) else "watching",
                     "p_max": max(ps) if ps else None, "why": by[run[0]]["why"]}
                if ps:
                    top = max((by[x] for x in run if by[x]["p"] is not None), key=lambda h: h["p"])
                    c["source"] = top.get("source")
                    if top.get("partial"):
                        c["rest_of_day"] = True      # the number covers only what is left of today
                off = next((official[(pl, g, x)] for x in run if (pl, g, x) in official), None)
                names = sorted({n for x in run for n in warned.get((pl, g, x), [])})
                if off:
                    c["official"] = names[0] if names else off
                if names:
                    c["warnings"] = names
                if g == "wind" and pl in in_town:
                    say = [s for x in run for s in windy.get((pl, x), [])]
                    if say:
                        top_ms = max((gust[(pl, x)] for x in run if (pl, x) in gust), default=None)
                        product = next((s for s in say if s in wcfg()["wind_products"]), None)
                        c.update(p_max=None, why="; ".join(dict.fromkeys(say)),
                                 official=names[0] if names else product or (gust_words(top_ms) if top_ms else say[0]))
                        if top_ms:
                            c["gust_ms"] = top_ms
                        c.pop("source", None)
                        c.pop("rest_of_day", None)
                    else:
                        if ps:
                            c["reads_low"] = True
                        # the airports' words, from the windiest day of the spell, also beside the town's own chance
                        at = max((near[(pl, x)] for x in run if (pl, x) in near), key=lambda x: x["airport_p"], default=None)
                        if at:
                            c["airport"], c["airport_words"] = at["airport"], airport_words(at)
                            if not ps:
                                c["why"] = c["airport_words"]
                    town = next((fitted[(pl, x)] for x in run if (pl, x) in fitted), None)
                    if town:
                        c["town"] = {"p": town["p"], "date": town["date"], "words": town_wind_words(town, rec["places"])}
                        if not say:              # it replaces the Blend's own chance and the airports' words
                            c.update(p_max=None, why=c["town"]["words"])
                            for k in ("reads_low", "airport", "airport_words", "source", "rest_of_day"):
                                c.pop(k, None)
                if (pl, g) in untested and not c.get("town"):
                    c["untested"] = True
                sh = [folded[(pl, g, x)] for x in run if (pl, g, x) in folded]
                if sh:   # the biggest shift inside the case
                    c["shift"] = max(sh, key=lambda f: abs(f["to"] - f["from"]))
                out.append(c)
                run = []
            if d is not None:
                run.append(d)
    return out


# ---------------------------------------------------------------- records


def runs_dir(root: Path | None = None) -> Path:
    return (root or config.ROOT) / wcfg()["out_dir"]


def latest(root: Path | None = None, before: str | None = None) -> dict | None:
    """The newest screen record (optionally strictly before a run id)."""
    d = runs_dir(root)
    if not d.exists():
        return None
    names = sorted(p.name for p in d.glob("*.json"))
    if before:
        names = [n for n in names if n < f"{before}.json"]
    return json.loads((d / names[-1]).read_text()) if names else None


def write(rec: dict, root: Path | None = None) -> Path:
    p = runs_dir(root) / f"{rec['run']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    write_answers(rec, root)
    return p


def write_answers(rec: dict, root: Path | None = None) -> list[str]:
    """Step 3 3.1: each trip's stay becomes its plan question's answer record (bb.answers.from_watch). A failure here
    is a note on the record's summary line, never a stopped screen."""
    from bb import answers
    try:
        return answers.from_watch(rec, root)
    except Exception as e:  # noqa: BLE001
        print(f"answers: not written ({type(e).__name__}: {str(e)[:120]})", file=sys.stderr)
        return []


def ens_keep(now: datetime, root: Path | None = None):
    """The last good ensemble pull from the screens and the hourly refreshes (bb.enskeep)."""
    from bb import enskeep
    return enskeep.load([runs_dir(root), (root or config.ROOT) / wcfg()["refresh"]["out_dir"]], now)


def with_last_good(src: Sources, now: datetime, root: Path | None = None) -> Sources:
    """`src`, answering from the last good reading when the Blend or the Weather Service is down (bb.lastgood)."""
    from bb import lastgood
    return lastgood.wrap(src, lastgood.load([runs_dir(root), (root or config.ROOT) / wcfg()["refresh"]["out_dir"]], now))


def summary(rec: dict) -> list[str]:
    out = [f"screen {rec['run']} ({rec['local_date']}): {len(rec['places'])} places, {len(rec['wires'])} wires, "
           f"{len(rec['trips'])} trips, {len(rec['flags'])} flags, {len(rec['jumps'])} jumps, "
           f"{len(rec['headups'])} Heads-up days, {len(rec['gaps'])} gaps"]
    for c in rec["cards"]:
        pc = f" {render.pct_text(c['p_max'])}" if c["p_max"] is not None else ""
        out.append(f"  {c['level']:9} {c['place']} {c['group']} {c['first']}..{c['last']}{pc}: {c['why']}")
    out += [f"  note: {n}" for n in rec["notes"]] + [f"  gap: {g}" for g in rec["gaps"]]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.watch", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("screen")
    sc.add_argument("--run", required=True)
    sc.add_argument("--at")
    sc.add_argument("--root")
    sh = sub.add_parser("show")
    sh.add_argument("--run")
    sh.add_argument("--root")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else None
    if a.cmd == "show":
        rec = json.loads((runs_dir(root) / f"{a.run}.json").read_text()) if a.run else latest(root)
        if not rec:
            print("no screen record")
            return 1
        print("\n".join(summary(rec)))
        return 0
    now = datetime.fromisoformat(a.at.replace("Z", "+00:00")) if a.at else datetime.now(timezone.utc)
    rec = screen(now, a.run, with_last_good(live_sources(keep=ens_keep(now, root)), now, root), root, prev=latest(root, before=a.run))
    p = write(rec, root)
    print("\n".join(summary(rec)))
    print(f"wrote {p}")
    return 0 if not rec["gaps"] else 1


if __name__ == "__main__":
    sys.exit(main())
