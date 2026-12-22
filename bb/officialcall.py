"""What the official forecast said about one question, at the time Bluebird answered it (step 4 P1 segment 3, JC-P1-3).

The Weather Service gives one number (a low of 30°F, 2 in of snow), not a chance, so its forecast is read as a plain yes or
no: which side of the question's line its number falls on. Only "any rain" uses its own chance of rain. Bluebird's chance is
read as a yes at 60% or more, a no at 40% or less, and as no call in between. Then both can be marked right or wrong."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config, events, officialread, units

SERIES = {"temp_min": "min_temperature_k", "temp_max": "max_temperature_k", "gust_max": "wind_gust_ms",
          "precip_total": "precip_m", "snow_total": "snowfall_m"}
MIN_COVER = 0.95


def cfg() -> dict:
    return config.load("dayscore")["call"]


_t = officialread._t


def _snapshot_lines(root: Path) -> list[dict]:
    """Each morning snapshot's day-and-night forecast, in the shape of a log line without the grid."""
    out = []
    for f in sorted((root / "data" / "snapshots").glob("*/*.json")):
        try:
            d = json.loads(f.read_text())
            out.append({"source": "nws_periods", "recorded_utc": d["written_utc"], "place": d["place"],
                        "periods": d["nws"]["forecast"]["periods"]})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def saved(root: Path) -> list[dict]:
    grid = [ln for k in ("calls", "daily") for ln in officialread.read(root, k) if ln["source"] == "nws_grid" and ln.get("series")]
    return grid + _snapshot_lines(root)


def pick(lines: list[dict], lat: float, lon: float, made: datetime, back_h: float | None = None, after_h: float | None = None) -> list[dict]:
    """The saved forecasts that count beside a number made at `made`, nearest in time first (the grid before a snapshot
    saved at the same moment)."""
    from bb import anyplace
    c = cfg()
    back_h, after_h = c["back_h"] if back_h is None else back_h, c["after_h"] if after_h is None else after_h
    got = []
    for ln in lines:
        p, at = ln["place"], _t(ln["recorded_utc"])
        if made - timedelta(hours=back_h) <= at <= made + timedelta(hours=after_h) \
                and anyplace.km(lat, lon, p["lat"], p["lon"]) <= c["km"]:
            got.append(((abs((made - at).total_seconds()), ln["source"] != "nws_grid"), ln))
    return [ln for _, ln in sorted(got, key=lambda x: x[0])]


def _inside(s: datetime, e: datetime, a: datetime, b: datetime) -> bool:
    return (min(e, b) - max(s, a)) >= (e - s) / 2


def _rows(line: dict, kind: str) -> list[tuple[datetime, datetime, float | None]]:
    if line["source"] == "nws_grid":
        return [(_t(s), _t(s) + timedelta(hours=h), v) for s, h, v in line["series"].get(SERIES[kind]) or []]
    if kind not in ("temp_min", "temp_max"):
        return []
    return [(_t(p["start"]), _t(p["end"]), p["temperature_k"]) for p in line["periods"] if p.get("daytime") == (kind == "temp_max")]


def _chances(line: dict) -> list[tuple[datetime, datetime, float | None]]:
    if line["source"] == "nws_grid":
        return [(_t(s), _t(s) + timedelta(hours=h), v) for s, h, v in line["series"].get("pop") or []]
    return [(_t(p["start"]), _t(p["end"]), p.get("pop")) for p in line["periods"]]


def says(line: dict, kind: str, op: str, thr: float, a: datetime, b: datetime) -> dict | None:
    """{"yes", "value" (SI) or "p"} from one saved forecast for the hours [a, b], or None when it doesn't say."""
    if kind not in SERIES or _t(line["recorded_utc"]) - a > timedelta(hours=cfg()["open_h"]):
        return None                                           # part of the answer had already fallen: no forecast covers that
    a = max(a, _t(line["recorded_utc"]))
    if a >= b:
        return None
    if kind == "precip_total" and op == ">=" and thr <= config.load("dayscore")["wet_m"]:
        got = [(s, e, v) for s, e, v in _chances(line) if _inside(s, e, a, b)]
        if any(v is None for *_, v in got) or not got:
            return None
        p, yes = max(v for *_, v in got), None
        if p >= cfg()["rain_chance"]:
            yes = True
        elif max(e for _, e, _ in got) >= b - (b - a) * (1 - MIN_COVER):
            yes = False
        return None if yes is None else {"yes": yes, "p": p}
    got = [(s, e, v) for s, e, v in _rows(line, kind) if v is not None and _inside(s, e, a, b)]
    if not got:
        return None
    vals = [v for *_, v in got]
    value = sum(vals) if kind.endswith("total") else min(vals) if kind == "temp_min" else max(vals)
    yes = bool(events.OPS[op](value, thr))
    if kind in ("temp_min", "temp_max"):                       # one low a night, one high a day: every one must be there
        nights = [k for k in range((b - a).days + 2) if a <= _peak(a, k, kind) <= b]
        full = len(got) >= len(nights)
    else:
        full = sum(((min(e, b) - max(s, a)) for s, e, _ in got), timedelta(0)) >= (b - a) * MIN_COVER
    # a line already crossed stays crossed; otherwise the forecast has to cover the whole question
    crossed = (op in (">=", ">") and yes and kind != "temp_min") or (op in ("<", "<=") and yes and kind == "temp_min")
    return {"yes": yes, "value": round(value, 6)} if full or crossed else None


def _peak(a: datetime, k: int, kind: str) -> datetime:
    """About when the k-th day's low (11Z, 6 am ET) or high (20Z, 3 pm ET) falls."""
    return a.astimezone(timezone.utc).replace(hour=11 if kind == "temp_min" else 20, minute=0, second=0, microsecond=0) + timedelta(days=k)


def for_event(lines: list[dict], ev: dict, made: datetime) -> dict | None:
    """`ev`: a case's framed event. {"yes", "value"|"p", "made_utc", "words"} from the forecast saved nearest `made` among
    those that carry this kind of number (a snapshot has no snow or wind). When that one doesn't reach the whole
    question there is no comparison: an older forecast never stands in for it."""
    try:
        e = events.parse(ev)
    except events.EventError:
        return None
    th = ev["threshold"]
    ln = next((x for x in pick(lines, e.lat, e.lon, made) if _carries(x, e.kind, th)), None)
    return _said(ln, e, th) if ln else None


def nearest_pair(lines: list[dict], ev: dict, times: list[str]) -> tuple[str, dict] | None:
    """(one of `times`, the official forecast saved nearest it), the closest pair there is: for a question with several
    numbers of Bluebird's and few saved forecasts. Either may be the older one, by `back_h` at most."""
    try:
        e = events.parse(ev)
    except events.EventError:
        return None
    th, h, best = ev["threshold"], cfg()["back_h"], None
    for t in times:
        for ln in pick(lines, e.lat, e.lon, _t(t), h, h):
            gap = abs((_t(ln["recorded_utc"]) - _t(t)).total_seconds())
            if (best is None or gap < best[0]) and (got := _said(ln, e, th)):
                best = (gap, t, got)
    return best and best[1:]


def _carries(line: dict, kind: str, th: dict) -> bool:
    if kind == "precip_total" and th["op"] == ">=" and float(th["value"]) <= config.load("dayscore")["wet_m"]:
        return bool(_chances(line))
    return kind in SERIES and bool(_rows(line, kind))


def _said(ln: dict, e, th: dict) -> dict | None:
    got = says(ln, e.kind, th["op"], float(th["value"]), e.start, e.end)
    return {**got, "made_utc": ln["recorded_utc"], "words": words(e.kind, got)} if got else None


def words(kind: str, got: dict) -> str:
    if "p" in got:
        from bb import render
        return f"{render.display_pct(got['p'])}% chance of rain"
    v = got["value"]
    return {"temp_min": lambda: f"low of {units.render(v, 'temperature')}", "temp_max": lambda: f"high of {units.render(v, 'temperature')}",
            "gust_max": lambda: f"gusts to {units.render(v, 'speed')}", "precip_total": lambda: f"{units.render(v, 'length', 2)} of rain",
            "snow_total": lambda: "no snow" if v < 0.00127 else f"{units.render(v, 'length', 1)} of snow"}[kind]()


def lean(p: float) -> bool | None:
    lo, hi = cfg()["lean"]
    return True if p >= hi else False if p <= lo else None


def verdict(p: float, official: dict | None, happened: bool) -> str | None:
    """both_right | we_won | they_won | both_wrong | no_lean (Bluebird sat in the middle) | None (no official forecast)."""
    if official is None:
        return None
    ours = lean(p)
    if ours is None:
        return "no_lean"
    a, b = ours == happened, official["yes"] == happened
    return "both_right" if a and b else "we_won" if a else "they_won" if b else "both_wrong"
