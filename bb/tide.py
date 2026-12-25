"""The tide gauge nearest a place, and how high the Weather Service says the water will get there.

Read only where a coastal flood product is out (bb.watch), so a card and a push can say when the water peaks and how close
that is to flooding. Source: NOAA's National Water Prediction Service (api.water.noaa.gov): the local office's own hourly
forecast of total water (tide, surge and all) at a gauge, and that gauge's minor, moderate and major flood lines.
Metres inside; feet only in `words`. The peak is the highest of the forecast's own hours, never a value between them.

    python -m bb.tide --lat LAT --lon LON
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config, net, units

MISSING = -900.0
LEVELS = ("major", "moderate", "minor")


def cfg() -> dict:
    return config.load("tide")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _get(path: str, session: net.Session | None) -> dict:
    c = cfg()
    return json.loads((session or net.default()).get(f"{c['api']}/{path}", cache=False, timeout=float(c["timeout_s"])))


def short(name: str) -> str:
    """'Atlantic Coast at Example Harbor (IN MLLW)' -> 'Example Harbor'."""
    n = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()
    return re.split(r"\s+(?:at|near)\s+", n, maxsplit=1)[-1].strip()


def gauges(lat: float, lon: float, session: net.Session | None = None) -> list[dict]:
    """The tide gauges with a current forecast within `within_km`, nearest first."""
    from bb import anyplace
    c = cfg()
    dy, dx = c["box_deg"]
    q = f"bbox.xmin={lon - dx:.3f}&bbox.ymin={lat - dy:.3f}&bbox.xmax={lon + dx:.3f}&bbox.ymax={lat + dy:.3f}&srid=EPSG_4326"
    out = []
    for g in _get(f"gauges?{q}", session).get("gauges") or []:
        fc = (g.get("status") or {}).get("forecast") or {}
        if not str((g.get("pedts") or {}).get("forecast") or "").startswith("HM") or float(fc.get("primary") or MISSING) <= MISSING:
            continue                                     # HM: height of the tide; a river gauge is something else
        km = anyplace.km(lat, lon, float(g["latitude"]), float(g["longitude"]))
        if km <= float(c["within_km"]):
            out.append({"id": g["lid"], "name": short(g["name"]), "km": round(km, 1)})
    return sorted(out, key=lambda g: g["km"])


def reading(lat: float, lon: float, now: datetime, until: datetime, session: net.Session | None = None) -> dict | None:
    """{gauge, name, km, issued_utc, peak_m, peak_utc, lines_m, level, short_m}: the highest water still ahead before `until`.
    `level` is the flood line it reaches (None below minor) and `short_m` how far it stays under the minor line (below 0:
    over it). None when no gauge near has a forecast and a minor line."""
    for g in gauges(lat, lon, session):
        got = _get(f"gauges/{g['id']}", session)
        flood = got.get("flood") or {}
        ft = str(flood.get("stageUnits") or "").lower() == "ft"
        lines = {k: units.to_si(float(v["stage"]), "ft", "height") for k, v in (flood.get("categories") or {}).items()
                 if k in LEVELS and v.get("stage") is not None and float(v["stage"]) > MISSING}
        if not ft or "minor" not in lines:
            continue
        fc = _get(f"gauges/{g['id']}/stageflow/forecast", session)
        if str(fc.get("primaryUnits") or "").lower() != "ft":
            continue
        hours = [(units.to_si(float(x["primary"]), "ft", "height"), _t(x["validTime"])) for x in fc.get("data") or []
                 if x.get("primary") is not None and float(x["primary"]) > MISSING]
        ahead = [(m, t) for m, t in hours if now - timedelta(minutes=30) <= t <= until]
        if not ahead or _t(fc["issuedTime"]) < now - timedelta(hours=float(cfg()["max_age_h"])):
            continue
        peak, at = max(ahead, key=lambda x: (x[0], -x[1].timestamp()))
        return {"gauge": g["id"], "name": g["name"], "km": g["km"], "issued_utc": fc["issuedTime"], "peak_m": round(peak, 3),
                "peak_utc": at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "lines_m": {k: round(v, 3) for k, v in lines.items()},
                "level": next((k for k in LEVELS if k in lines and peak >= lines[k] - 1e-6), None),
                "short_m": round(lines["minor"] - peak, 3)}
    return None


def _feet(m: float) -> str:
    return f"{units.from_si(abs(m), 'height', 'ft'):.1f} ft"


def words(r: dict, now: datetime, tz: str = "America/New_York", short: bool = True) -> str:
    """`short` False says only the time when the gauge stays below flooding. 'Water peaks around 11 am today, 0.9 ft short of flooding at Example Harbor.'"""
    t, today = _t(r["peak_utc"]).astimezone(ZoneInfo(tz)), now.astimezone(ZoneInfo(tz)).date()
    when = f"{t:%-I} {t:%p}".lower() + (" today" if t.date() == today else f" {t:%a}")
    if r["level"]:
        how = f"{r['level']} flooding forecast at {r['name']}"
    elif abs(r["short_m"]) < units.to_si(0.05, "ft", "height"):
        how = f"right at the flood line at {r['name']}"
    elif not short:
        return f"Water peaks around {when}."
    else:
        how = f"{_feet(r['short_m'])} short of flooding at {r['name']}"
    return f"Water peaks around {when}, {how}."


def card_words(r: dict, now: datetime, tz: str = "America/New_York") -> str:
    """The card's fuller line: which gauge, how far away, the forecast height and the height where flooding starts."""
    return (f"{words(r, now, tz)} That is the nearest tide gauge, {units.from_si(r['km'] * 1000, 'height', 'mile'):.0f} miles away: "
            f"{_feet(r['peak_m'])} forecast by the Weather Service, and minor flooding starts at {_feet(r['lines_m']['minor'])}.")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.tide", description=__doc__.splitlines()[0])
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    r = reading(a.lat, a.lon, now, now + timedelta(days=3))
    print(json.dumps(r, indent=1) if r else "no tide gauge with a forecast near this point")
    if r:
        print(card_words(r, now))
    return 0


if __name__ == "__main__":
    sys.exit(main())
