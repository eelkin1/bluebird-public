"""Code makes every number: values are stored in SI (m/s, metres, mm, °C); the page renders °F, mph and inches.
Both sources are free and need no key. Card `now/weather/here`, written hourly by the sweep.

    python -m bb.nowwx [--at UTC]          (fetches; prints the card payload)
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402

METAR_URL = "https://aviationweather.gov/api/data/metar?format=json&{q}"
OM_URL = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
          "&current=temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,cloud_cover,"
          "wind_speed_10m,wind_gusts_10m&hourly=temperature_2m,precipitation_probability,precipitation,snowfall,"
          "weather_code,wind_gusts_10m&forecast_hours={hours}&wind_speed_unit=ms&timezone=UTC")
KT = 0.514444
SM = 1609.344
Getter = Callable[[str], object]


def settings() -> dict:
    return config.load("nowwx")


def http_get(url: str) -> object:   # pragma: no cover - network
    last = None
    for i in range(2):              # aviationweather.gov sometimes answers 502 once
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "bluebird-weather-desk"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3)
    raise last  # type: ignore[misc]


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _vis(v) -> tuple[float | None, bool]:
    s = str(v) if v is not None else ""
    plus = s.endswith("+")
    try:
        return round(float(s.rstrip("+")) * SM), plus
    except ValueError:
        return None, False


def metar(here: dict, get: Getter, now: datetime) -> dict | None:
    """The observation for this place: the configured station, else the nearest in a box around it."""
    cfg = settings()
    sid = (cfg.get("stations") or {}).get(here.get("place"))
    if not sid and here.get("source") in ("home", "manual"):
        sid = next((s.upper() for s in here.get("stations") or [] if s.lower().startswith("k")), None)
    if here.get("lat") is None and not sid:
        return None
    if sid:
        rows = get(METAR_URL.format(q=f"ids={sid}")) or []
    else:
        d = float(cfg["search_box_deg"])
        rows = get(METAR_URL.format(q=f"bbox={here['lat'] - d:.2f},{here['lon'] - d:.2f},"
                                       f"{here['lat'] + d:.2f},{here['lon'] + d:.2f}")) or []
    rows = [r for r in rows if isinstance(r, dict) and r.get("obsTime")]
    if not rows:
        return None
    pt = (here["lat"], here["lon"]) if here.get("lat") is not None else None
    if not sid and pt:
        low = [r for r in rows if (r.get("elev") or 0) <= cfg["max_station_elev_m"]] or rows
        rows = sorted(low, key=lambda r: _km(pt, (r["lat"], r["lon"])))
    else:
        rows = sorted(rows, key=lambda r: -r["obsTime"])
    r = rows[0]
    obs = datetime.fromtimestamp(int(r["obsTime"]), tz=timezone.utc)
    vis, plus = _vis(r.get("visib"))
    age = int((now - obs).total_seconds() // 60)
    return {"station": r.get("icaoId"), "name": r.get("name"), "lat": r.get("lat"), "lon": r.get("lon"),
            "dist_km": round(_km(pt, (r["lat"], r["lon"])), 1) if pt else None,
            "obs_utc": obs.strftime("%Y-%m-%dT%H:%M:%SZ"), "age_min": age, "old": age > int(settings()["stale_minutes"]),
            "raw": r.get("rawOb"), "temp_c": r.get("temp"), "dewpoint_c": r.get("dewp"),
            "wind_dir_deg": r.get("wdir") if isinstance(r.get("wdir"), (int, float)) else None,
            "wind_ms": round(r["wspd"] * KT, 1) if isinstance(r.get("wspd"), (int, float)) else None,
            "gust_ms": round(r["wgst"] * KT, 1) if isinstance(r.get("wgst"), (int, float)) else None,
            "vis_m": vis, "vis_or_more": plus, "cover": r.get("cover"), "flight_category": r.get("fltCat")}


def model(here: dict, get: Getter) -> dict | None:
    if here.get("lat") is None:
        return None
    d = get(OM_URL.format(lat=here["lat"], lon=here["lon"], hours=int(settings()["hours"])))
    if not isinstance(d, dict) or "current" not in d:
        return None
    c, h = d["current"], d.get("hourly") or {}
    hours = []
    for i, t in enumerate(h.get("time") or []):
        hours.append({"t_utc": t + ":00Z", "temp_c": h["temperature_2m"][i], "precip_mm": h["precipitation"][i],
                      "precip_prob": h["precipitation_probability"][i],
                      "snow_cm": (h.get("snowfall") or [None] * (i + 1))[i],
                      "gust_ms": h["wind_gusts_10m"][i], "code": h["weather_code"][i]})
    return {"source": "Open-Meteo", "elevation_m": d.get("elevation"),
            "current": {"t_utc": c["time"] + ":00Z", "temp_c": c["temperature_2m"], "feels_c": c["apparent_temperature"],
                        "rh_pct": c["relative_humidity_2m"], "precip_mm": c["precipitation"], "code": c["weather_code"],
                        "cloud_pct": c["cloud_cover"], "wind_ms": c["wind_speed_10m"], "gust_ms": c["wind_gusts_10m"]},
            "hours": hours}


def payload(now: datetime, root: Path | None = None, get: Getter | None = None) -> dict | None:
    """The card payload, or None when neither source answered."""
    from bb import whereabouts
    get = get or http_get
    here = whereabouts.here(now, root=root)
    issues = []
    out = {"place": here["place"], "source": here["source"], "lat": here.get("lat"), "lon": here.get("lon")}
    for key, fn in (("obs", lambda: metar(here, get, now)), ("model", lambda: model(here, get))):
        try:
            out[key] = fn()
        except Exception as e:  # noqa: BLE001 - one source failing never hides the other
            out[key] = None
            issues.append(f"{key}: {type(e).__name__}")
    if out["obs"] is None and out["model"] is None:
        return None
    out["issues"] = issues
    return out


def card(now: datetime, root: Path | None = None, get: Getter | None = None, version: str | None = None,
         writer: str = "sweep") -> dict | None:
    p = payload(now, root, get)
    if p is None:
        return None
    return cards.validate_card({
        "card_id": "now/weather/here", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=2)), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [{"model": "open-meteo", "cycle_utc": p["model"]["current"]["t_utc"]}]
        if p.get("model") else [], "payload": p})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.nowwx")
    ap.add_argument("--at")
    a = ap.parse_args(argv)
    now = datetime.strptime(a.at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if a.at else datetime.now(timezone.utc)
    print(json.dumps(payload(now), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
