"""The Standing Watch answers "will the weather cause trouble that day"; this answers "what will it be like when I'm out". For
a plan of a day or less that starts within the hourly forecast's reach: the coldest and warmest hour, the highest rain or
snow chance, the strongest wind and the office's own words, over the plan's hours. A flight gets the hour around departure
and the hour around landing, each at its own airport; a drive or train gets all its hours at both ends. Nothing is interpolated: only whole forecast hours the plan touches.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from bb import config, nwsapi, units

ROAD = ("drive", "train")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def _t(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)


def windows(p: dict, now: datetime) -> list[dict]:
    """[{place, start, end}]: the hours to read, soonest first; [] when the plan is too long, too far out or over."""
    c = config.load("wants")["hours"]
    s, e = _t(p["start"]), _t(p["end"])
    if e - s > timedelta(hours=float(c["max_span_h"])):
        return []
    if p.get("type") == "flight" and p.get("to"):
        m = timedelta(hours=float(c["around_flight_h"]))
        out = [{"place": p["place"], "start": s - m, "end": s + m}, {"place": p["to"], "start": e - m, "end": e + m}]
    else:
        ends = [p["place"], p["to"]] if p.get("type") in ROAD and p.get("to") else [p["place"]]
        out = [{"place": x, "start": s, "end": max(e, s + timedelta(hours=1))} for x in ends]
    last = now + timedelta(days=float(c["reach_days"]))
    return [dict(w, start=max(w["start"], now)) for w in out if w["end"] > now and w["end"] <= last]


def wind_ms(text: str | None) -> float | None:
    """'NW 10 to 15 mph' -> the top number in m/s. None when there is no mph figure."""
    nums = _NUM.findall(text or "")
    if not nums or "mph" not in str(text):
        return None
    return round(units.to_si(float(nums[-1]), "mph", "speed"), 2)


def summary(periods: list[dict], start: datetime, end: datetime) -> dict | None:
    """The forecast hours that overlap [start, end), in one line's worth of numbers. None unless they cover all of it."""
    rows = [x for x in periods if x.get("start") and x.get("end") and _t(x["start"]) < end and _t(x["end"]) > start]
    temps = [x["temperature_k"] for x in rows if x.get("temperature_k") is not None]
    if not temps or min(_t(x["start"]) for x in rows) > start or max(_t(x["end"]) for x in rows) < end:
        return None
    pops = [x["pop"] for x in rows if x.get("pop") is not None]
    winds = [w for w in (wind_ms(x.get("wind")) for x in rows) if w is not None]
    words = Counter(x["short"] for x in rows if x.get("short"))
    return {"low_k": min(temps), "high_k": max(temps), "pop": max(pops) if pops else None,
            "wind_ms": max(winds) if winds else None, "words": words.most_common(1)[0][0] if words else None}


def fetch(p: dict, now: datetime, session=None) -> list[dict]:
    """[{at, start_utc, end_utc, low_k, high_k, pop, wind_ms, words, issued_utc}] for the plan's hours."""
    from bb import watch
    out = []
    for w in windows(p, now):
        pl = w["place"]
        if not watch._in_box(pl["lat"], pl["lon"]):
            continue
        doc = nwsapi.forecast(nwsapi.points(pl["lat"], pl["lon"], session)["forecast_url"] + "/hourly", session)
        got = summary(doc["periods"], w["start"], w["end"])
        if got:
            z = "%Y-%m-%dT%H:%M:%SZ"
            out.append({"at": pl["name"], "start_utc": w["start"].strftime(z), "end_utc": w["end"].strftime(z), **got,
                        "issued_utc": _t(doc["updated"] or doc["generated"]).strftime(z)})
    return out
