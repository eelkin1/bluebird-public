"""The Standing Watch trip-wire replay, winters 2024-25 and 2025-26 (Product Document section 18;
level 2.6). Part 1: what really happened, per place and local day.

Truth per place and local date (America/New_York), SI:
- ACIS official daily values: snowfall (m), precipitation (m), minimum temperature (K). "T" is a
  trace (0); "M" is missing (None, so the day is not counted for that hazard).
- IEM ASOS observations: the day's highest reported gust (m/s) and whether any freezing rain or
  freezing drizzle was reported (the ice proxy).
- IEM local storm reports: a severe report (wind damage, measured gust, hail, tornado) within
  `severe_radius_m` of the station.

    python -m bb.tripreplay truth [--winter 2024-25] [--place krdu]
    python -m bb.tripreplay spc [--place krdu]      (SPC outlooks at the place, days 1-8)

Writes `data/tripwire/truth_<place>_<winter>.csv`; a rerun skips files that exist.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from bb import config, grib

TZ = ZoneInfo("America/New_York")
KT_TO_MS = 0.514444
IN_TO_M = 0.0254
FIELDS = ["date", "snow_m", "precip_m", "min_k", "gust_ms", "fzra", "severe", "hi_max_k", "heat_vtec", "trop_vtec"]


def cfg() -> dict:
    return config.load("tripwires")


def out_dir() -> Path:
    return config.ROOT / cfg()["replay"]["out_dir"]


def seasons() -> dict:
    """Every replay season: the 2.6 winters and (level 4.5) the warm season."""
    r = cfg()["replay"]
    return {**r["winters"], **r.get("warm", {})}


def winter_dates(winter: str) -> tuple[date, date]:
    a, b = seasons()[winter]
    return date.fromisoformat(a), date.fromisoformat(b)


# --- ACIS ------------------------------------------------------------------------------------

def acis_url(sid: str, start: date, end: date) -> str:
    params = json.dumps({"sid": sid, "sdate": start.isoformat(), "edate": end.isoformat(),
                         "elems": "mint,pcpn,snow"}, separators=(",", ":"))
    return "https://data.rcc-acis.org/StnData?params=" + quote(params)


def _acis_num(v: str) -> float | None:
    v = v.strip()
    if v in ("M", "", "S"):
        return None
    if v == "T":
        return 0.0
    return float(v.rstrip("AS"))


def parse_acis(text: str) -> dict[str, dict]:
    out = {}
    for d, mint, pcpn, snow in json.loads(text)["data"]:
        mn, pc, sn = _acis_num(mint), _acis_num(pcpn), _acis_num(snow)
        out[d] = {"min_k": None if mn is None else round((mn - 32) * 5 / 9 + 273.15, 3),
                  "precip_m": None if pc is None else round(pc * IN_TO_M, 5),
                  "snow_m": None if sn is None else round(sn * IN_TO_M, 4)}
    return out


# --- IEM ASOS --------------------------------------------------------------------------------

def asos_url(station: str, start: date, end: date) -> str:
    end1 = end + timedelta(days=1)
    q = [("station", station), ("data", "gust"), ("data", "wxcodes"), ("data", "tmpf"), ("data", "dwpf"),
         ("year1", start.year), ("month1", start.month), ("day1", start.day),
         ("year2", end1.year), ("month2", end1.month), ("day2", end1.day),
         ("tz", "America/New_York"), ("format", "onlycomma"), ("missing", "empty"), ("trace", "empty")]
    return "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?" + urlencode(q)


def parse_asos(text: str) -> dict[str, dict]:
    """Local day -> highest gust (m/s, None if no gust reported), any FZRA/FZDZ, and the highest
    heat index (K, None without a temperature and dew point pair)."""
    out: dict[str, dict] = {}
    for row in csv.DictReader(io.StringIO(text)):
        day = row["valid"][:10]
        d = out.setdefault(day, {"gust_ms": None, "fzra": False, "obs": 0, "hi_max_k": None})
        if row.get("tmpf") and row.get("dwpf"):
            hi = heat_index_k(f_to_k(float(row["tmpf"])), f_to_k(float(row["dwpf"])))
            d["hi_max_k"] = hi if d["hi_max_k"] is None else max(d["hi_max_k"], hi)
        d["obs"] += 1
        if row.get("gust"):
            g = round(float(row["gust"]) * KT_TO_MS, 2)
            d["gust_ms"] = g if d["gust_ms"] is None else max(d["gust_ms"], g)
        wx = row.get("wxcodes") or ""
        if "FZRA" in wx or "FZDZ" in wx:
            d["fzra"] = True
    return out


def f_to_k(f: float) -> float:
    return (f - 32.0) * 5.0 / 9.0 + 273.15


def heat_index_k(t_k: float, td_k: float) -> float:
    """NWS heat index (Rothfusz regression with the NWS adjustments; the simple formula below
    80 °F), from temperature and dew point in kelvin. The formula is in °F by definition."""
    t = (t_k - 273.15) * 9.0 / 5.0 + 32.0
    tc, tdc = t_k - 273.15, td_k - 273.15
    rh = 100.0 * math.exp(17.625 * tdc / (243.04 + tdc)) / math.exp(17.625 * tc / (243.04 + tc))
    rh = min(100.0, max(0.0, rh))
    hi = 0.5 * (t + 61.0 + (t - 68.0) * 1.2 + rh * 0.094)
    if (hi + t) / 2.0 >= 80.0:
        hi = (-42.379 + 2.04901523 * t + 10.14333127 * rh - 0.22475541 * t * rh - 0.00683783 * t * t
              - 0.05481717 * rh * rh + 0.00122874 * t * t * rh + 0.00085282 * t * rh * rh
              - 0.00000199 * t * t * rh * rh)
        if rh < 13.0 and 80.0 <= t <= 112.0:
            hi -= ((13.0 - rh) / 4.0) * math.sqrt((17.0 - abs(t - 95.0)) / 17.0)
        elif rh > 85.0 and 80.0 <= t <= 87.0:
            hi += ((rh - 85.0) / 10.0) * ((87.0 - t) / 5.0)
    return round((hi - 32.0) * 5.0 / 9.0 + 273.15, 2)


# --- IEM VTEC products at the point (heat and tropical wires, level 4.5) --------------------

def vtec_url(lat: float, lon: float, start: date, end: date) -> str:
    return ("https://mesonet.agron.iastate.edu/json/vtec_events_bypoint.py?"
            + urlencode({"lat": lat, "lon": lon, "sdate": start.isoformat(),
                         "edate": (end + timedelta(days=1)).isoformat()}))


def parse_vtec(text: str, codes: list[str]) -> set[str]:
    """Local days on which any product with these phenomena.significance codes was in effect
    (issue to expire, both ends included). An expire before the issue (IEM's sentinel for
    an event cancelled before it began) counts the issue day only."""
    days = set()
    for e in json.loads(text).get("events", []):
        if f"{e.get('phenomena')}.{e.get('significance')}" not in codes:
            continue
        a = datetime.fromisoformat(e["issue"].replace("Z", "+00:00")).astimezone(TZ).date()
        b = datetime.fromisoformat(e["expire"].replace("Z", "+00:00")).astimezone(TZ).date()
        d = a
        while d <= max(a, b):
            days.add(d.isoformat())
            d += timedelta(days=1)
    return days


# --- IEM local storm reports ----------------------------------------------------------------

def lsr_url(wfo: str, start: date, end: date) -> str:
    end1 = end + timedelta(days=2)
    return (f"https://mesonet.agron.iastate.edu/geojson/lsr.geojson?sts={start:%Y%m%d}0000"
            f"&ets={end1:%Y%m%d}0000&wfos={wfo}")


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def parse_lsr(text: str, lat: float, lon: float, radius_m: float, types: list[str]) -> set[str]:
    days = set()
    for f in json.loads(text).get("features", []):
        p = f.get("properties", {})
        if p.get("typetext") not in types:
            continue
        lo, la = f["geometry"]["coordinates"][:2]
        if haversine_m(lat, lon, la, lo) <= radius_m:
            t = datetime.strptime(p["valid"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=ZoneInfo("UTC"))
            days.add(t.astimezone(TZ).date().isoformat())
    return days


# --- assemble --------------------------------------------------------------------------------

def truth_rows(place: str, winter: str, getter=grib.http_get) -> list[dict]:
    start, end = winter_dates(winter)
    return truth_span(place, start, end, getter)


def truth_span(place: str, start: date, end: date, getter=grib.http_get) -> list[dict]:
    """The replay's daily truth for any span of days (level 5.3: the Scorekeeper verifies the live
    screen with exactly the truth its lines were tuned on)."""
    pl = config.place(place)
    c = cfg()["replay"]
    acis = parse_acis(getter(acis_url(pl["acis"], start, end)).decode())
    if pl.get("acis_snow"):            # a station without snowfall borrows a nearby COOP's
        snow = parse_acis(getter(acis_url(pl["acis_snow"], start, end)).decode())
        for k, v in acis.items():
            v["snow_m"] = snow.get(k, {}).get("snow_m")
    # one request per source and winter: IEM throttles its ASOS service (HTTP 429)
    asos = parse_asos(getter(asos_url(pl["asos"], start, end)).decode())
    severe = parse_lsr(getter(lsr_url(pl["wfo"], start, end)).decode(), pl["lat"], pl["lon"],
                       c["severe_radius_m"], c["lsr_types"])
    vt = cfg()["replay"]
    vtext = getter(vtec_url(pl["lat"], pl["lon"], start, end)).decode()
    heat, trop = parse_vtec(vtext, vt["heat_vtec"]), parse_vtec(vtext, vt["trop_vtec"])
    rows = []
    d = start
    while d <= end:
        k = d.isoformat()
        a = acis.get(k, {"min_k": None, "precip_m": None, "snow_m": None})
        o = asos.get(k)
        rows.append({"date": k, **a,
                     "gust_ms": None if o is None else o["gust_ms"],
                     "fzra": None if o is None else o["fzra"],
                     "severe": k in severe,
                     "hi_max_k": None if o is None else o.get("hi_max_k"),
                     "heat_vtec": k in heat, "trop_vtec": k in trop})
        d += timedelta(days=1)
    return rows


def write_truth(place: str, winter: str, rows: list[dict]) -> Path:
    path = out_dir() / f"truth_{place}_{winter}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: "" if r.get(k) is None else r[k] for k in FIELDS})
    return path


def read_truth(place: str, winter: str) -> list[dict]:
    path = out_dir() / f"truth_{place}_{winter}.csv"
    out = []
    with open(path) as f:
        for r in csv.DictReader(f):
            row = {"date": r["date"]}
            for k in ("snow_m", "precip_m", "min_k", "gust_ms", "hi_max_k"):
                row[k] = float(r[k]) if r.get(k) not in (None, "") else None
            for k in ("fzra", "severe", "heat_vtec", "trop_vtec"):   # the last two: warm season only
                row[k] = None if r.get(k) in (None, "") else r[k] == "True"
            out.append(row)
    return out


def events(row: dict, place: str, hz: dict | None = None) -> dict[str, bool | None]:
    """Which hazards met plan thresholds that day (None = unknown: data missing)."""
    hz = hz or cfg()["hazards"]

    def ge(v, t):
        return None if v is None else v >= t - 1e-9

    return {"snow": ge(row["snow_m"], hz["snow"]["event_m"][place]),
            "snow_major": ge(row["snow_m"], hz["snow_major"]["event_m"][place]) if "snow_major" in hz else None,
            "ice": row["fzra"],
            "wind": None if row["gust_ms"] is None and row["fzra"] is None else
                    (row["gust_ms"] or 0.0) > hz["wind"]["event_gust_ms"],
            "cold": None if row["min_k"] is None else row["min_k"] <= hz["cold"]["event_min_k"] + 1e-9,
            "rain": ge(row["precip_m"], hz["rain"]["event_24h_m"]),
            "severe": row["severe"]}


def summary(places: list[str], winters: list[str]) -> list[str]:
    lines = ["place  winter   days  snow  ice  wind  cold  rain  severe  unknown(snow)"]
    for p in places:
        for w in winters:
            rows = read_truth(p, w)
            ev = [events(r, p) for r in rows]
            n = {h: sum(1 for e in ev if e[h]) for h in ("snow", "ice", "wind", "cold", "rain", "severe")}
            unk = sum(1 for e in ev if e["snow"] is None)
            lines.append(f"{p:<6} {w}  {len(rows):>4}  {n['snow']:>4}  {n['ice']:>3}  {n['wind']:>4}  "
                         f"{n['cold']:>4}  {n['rain']:>4}  {n['severe']:>6}  {unk:>5}")
    return lines


# --- SPC outlooks at each place (IEM's point history of SPC outlooks) -----------------------

SPC_DAYS = {1: "CATEGORICAL", 2: "CATEGORICAL", 3: "CATEGORICAL",
            4: "ANY SEVERE", 5: "ANY SEVERE", 6: "ANY SEVERE", 7: "ANY SEVERE", 8: "ANY SEVERE"}


def spc_url(lat: float, lon: float, day: int) -> str:
    return ("https://mesonet.agron.iastate.edu/json/spcoutlook.py?"
            + urlencode({"lat": lat, "lon": lon, "last": 3000, "day": day, "cat": SPC_DAYS[day]}))


def parse_spc(text: str, day: int, winters: list[tuple[date, date]]) -> list[dict]:
    """Outlooks covering the point: the convective day (12Z to 12Z, named by its local start
    date), the outlook day number and its threshold. IEM keeps one outlook per day and number
    (the latest), so a day 2-3 outlook may be a later update than the 7:12 am screen saw (JC-35)."""
    out = []
    for o in json.loads(text).get("outlooks", []):
        d = datetime.strptime(o["utc_issue"][:10], "%Y-%m-%d").date()
        if any(a - timedelta(days=8) <= d <= b + timedelta(days=1) for a, b in winters):
            out.append({"valid": d.isoformat(), "day": day, "threshold": o["threshold"]})
    return out


def spc_rows(place: str, getter=grib.http_get) -> list[dict]:
    pl = config.place(place)
    ws = [winter_dates(w) for w in seasons()]
    rows = []
    for day in SPC_DAYS:
        rows += parse_spc(getter(spc_url(pl["lat"], pl["lon"], day)).decode(), day, ws)
    return sorted(rows, key=lambda r: (r["valid"], r["day"]))


def write_spc(place: str, rows: list[dict]) -> Path:
    path = out_dir() / f"spc_{place}.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["valid", "day", "threshold"])
        w.writeheader()
        w.writerows(rows)
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.tripreplay", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("truth")
    t.add_argument("--winter", action="append")
    t.add_argument("--place", action="append")
    t.add_argument("--force", action="store_true")
    sp = sub.add_parser("spc")
    sp.add_argument("--place", action="append")
    a = ap.parse_args(argv)
    c = cfg()["replay"]
    if a.cmd == "spc":
        for p in a.place or c["places"]:
            rows = spc_rows(p)
            print(f"wrote {write_spc(p, rows).relative_to(config.ROOT)}: {len(rows)} outlooks")
        return 0
    winters = a.winter or list(c["winters"])      # the warm season only when named (--winter 2025-warm)
    places = a.place or c["places"]
    for p in places:
        for w in winters:
            path = out_dir() / f"truth_{p}_{w}.csv"
            if path.exists() and not a.force:
                continue
            write_truth(p, w, truth_rows(p, w))
            print(f"wrote {path.relative_to(config.ROOT)}")
    print("\n".join(summary(places, winters)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
