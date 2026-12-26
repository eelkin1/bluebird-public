"""- Now: the nearest airport's report.
- Hours and days, lower 48 and the other states, for a week: the Weather Service's own grid at the town's square.
- Days past that week, and everywhere abroad: the European and American ensembles, one equal vote each, called "early to say".
- Sun and moon: worked out here. Tides: NOAA's tables for the nearest station. Sea, waves and air: Open-Meteo.
- What really happened, and what is normal: the nearest daily weather stations (ACIS).

A source that doesn't answer is named in a line of its own and the rest still print. A total is counted in the day that holds most
of its own block, never split. SI inside; °F, mph and inches only in `text`."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from bb import config, units
from bb.anyplace import DEFAULT_TZ, km

UTC = timezone.utc
API = "https://api.weather.gov"
WINDS = ["north", "north-northeast", "northeast", "east-northeast", "east", "east-southeast", "southeast", "south-southeast",
         "south", "south-southwest", "southwest", "west-southwest", "west", "west-northwest", "northwest", "north-northwest"]
MOONS = ["new moon", "waxing crescent", "first quarter", "waxing gibbous", "full moon", "waning gibbous", "last quarter", "waning crescent"]
NEW_MOON, MONTH_D = datetime(2000, 1, 6, 18, 14, tzinfo=UTC), 29.530588853


def cfg() -> dict:
    return config.load("plainwx")


def http(url: str, body: dict | None = None, tries: int = 2, timeout: float | None = None) -> bytes:   # pragma: no cover - network
    """One request. The ensembles go through bb.omline (which has a second line); the rest straight, with one more try."""
    if "ensemble-api.open-meteo.com" in url:
        from bb import omline
        return omline.get(url)
    last: Exception | None = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                         headers={"User-Agent": "bluebird-weather-desk", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout or float(cfg()["timeout_s"])) as r:
                return r.read()
        except OSError as e:
            last = e
    raise last  # type: ignore[misc]


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ----- the Weather Service's grid ------------------------------------------------------------------------------------------

DUR = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?")
RATE = {"temperature": "degC", "apparentTemperature": "degC", "dewpoint": "degC", "maxTemperature": "degC", "minTemperature": "degC", "windSpeed": "km/h", "windGust": "km/h"}
SUMS = {"quantitativePrecipitation": "rain_m", "snowfallAmount": "snow_m"}


def _spans(p: dict, key: str) -> list[tuple[datetime, datetime, object]]:
    out = []
    for v in (p.get(key) or {}).get("values") or []:
        start, dur = v["validTime"].split("/")
        d = DUR.fullmatch(dur)
        if d and v.get("value") is not None:
            a = _t(start)
            out.append((a, a + timedelta(days=int(d[1] or 0), hours=int(d[2] or 0)), v["value"]))
    return out


def _si(key: str, v: float) -> float:
    kind = "speed" if key.startswith("wind") else "temperature"
    return units.to_si(float(v), RATE[key], kind) if key in RATE else float(v)


def grid(p: dict) -> dict:
    """{hours: {utc hour: {...}}, blocks: {rain_m: [(start, end, m)], snow_m: ...}, highs, lows}. A block value holds for its hours."""
    names = {"temperature": "t_k", "apparentTemperature": "feels_k", "dewpoint": "dew_k", "windSpeed": "wind_ms", "windGust": "gust_ms", "windDirection": "dir",
             "relativeHumidity": "rh", "skyCover": "cloud", "probabilityOfPrecipitation": "wet", "probabilityOfThunder": "thunder", "visibility": "vis_m"}
    hours: dict[datetime, dict] = {}
    for key, name in names.items():
        for a, b, v in _spans(p, key):
            x = _si(key, v) / (100 if name in ("rh", "cloud", "wet", "thunder") else 1)
            while a < b:
                hours.setdefault(a, {})[name] = x
                a += timedelta(hours=1)
    for a, b, v in _spans(p, "weather"):
        words = [" ".join(str(w[k]).replace("_", " ") for k in ("coverage", "intensity", "weather") if w.get(k)) for w in v if w.get("weather")]
        while a < b:
            hours.setdefault(a, {})["words"] = words
            a += timedelta(hours=1)
    return {"hours": {h: x for h, x in sorted(hours.items()) if "t_k" in x},
            "blocks": {n: [(a, b, v / 1000) for a, b, v in _spans(p, k)] for k, n in SUMS.items()},
            "highs": [(a, b, _si("maxTemperature", v)) for a, b, v in _spans(p, "maxTemperature")],
            "lows": [(a, b, _si("minTemperature", v)) for a, b, v in _spans(p, "minTemperature")]}


def _middle(a: datetime, b: datetime, tz: ZoneInfo) -> date:
    return (a + (b - a) / 2).astimezone(tz).date()


def _toward(xs: list[tuple[float, float]]) -> float | None:
    """The mean direction the wind comes from, weighted by its speed."""
    x, y = sum(w * math.cos(math.radians(d)) for w, d in xs), sum(w * math.sin(math.radians(d)) for w, d in xs)
    return None if not xs or math.hypot(x, y) < 1e-6 else math.degrees(math.atan2(y, x)) % 360


def nws_days(g: dict, tz: ZoneInfo, now: datetime, periods: list[dict] | None = None) -> list[dict]:
    """A row per local day the grid covers to its evening."""
    a, b = cfg()["daylight"]
    by: dict[date, list] = {}
    for h, x in g["hours"].items():
        if h >= now - timedelta(hours=1):
            by.setdefault(h.astimezone(tz).date(), []).append((h.astimezone(tz).hour, x))
    highs = {_middle(s, e, tz): v for s, e, v in g["highs"]}
    lows = {_middle(s, e, tz): v for s, e, v in g["lows"]}            # the night that ends on this morning
    for x in periods or []:
        if x.get("temperature_k") is not None:
            (highs if x["daytime"] else lows)[_t(x["start" if x["daytime"] else "end"]).astimezone(tz).date()] = x["temperature_k"]
    out = []
    for d, xs in sorted(by.items()):
        if xs[-1][0] < b - 1:
            continue
        light = [x for h, x in xs if a <= h < b] or [x for _, x in xs]

        def vals(k: str, rows: list = [x for _, x in xs]) -> list:  # noqa: B006, B008 - bound on purpose, once per day
            return [x[k] for x in rows if x.get(k) is not None]
        row = {"date": d, "from": "nws", "high_k": highs.get(d), "low_k": lows.get(d), "feels_high_k": max(vals("feels_k"), default=None),
               "feels_low_k": min(vals("feels_k"), default=None), "wet": max(vals("wet"), default=None), "thunder": max(vals("thunder"), default=None),
               "wind_ms": max(vals("wind_ms"), default=None), "gust_ms": max(vals("gust_ms"), default=None), "vis_m": min(vals("vis_m"), default=None),
               "dir": _toward([(x["wind_ms"], x["dir"]) for _, x in xs if x.get("wind_ms") and x.get("dir") is not None])}
        for k in ("cloud", "rh", "dew_k"):
            v = vals(k, light)
            row[k] = sum(v) / len(v) if v else None
        for k, blocks in g["blocks"].items():
            v = [m for s, e, m in blocks if e > now and _middle(s, e, tz) == d]
            row[k] = sum(v) if v else None
        row["words"] = list(dict.fromkeys(w for _, x in xs for w in x.get("words") or []))
        out.append(row)
    return out


# ----- the ensembles, for later days and other countries ---------------------------------------------------------------------

MODEL = {"temperature_2m": "t_k", "apparent_temperature": "feels_k", "precipitation": "rain_m", "snowfall": "snow_m", "cloud_cover": "cloud", "relative_humidity_2m": "rh",
         "wind_speed_10m": "wind_ms", "wind_gusts_10m": "gust_ms"}


def model_days(d: dict, tz: ZoneInfo, init: datetime, native: list) -> dict[date, dict]:
    """{day: {name: [one value per member]}} from one ensemble, at the model's own steps only."""
    from bb.dayodds import own_steps
    h = d["hourly"]
    at = {datetime.fromisoformat(t).replace(tzinfo=UTC): i for i, t in enumerate(h["time"])}
    first = max(min(at), init).astimezone(tz).date()
    a, b = cfg()["daylight"]
    out: dict[date, dict] = {}
    for n in range(int(cfg()["days"]) + 1):
        day = first + timedelta(days=n)
        s, e = (datetime.combine(day + timedelta(days=k), time(), tz).astimezone(UTC) for k in (0, 1))
        steps = [t for t in own_steps(init, s, e, native) or [] if t in at]
        if len(steps) < 3:
            continue
        row: dict = {}
        for key, name in MODEL.items():
            got = []
            for k, v in h.items():
                if k != key and not k.startswith(key + "_member"):
                    continue
                if name in ("rain_m", "snow_m"):                      # hourly sums over the blocks: the day's own total
                    x = [v[i] for t, i in at.items() if s < t <= e]
                else:
                    x = [v[at[t]] for t in steps if name not in ("cloud", "rh") or a <= t.astimezone(tz).hour < b]
                if x and all(q is not None for q in x):
                    got.append(x)
            if name == "t_k":
                row["high_k"], row["low_k"] = [max(x) + 273.15 for x in got], [min(x) + 273.15 for x in got]
            elif name == "feels_k":
                row["feels_high_k"], row["feels_low_k"] = [max(x) + 273.15 for x in got], [min(x) + 273.15 for x in got]
            elif name == "rain_m":
                row[name] = [sum(x) / 1000 for x in got]
            elif name == "snow_m":
                row[name] = [sum(x) / 100 for x in got]
            elif name in ("cloud", "rh"):
                row[name] = [sum(x) / len(x) / 100 for x in got]
            else:
                row[name] = [max(x) for x in got]
        if row.get("high_k"):
            out[day] = row
    return out


def pooled(fams: list[dict[date, dict]]) -> list[dict]:
    """Each family's middle, averaged: one equal vote each. The chance of a wet day is the average share."""
    out = []
    for day in sorted({d for f in fams for d in f}):
        have = [f[day] for f in fams if day in f]
        row: dict = {"date": day, "from": "models", "votes": len(have)}
        for k in ("high_k", "low_k", "feels_high_k", "feels_low_k", "rain_m", "snow_m", "cloud", "rh", "wind_ms", "gust_ms"):
            v = [median(x[k]) for x in have if x.get(k)]
            row[k] = sum(v) / len(v) if v else None
        w = [sum(m >= float(cfg()["wet_m"]) for m in x["rain_m"]) / len(x["rain_m"]) for x in have if x.get("rain_m")]
        row["wet"] = sum(w) / len(w) if w else None
        out.append(row)
    return out


def to_town(later: list[dict], near: list[dict]) -> list[dict]:
    """The models' temperatures moved by how far they sit from the Weather Service on the days both have: a square by the sea or on a
    hill isn't the town (reports/day-odds.md)."""
    have = {r["date"]: r for r in near}
    for k in ("high_k", "low_k", "feels_high_k", "feels_low_k"):
        d = [have[r["date"]][k] - r[k] for r in later if r["date"] in have and r.get(k) is not None and have[r["date"]].get(k) is not None][1:]
        for r in later if len(d) >= 3 else []:
            if r.get(k) is not None:
                r[k] += sum(d) / len(d)
    return later


# ----- sun, moon, water, air, records -----------------------------------------------------------------------------------------

def moon(d: date) -> tuple[str, float]:
    """(phase, lit share) at noon UTC. Good to about half a day."""
    age = ((datetime.combine(d, time(12), UTC) - NEW_MOON).total_seconds() / 86400) % MONTH_D
    return MOONS[int(age / MONTH_D * 8 + 0.5) % 8], (1 - math.cos(2 * math.pi * age / MONTH_D)) / 2


_LIST: dict[str, list] = {}


def _stations(url: str, get) -> list[dict]:
    """NOAA's tide stations, a 2 MB list read once a run."""
    if url not in _LIST:
        _LIST[url] = [{k: s[k] for k in ("id", "name", "lat", "lng")} for s in json.loads(get(url))["stations"]]
    return _LIST[url]


def tides(lat: float, lon: float, first: date, last: date, get) -> dict | None:
    c = cfg()["tides"]
    near = min(_stations(c["list"], get), key=lambda s: km(lat, lon, float(s["lat"]), float(s["lng"])))
    far = km(lat, lon, float(near["lat"]), float(near["lng"]))
    if far > float(c["within_km"]):
        return None
    q = {"product": "predictions", "station": near["id"], "datum": "MLLW", "interval": "hilo", "units": "metric", "time_zone": "lst_ldt", "format": "json",
         "begin_date": f"{first:%Y%m%d}", "end_date": f"{last:%Y%m%d}"}
    rows = json.loads(get(f"{c['data']}?{urllib.parse.urlencode(q)}")).get("predictions") or []
    return {"name": near["name"], "km": far, "rows": [(datetime.fromisoformat(r["t"]), r["type"], float(r["v"])) for r in rows]}


def _om(url: str, lat: float, lon: float, tz: str, days: int, keys: list[str], get) -> dict:
    q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "hourly": ",".join(keys), "timezone": tz, "forecast_days": days}
    return json.loads(get(f"{url}?{urllib.parse.urlencode(q)}"))["hourly"]


def _by_day(h: dict, key: str, pick) -> dict[date, float]:
    by: dict[date, list] = {}
    for t, v in zip(h["time"], h.get(key) or []):
        if v is not None:
            by.setdefault(date.fromisoformat(t[:10]), []).append(v)
    return {d: pick(v) for d, v in by.items()}


def records(lat: float, lon: float, today: date, get) -> dict:
    """The last days as measured, and what is normal: {days: [{date, high, low, rain, snow}], temps_at, rain_at, snow_at, normal, month_rain, season_snow}, °F and
    inches as the stations print them."""
    c = cfg()["records"]
    b, back = float(c["box_deg"]), int(cfg()["history_days"])
    elems = [{"name": n} for n in ("maxt", "mint", "pcpn", "snow", "snwd")] + [{"name": n, "normal": "1"} for n in ("maxt", "mint")] + \
            [{"name": "pcpn", "interval": "dly", "duration": "mtd", "reduce": "sum"},
             {"name": "snow", "interval": "dly", "duration": "std", "season_start": c["season_start"], "reduce": "sum"}]
    doc = json.loads(get(c["url"], {"bbox": f"{lon - b * 1.3:.3f},{lat - b:.3f},{lon + b * 1.3:.3f},{lat + b:.3f}", "sdate": str(today - timedelta(days=back)),
                                    "edate": str(today), "meta": "name,ll", "elems": elems}))
    near = sorted((s for s in doc.get("data") or [] if s["meta"].get("ll")), key=lambda s: km(lat, lon, s["meta"]["ll"][1], s["meta"]["ll"][0]))

    def best(col: int, need: int) -> dict | None:
        return next((s for s in near if sum(r[col] != "M" for r in s["data"]) >= need), None)
    days = [today - timedelta(days=back - i) for i in range(back + 1)]
    t, r, s, n = best(0, back - 2), best(2, back - 1), best(3, back - 1), best(5, 1)

    def at(st: dict | None, i: int, col: int) -> str | None:
        v = st["data"][i][col] if st and i < len(st["data"]) else "M"
        return None if v == "M" else "a trace" if v == "T" else v.rstrip("A")
    rows = [{"date": d, "high": at(t, i, 0), "low": at(t, i, 1), "rain": at(r, i, 2), "snow": at(s, i, 3), "depth": at(s, i, 4)} for i, d in enumerate(days)]
    last = lambda st, col: next((v for i in reversed(range(len(days))) if (v := at(st, i, col)) is not None), None)  # noqa: E731
    return {"days": [x for x in rows if any(x[k] is not None for k in ("high", "low", "rain", "snow"))],
            "names": {k: st["meta"]["name"].title() for k, st in (("temps", t), ("rain", r), ("snow", s), ("normal", n)) if st},
            "normal": (last(n, 5), last(n, 6)) if n else None, "month_rain": last(r, 7), "season_snow": last(s, 8)}


# ----- all of it --------------------------------------------------------------------------------------------------------------

def collect(p: dict, now: datetime, first: date | None = None, last: date | None = None, get=None, light: bool = False) -> dict:
    """Everything for a place {name, lat, lon, tz?}. Raises ValueError only when no source had a single forecast day. `light` leaves out
    everything from Open-Meteo, whose daily allowance the hourly run must not spend on this."""
    from bb import engine, nowwx, nwsapi, snowfamilies, usmap
    get = get or ((lambda u, body=None: http(u, body, 1, float(cfg()["light_timeout_s"]))) if light else http)
    c, lat, lon = cfg(), p["lat"], p["lon"]
    us, gaps = usmap.state(lat, lon) is not None, []
    pt = {}
    if us:
        try:
            pt = json.loads(get(f"{API}/points/{lat:.4f},{lon:.4f}"))["properties"]
        except Exception as e:  # noqa: BLE001 - the ensembles know every point
            gaps.append(f"the Weather Service's hours ({type(e).__name__})")
    zone = pt.get("timeZone") or p.get("tz") or DEFAULT_TZ
    tz = ZoneInfo(zone)
    today = now.astimezone(tz).date()
    first = max(first or today, today - timedelta(days=int(c["history_days"])))
    last = min(max(last or today + timedelta(days=int(c["days"]) - 1), first), today + timedelta(days=int(c["days"]) - 1))
    d: dict = {"name": p["name"], "tz": zone, "today": today, "first": first, "last": last, "now_utc": now}

    def family(f: dict) -> dict:
        from bb.dayodds import META
        meta = lambda: snowfamilies._meta(META.format(f["meta"]), get)  # noqa: E731
        init = meta()
        q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "models": f["model"], "hourly": ",".join(MODEL), "wind_speed_unit": "ms", "timezone": "UTC", "forecast_days": 16}
        got = json.loads(get(f"{snowfamilies.URL}?{urllib.parse.urlencode(q)}"))
        if init is None or meta() != init:
            raise ValueError("its run changed during the read")
        return model_days(got, tz, init, f["native"])
    def at_airport() -> dict | None:
        o = nowwx.metar({"lat": lat, "lon": lon}, lambda u: json.loads(get(u)), now)
        if o and o["dist_km"] > float(c["airport_km"]):       # a mile-high town: its own airport is over nowwx's height limit
            o = nowwx.metar({"lat": lat, "lon": lon}, lambda u: [dict(x, elev=0) for x in json.loads(get(u))], now)
        return o
    jobs = {"what it is doing now": at_airport,
            **{f"the {'European' if k == 'ecmwf' else 'American'} model": (lambda f=f: family(f)) for k, f in c["families"].items()},
            "waves and sea temperature": lambda: _om(c["sea"], lat, lon, zone, 8, ["wave_height", "sea_surface_temperature"], get),
            "air quality": lambda: _om(c["air"], lat, lon, zone, 5, ["us_aqi", "uv_index"], get)}
    if pt.get("forecastGridData"):
        jobs["the Weather Service's hours"] = lambda: grid(json.loads(get(pt["forecastGridData"]))["properties"])
        jobs["the Weather Service's printed forecast"] = lambda: engine.periods(nwsapi.parse_forecast(json.loads(get(pt["forecast"])))["periods"], lat, lon, now)
    if light:
        jobs = {k: f for k, f in jobs.items() if k.startswith(("the Weather", "what it"))}
    if us:
        jobs["tide times"] = lambda: tides(lat, lon, max(first, today), min(last, max(first, today) + timedelta(days=6)), get)
        jobs["recent days and normals"] = lambda: records(lat, lon, today, get)
    got = {}
    with ThreadPoolExecutor(8) as pool:
        asks = {k: pool.submit(f) for k, f in jobs.items()}
        for k, j in asks.items():
            try:
                got[k] = j.result()
            except Exception as e:  # noqa: BLE001
                gaps.append(f"{k} ({type(e).__name__})")
    g = got.get("the Weather Service's hours")
    near = nws_days(g, tz, now, got.get("the Weather Service's printed forecast")) if g else []
    have = {r["date"] for r in near}
    later = to_town(pooled([v for k, v in got.items() if k.endswith(" model") and v]), near)
    d["days"] = sorted(near + [r for r in later if r["date"] not in have and r["date"] >= today], key=lambda r: r["date"])
    if not d["days"]:
        raise ValueError("no forecast answered for " + p["name"])
    d["hours"] = {h: x for h, x in (g or {"hours": {}})["hours"].items() if h >= now - timedelta(hours=1)}
    d["now"], d["tides"], d["past"] = got.get("what it is doing now"), got.get("tide times"), got.get("recent days and normals")
    sea, air = got.get("waves and sea temperature"), got.get("air quality")
    d["sea_k"] = {k: v + 273.15 for k, v in _by_day(sea, "sea_surface_temperature", lambda v: sum(v) / len(v)).items()} if sea else {}
    d["waves_m"] = _by_day(sea, "wave_height", max) if sea else {}
    d["aqi"], d["uv"] = (_by_day(air, "us_aqi", max), _by_day(air, "uv_index", max)) if air else ({}, {})
    d["sun"], d["gaps"] = (lat, lon), gaps
    return d


# ----- in plain lines -----------------------------------------------------------------------------------------------------------

def _day(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def _clock(t: datetime, minutes: bool = False) -> str:
    return (f"{t:%-I:%M} {t:%p}" if minutes else f"{t:%-I} {t:%p}").lower()


def _f(k: float) -> int:
    return round(units.from_si(k, "temperature", "degF"))


def _mph(v: float) -> int:
    return round(units.from_si(v, "speed", "mph"))


def _in(m: float, d: int = 2) -> str:
    v = units.from_si(m, "length", "inch")
    return "none" if v < 0.5 * 10 ** -d else f"{v:.{d}f} in"


def sky(c: float) -> str:
    return "sunny" if c <= 1 / 8 else "mostly sunny" if c <= 3 / 8 else "partly sunny" if c <= 5 / 8 else "mostly cloudy" if c <= 7 / 8 else "cloudy"


def _pct(p: float) -> str:
    return f"{round(p * 100)}%"


def _from(deg: float | None) -> str:
    return "" if deg is None else f" from the {WINDS[round(deg / 22.5) % 16]}"


def day_line(r: dict, early: bool = False) -> str:
    out = [f"high {_f(r['high_k'])}°F" if r.get("high_k") is not None else "", f"low that morning {_f(r['low_k'])}°F" if r.get("low_k") is not None else ""]
    if r.get("feels_low_k") is not None:
        out.append(f"feels like {_f(r['feels_low_k'])} to {_f(r['feels_high_k'])}°F")
    if r.get("cloud") is not None:
        out.append(f"{sky(r['cloud'])} by day (clouds {_pct(r['cloud'])})")
    if r.get("wet") is not None:
        out.append(f"chance of rain or snow peaks at {_pct(r['wet'])}" if r["from"] == "nws" else f"{_pct(r['wet'])} chance of rain or snow")
    if r.get("rain_m") is not None:
        out.append(f"rain and melted snow {_in(r['rain_m'])}")
    if r.get("snow_m") is not None:
        out.append(f"snow {_in(r['snow_m'], 1)}")
    if r.get("thunder"):
        out.append(f"{_pct(r['thunder'])} chance of thunder")
    if r.get("wind_ms") is not None:
        out.append(f"wind up to {_mph(r['wind_ms'])} mph{_from(r.get('dir'))}" + (f", gusts {_mph(r['gust_ms'])}" if r.get("gust_ms") is not None else ""))
    if r.get("rh") is not None:
        out.append(f"humidity {_pct(r['rh'])}" + (f" (dew point {_f(r['dew_k'])}°F)" if r.get("dew_k") is not None else ""))
    if r.get("vis_m") is not None and r["vis_m"] <= float(cfg()["fog_vis_m"]):
        out.append(f"fog or thick weather, down to {units.from_si(r['vis_m'], 'length', 'mile'):.1f} miles at worst")
    if r.get("words"):
        out.append("described as " + ", ".join(r["words"][:5]))
    return f"- {_day(r['date'])}: " + "; ".join(x for x in out if x) + (f" [models{', early to say' if early else ''}]" if r["from"] == "models" else "")


def wet_spells(hours: dict, tz: ZoneInfo) -> list[str]:
    """"""
    out, start, prev = [], None, None
    for h in [*sorted(hours), None]:
        wet = h is not None and (hours[h].get("wet") or 0) >= float(cfg()["wet_hour"])
        if start and (not wet or h - prev > timedelta(hours=1)):
            a, b = start.astimezone(tz), (prev + timedelta(hours=1)).astimezone(tz)
            out.append(f"{_day(a.date())} {_clock(a)} to {_day(b.date()) + ' ' if b.date() != a.date() else ''}{_clock(b)}")
            start = None
        if wet:
            start, prev = start or h, h
    return out


def hour_line(h: datetime, x: dict, tz: ZoneInfo) -> str:
    t = h.astimezone(tz)
    out = [f"{_f(x['t_k'])}°F"] + ([f"feels {_f(x['feels_k'])}"] if x.get("feels_k") is not None and _f(x["feels_k"]) != _f(x["t_k"]) else [])
    out += [f"wet {_pct(x['wet'])}"] if x.get("wet") is not None else []
    out += [f"clouds {_pct(x['cloud'])}"] if x.get("cloud") is not None else []
    if x.get("wind_ms") is not None:
        out.append(f"wind {_mph(x['wind_ms'])}" + (f" gusts {_mph(x['gust_ms'])}" if x.get("gust_ms") is not None else ""))
    out += [f"humidity {_pct(x['rh'])}"] if x.get("rh") is not None else []
    out += x.get("words") or []
    return f"- {_day(t.date())} {_clock(t)}: " + ", ".join(out)


def picks(days: list[dict]) -> list[str]:
    """The superlatives people ask for, over the days printed."""
    out = []
    for word, key, best, show in (("Warmest", "high_k", max, lambda v: f"high {_f(v)}°F"), ("Coldest", "low_k", min, lambda v: f"low {_f(v)}°F"),
                                  ("Sunniest", "cloud", min, lambda v: f"clouds {_pct(v)}"), ("Wettest", "rain_m", max, _in),
                                  ("Windiest", "gust_ms", max, lambda v: f"gusts {_mph(v)} mph"), ("Calmest", "gust_ms", min, lambda v: f"gusts {_mph(v)} mph")):
        have = [r for r in days if r.get(key) is not None]
        if len(have) > 1:
            r = best(have, key=lambda r: r[key])  # noqa: B023
            out.append(f"{word}: {_day(r['date'])} ({show(r[key])})")
    dry = [_day(r["date"]) for r in days if r.get("wet") is not None and r["wet"] < 0.2]
    return out + ([f"Days with less than a 20% chance of rain or snow: {', '.join(dry)}"] if dry else [])


def text(d: dict, hourly: bool = True) -> str:
    """`hourly` False leaves out the hours, for a card whose town has an hourly screen."""
    from bb import sun
    tz, c, out = ZoneInfo(d["tz"]), cfg(), []
    now = d["now_utc"].astimezone(tz)
    out.append(f"The weather in {d['name']}, read {_day(now.date())} {_clock(now, True)} ({d['tz']}):")
    o = d.get("now")
    if o:
        t, lat = _t(o["obs_utc"]).astimezone(tz), d["sun"][0]
        bits = [f"{_f(o['temp_c'] + 273.15)}°F" if o.get("temp_c") is not None else "", f"dew point {_f(o['dewpoint_c'] + 273.15)}°F" if o.get("dewpoint_c") is not None else "",
                f"wind {_mph(o['wind_ms'])} mph{_from(o.get('wind_dir_deg'))}" + (f", gusts {_mph(o['gust_ms'])}" if o.get("gust_ms") else "") if o.get("wind_ms") is not None else "",
                f"visibility {units.from_si(o['vis_m'], 'length', 'mile'):.0f} miles{' or more' if o.get('vis_or_more') else ''}" if o.get("vis_m") is not None else ""]
        out.append(f"Now ({o.get('name') or o['station']}, {units.from_si(o['dist_km'] * 1000, 'length', 'mile'):.0f} miles away, {_clock(t, True)}): " + ", ".join(x for x in bits if x) + f". Report: {o['raw']}")
    days = [r for r in d["days"] if d["first"] <= r["date"] <= d["last"]]
    if days:
        out += ["", "Day by day:"] + [day_line(r, (r["date"] - d["today"]).days > int(c["early_days"])) for r in days] + ["", "Of those days:"] + ["- " + x for x in picks(days)]
        if len(days) < (d["last"] - max(d["first"], d["today"])).days + 1:
            out.append(f"- Nothing reaches past {_day(days[-1]['date'])}.")
    hrs = {h: x for h, x in d["hours"].items() if d["first"] <= h.astimezone(tz).date() <= d["last"]}
    if hrs:
        spells = wet_spells(hrs, tz)
        out += ["", "Rain or snow at least as likely as not: " + ("; ".join(spells) or "at no hour in the Weather Service's week") + "."]
        if (d["last"] - d["first"]).days < int(c["hour_days"]):
            keep = [h for i, h in enumerate(hrs) if len(hrs) <= int(c["hours"]) or i % 3 == 0]
        else:
            keep = list(hrs)[:24]
        out += [] if not hourly else ["Hour by hour (Weather Service; \"wet\" is the chance of rain or snow; mph):"] + [hour_line(h, hrs[h], tz) for h in keep]
    out += ["", "Sun and moon:"]
    show = [d["first"] + timedelta(days=i) for i in range((d["last"] - d["first"]).days + 1)]
    for day in show if len(show) <= 3 else [show[0], show[-1]]:
        e, (phase, lit) = sun.day_events(*d["sun"], day, tz), moon(day)
        up = f"sunrise {_clock(e['sunrise'].astimezone(tz), True)}, sunset {_clock(e['sunset'].astimezone(tz), True)}, dark by {_clock(e['dusk'].astimezone(tz), True)}" \
            if all(e.get(k) for k in ("sunrise", "sunset", "dusk")) else "the sun doesn't both rise and set"
        out.append(f"- {_day(day)}: {up}; {phase}, {_pct(lit)} lit")
    if d.get("tides") and d["tides"]["rows"]:
        t = d["tides"]
        by: dict[date, list] = {}
        for at, kind, _ in t["rows"]:
            by.setdefault(at.date(), []).append(f"{'high' if kind == 'H' else 'low'} {_clock(at, True)}")
        out += ["", f"Tides at {t['name']}, {units.from_si(t['km'] * 1000, 'length', 'mile'):.0f} miles away (NOAA's tables; storm surge not included):"] + [f"- {_day(k)}: " + ", ".join(v) for k, v in by.items()]
    more = []
    for day in show:
        b = [f"sea {_f(d['sea_k'][day])}°F" if day in d["sea_k"] else "", f"waves up to {units.from_si(d['waves_m'][day], 'length', 'ft'):.0f} ft" if day in d["waves_m"] else "",
             f"air quality index up to {d['aqi'][day]:.0f}" if day in d["aqi"] else "", f"UV index up to {d['uv'][day]:.0f}" if day in d["uv"] else ""]
        if any(b):
            more.append(f"- {_day(day)}: " + ", ".join(x for x in b if x))
    out += ["", "Sea nearby, air and UV:"] + more if more else []
    p = d.get("past")
    if p and p["days"]:
        n = p["names"]
        out += ["", "What really happened (nearest daily stations: " + ", ".join(f"{k} {v}" for k, v in n.items()) + "):"]
        for r in p["days"]:
            b = [f"high {r['high']}°F" if r["high"] else "", f"low {r['low']}°F" if r["low"] else "", f"rain and melted snow {r['rain']}" + ("" if "trace" in r["rain"] else " in") if r["rain"] else "",
                 f"new snow {r['snow']}" + ("" if "trace" in r["snow"] else " in") if r["snow"] else "", f"snow on the ground {r['depth']}" + ("" if "trace" in r["depth"] else " in") if r["depth"] else ""]
            out.append(f"- {_day(r['date'])}: " + ", ".join(x for x in b if x))
        if p["normal"] and all(p["normal"]):
            out.append(f"- Normal for this date: high {p['normal'][0]}°F, low {p['normal'][1]}°F")
        out += [f"- Rain and melted snow this month so far: {p['month_rain']} in"] if p["month_rain"] else []
        out += [f"- Snow since 1 July: {p['season_snow']} in"] if p["season_snow"] else []
    out += ["", "Didn't answer just now: " + "; ".join(d["gaps"]) + "."] if d["gaps"] else []
    return "\n".join(out)


def words(p: dict, now: datetime, get=None) -> str:
    """The short version kept on a town's own card (bb.localcast), so the Chief can answer at once: a week, no hours."""
    return text(collect(p, now, last=(now + timedelta(days=6)).date(), get=get, light=True), hourly=False)


def main(argv: list[str] | None = None) -> int:
    from bb import localcast
    ap = argparse.ArgumentParser(prog="python -m bb.plainwx", description=__doc__.splitlines()[0])
    ap.add_argument("name")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--from", dest="first", type=date.fromisoformat)
    ap.add_argument("--to", dest="last", type=date.fromisoformat)
    a = ap.parse_args(argv)
    try:
        print(text(collect(localcast.spot(a.name, a.lat, a.lon), datetime.now(UTC), a.first, a.last)))
    except ValueError as e:
        print(f"no weather for {a.name}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
