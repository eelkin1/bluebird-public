"""What actually happened, for every framed event (level 5.3 segment 1, JC-180).

Sources, by event kind (bb.events.classify):
- temp_min / temp_max, gust_max / wind_max: every IEM ASOS report (routine and special) inside the
  window. A "no" within `near_margin_k` of the line is kept but marked `near` (reports can miss
  the true extreme between them, and IEM gives whole °F).
- precip_total: routine METAR hourly totals (`p01i`). A report whose hour straddles a window edge
  is counted both ways; if that changes the answer, the outcome is ambiguous.
- snow_total: ACIS official daily snowfall (`acis_snow` where the airport reports none). A climate
  day (midnight to midnight local standard time) straddling a window edge is counted both ways; if that changes
  the answer, the nearest airport's hourly reports say which side of the edge the day's snow fell on.
- A place with no listed airport (a trip) uses the nearest one the NWS lists, within the same max_km.
- ice_total: no free observation of ice accretion exists, so always unverified.

Lines are ledger kind `outcome_event`, keyed `<case>:<event id>` like the desk's prediction lines,
written once per event (a pending event writes nothing and is retried next run).

    python -m bb.outcomes --run RUN [--cases cases] [--root ledger] [--dry-run]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode

from bb import config, events, grib, ledger, obs, units

LST = timedelta(hours=5)       # America/New_York standard time: the NWS climate day
OPS = events.OPS
UNITS = {"temp_min": "K", "temp_max": "K", "gust_max": "m/s", "wind_max": "m/s", "precip_total": "m",
         "snow_total": "m", "ice_total": "m", "thunder": "1"}


def _cfg() -> dict:
    return config.load("outcomes")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def _utc(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _day_ends_h(sid: str) -> int:
    for s in _cfg().get("snow_stations") or []:
        if s["id"] == sid:
            return int(s.get("day_ends_h", 24))
    return 24


# ----- station -------------------------------------------------------------------------------
def station(ev: dict, need: str) -> tuple[str | None, str]:
    """(id, why) for source `need` ("asos", "acis" or "acis_snow"): the event's station, else the
    nearest listed place within max_km."""
    places = config.load("places")["places"]
    given = (ev.get("place") or {}).get("asos")
    own = (ev.get("place") or {}).get("snow_station")
    if need == "acis_snow" and isinstance(own, dict) and own.get("id"):
        return str(own["id"]), "given"
    if need == "asos" and given:         # step 3 C3 (JC-S3-22): a skill question names its airport (bb.skillscore)
        return str(given), "given"
    st = str(ev.get("place", {}).get("station", "")).upper()

    def pick(p):
        if need == "acis_snow":
            return p.get("acis_snow") or p.get("acis")
        return p.get(need)

    for key, p in places.items():
        if st and st in {str(p.get("asos", "")).upper(), "K" + str(p.get("asos", "")).upper(), key.upper()}:
            sid = pick(p)
            return (sid, key) if sid else (None, f"{key} has no {need} id")
    try:
        lat, lon, _ = events.point(ev)
    except events.EventError as e:
        return None, str(e)
    best, best_km = None, float(_cfg()["max_km"])
    cands = list(places.items())
    if need == "acis_snow":
        cands += [(s["id"], {"acis_snow": s["id"], "lat": s["lat"], "lon": s["lon"]})
                  for s in _cfg().get("snow_stations") or []]
    for key, p in cands:
        sid = pick(p)
        if not sid:
            continue
        km = 6371 * math.dist((math.radians(lat), math.radians(lon) * math.cos(math.radians(lat))),
                              (math.radians(p["lat"]), math.radians(p["lon"]) * math.cos(math.radians(lat))))
        if km <= best_km:
            best, best_km = (sid, key), km
    if best is None and need == "asos":
        best = nearby_asos(lat, lon)
        if best and str(ev.get("variable", "")).startswith(HEIGHT_VARS):
            gap = (near_airport(lat, lon) or {}).get("gap_m")
            if too_high(gap):
                return None, f"the nearest airport ({best[0]}) is {abs(gap):.0f} m {'lower' if gap > 0 else 'higher'}"
    return best if best else (None, f"no listed station with {need} within {_cfg()['max_km']} km")


def borrowed_km(ev: dict, why: str) -> float:
    """How far the airport `station` chose is from the event's own point; 0 when the event names its station."""
    if m := re.match(r"nearest airport, ([\d.]+) km", why):
        return float(m[1])
    p = config.load("places")["places"].get(why)
    if not p or (ev.get("place") or {}).get("station"):
        return 0.0
    from bb import anyplace
    try:
        lat, lon, _ = events.point(ev)
    except events.EventError:
        return 0.0
    return anyplace.km(lat, lon, p["lat"], p["lon"])


HEIGHT_VARS = ("wind", "air_temperature", "apparent", "dewpoint")     # what a valley airport can't say about a mountain


def too_high(gap_m: float | None) -> bool:
    """"""
    return gap_m is not None and abs(gap_m) > float(_cfg()["max_height_m"])


def near_airport(lat: float, lon: float) -> dict | None:
    """The airport `nearby_asos` uses, with heights: {asos, km, elev_m, place_m, gap_m (place minus airport)}; a height the
    NWS doesn't give is None."""
    from bb import anyplace
    try:
        s = anyplace.nearest_asos(lat, lon)
    except Exception:  # noqa: BLE001 - no answer is a gap, retried next run
        return None
    if not s or float(s["km"]) > float(_cfg()["max_km"]):
        return None
    here = None
    try:
        here = anyplace.height_m(lat, lon) if s.get("elev_m") is not None else None
    except Exception:  # noqa: BLE001 - the airport still counts; its height check is skipped
        pass
    return {"asos": str(s["asos"]), "km": float(s["km"]), "elev_m": s.get("elev_m"), "place_m": here,
            "gap_m": None if here is None else round(here - float(s["elev_m"]), 1)}


def nearby_asos(lat: float, lon: float) -> tuple[str, str] | None:
    """"""
    try:
        from bb import anyplace
        s = anyplace.nearest_asos(lat, lon)
    except Exception:  # noqa: BLE001 - no answer is a gap, retried next run
        return None
    if not s or float(s["km"]) > float(_cfg()["max_km"]):
        return None
    return str(s["asos"]), f"nearest airport, {s['km']} km"


# ----- fetch and parse -------------------------------------------------------------------------
def asos_url(sid: str, start: datetime, end: datetime) -> str:
    a, b = start - timedelta(hours=2), end + timedelta(hours=2)
    q = [("station", sid)] + [("data", f) for f in ("tmpf", "dwpf", "sknt", "gust", "peak_wind_gust",
                                                         "skyc1", "skyc2", "skyc3", "p01i")] + [
        ("year1", a.year), ("month1", a.month), ("day1", a.day), ("hour1", a.hour),
        ("year2", b.year), ("month2", b.month), ("day2", b.day), ("hour2", b.hour),
        ("tz", "Etc/UTC"), ("format", "onlycomma"), ("missing", "null"), ("trace", "T"),
        ("report_type", "3"), ("report_type", "4")]
    return _cfg()["iem_asos_url"] + "?" + urlencode(q)


def wx_url(sid: str, start: datetime, end: datetime) -> str:
    """Present weather only, for thunder (step 4 W1); the other kinds' request stays as it was."""
    a, b = start - timedelta(hours=2), end + timedelta(hours=2)
    return _cfg()["iem_asos_url"] + "?" + urlencode([
        ("station", sid), ("data", "wxcodes"), ("year1", a.year), ("month1", a.month), ("day1", a.day), ("hour1", a.hour),
        ("year2", b.year), ("month2", b.month), ("day2", b.day), ("hour2", b.hour), ("tz", "Etc/UTC"),
        ("format", "onlycomma"), ("missing", "null"), ("trace", "T"), ("report_type", "3"), ("report_type", "4")])


def parse_wx(text: str) -> list[dict]:
    """[{t, ts}]: a thunderstorm at the station ("TS", within about 5 miles); "VCTS" (nearby) doesn't count."""
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        if r.get("valid"):
            out.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc),
                        "ts": any(w.lstrip("+-").startswith("TS") for w in (r.get("wxcodes") or "").split())})
    return out


def _num(v):
    return None if v in (None, "", "null", "M") else float(v)


def parse_asos(text: str) -> list[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r.get("valid"):
            continue
        p = r.get("p01i")
        g = [x for x in (_num(r.get("gust")), _num(r.get("peak_wind_gust"))) if x is not None]
        rows.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc),
                     "temp_k": units.to_si(_num(r.get("tmpf")), "degF", "temperature"),
                     "dew_k": units.to_si(_num(r.get("dwpf")), "degF", "temperature"),
                     "wind_ms": units.to_si(_num(r.get("sknt")), "kt", "speed"),
                     "gust_ms": units.to_si(max(g), "kt", "speed") if g else None,
                     "sky": " ".join(c for c in (r.get("skyc1"), r.get("skyc2"), r.get("skyc3"))
                                     if c and c not in ("null", "M")) or None,
                     "precip_m": 0.0 if p == "T" else units.to_si(_num(p), "in", "length")})
    return rows


def acis_url(sid: str, d0: date, d1: date) -> str:
    params = json.dumps({"sid": sid, "sdate": d0.isoformat(), "edate": d1.isoformat(), "elems": "snow"},
                        separators=(",", ":"))
    return _cfg()["acis_url"] + "?" + urlencode({"params": params})


def parse_acis_snow(text: str) -> dict[date, float | None]:
    out = {}
    for d, v in json.loads(text).get("data", []):
        v = v.strip()
        out[date.fromisoformat(d)] = (None if v in ("M", "", "S") else
                                      0.0 if v == "T" else units.to_si(float(v.rstrip("AS")), "in", "length"))
    return out


# ----- decide ----------------------------------------------------------------------------------
def _two_way(op: str, thr: float, inner: float, outer: float) -> bool | None:
    """Hit, no hit, or None when counting the straddling part changes the answer."""
    a, b = OPS[op](inner + 0.0, thr), OPS[op](outer + 0.0, thr)
    return a if a == b else None


def _extreme(rows, field, start, end, kind):
    vals = [r[field] for r in rows if start <= r["t"] <= end and r[field] is not None]
    if not vals:
        return None, 0
    return (min(vals) if kind == "temp_min" else max(vals)), len(vals)


def hourly(ev: dict, get=grib.http_get) -> list[str]:
    """"""
    from zoneinfo import ZoneInfo
    sid, _ = station(ev, "asos")
    if not sid:
        return []
    start, end = _t(ev["window"]["start_utc"]), _t(ev["window"]["end_utc"])
    rows = [r for r in parse_asos(obs.asos_text(asos_url(sid, start, end), get, backup=True)[0]) if start <= r["t"] <= end]
    out = []
    for r in rows:
        f = [f"{r['t'].astimezone(ZoneInfo('America/New_York')):%a %H:%M} ET"]
        if r["temp_k"] is not None:
            f.append("temp " + units.render(r["temp_k"], "temperature"))
        if r["dew_k"] is not None:
            f.append("dew point " + units.render(r["dew_k"], "temperature"))
        if r["wind_ms"] is not None:
            f.append("wind " + units.render(r["wind_ms"], "speed"))
        if r["gust_ms"] is not None:
            f.append("gust " + units.render(r["gust_ms"], "speed"))
        f.append("sky " + (r["sky"] or "not reported"))
        out.append(f"{sid} " + ", ".join(f))
    return out


def _silent(e: Exception) -> bool:
    """The source didn't answer."""
    return isinstance(e, OSError) and not (isinstance(e, HTTPError) and e.code < 500)


def routine_reports(rows: list[dict]) -> list[dict]:
    """The hourly routine reports that carry an hourly precipitation total."""
    routine = [r for r in rows if r["precip_m"] is not None]
    if routine:
        minute = Counter(r["t"].minute for r in routine).most_common(1)[0][0]
        routine = [r for r in routine if r["t"].minute == minute]
    return routine


def snow_side(ev: dict, day0: datetime, start: datetime, end: datetime, now: datetime, get) -> tuple[str | None, str | None]:
    """A snow day straddling the window's edge: ("in" | "out" | None, airport). "in" when the nearest airport had no
    precipitation in the part of the day outside the window, "out" when it had none in the part inside. None when both
    parts were wet, both were dry, or too few hours reported."""
    sid, _ = station(ev, "asos")
    if not sid:
        return None, None
    day1 = day0 + timedelta(days=1)
    try:
        rows = parse_asos(obs.asos_text(asos_url(sid, day0, day1), get, now, backup=True)[0])
    except Exception:  # noqa: BLE001 - retried next run
        return None, None
    wet, n = {"in": False, "out": False}, 0
    for r in routine_reports(rows):
        a, b = r["t"] - timedelta(hours=1), r["t"]
        if b <= day0 or a >= day1:
            continue
        n += 1
        if r["precip_m"] > 0:                          # an hour across the edge counts for both parts
            wet["in"] |= b > start and a < end
            wet["out"] |= a < start or b > end
    if n < 24 * _cfg()["precip_min_routine_share"] or wet["in"] == wet["out"]:
        return None, None
    return ("in" if wet["in"] else "out"), sid


def decide(ev: dict, kind: str, now: datetime, get=grib.http_get) -> dict | None:
    """The outcome for one event, or None while it is pending (not yet settled, or a source gap
    that may still fill)."""
    cfg = _cfg()
    start, end = _t(ev["window"]["start_utc"]), _t(ev["window"]["end_utc"])
    op, thr = ev["threshold"]["op"], float(ev["threshold"]["value"])
    final = now >= end + timedelta(days=cfg["final_after_days"])
    # a server that didn't answer says nothing about the weather: keep asking longer before giving up
    fetch_final = now >= end + timedelta(days=cfg["fetch_final_after_days"])
    base = {"event_kind": kind, "units": UNITS[kind], "threshold": thr, "op": op,
            "window_start_utc": _utc(start), "window_end_utc": _utc(end)}

    def unverified(reason, source=None, fetch=False):
        return {**base, "status": "unverified", "hit": None, "value": None, "source": source,
                "reason": reason} if (fetch_final if fetch else final) else None

    if kind == "ice_total":
        return {**base, "status": "unverified", "hit": None, "value": None, "source": None,
                "reason": "no free observation of ice accretion"} if now >= end else None

    if kind == "snow_total":
        if now < end + timedelta(hours=cfg["settle_h"]["acis"]):
            return None
        sid, why = station(ev, "acis_snow")
        if not sid:
            return unverified(why)
        src = f"ACIS daily snowfall {sid}"
        # A daily value ends at midnight local standard time (NWS climate day) unless the station reads in the
        # morning (CoCoRaHS ~7 am): its date then covers the 24 hours ending at that hour.
        own = (ev.get("place") or {}).get("snow_station")
        off = timedelta(hours=(int(own["day_ends_h"]) if isinstance(own, dict) and own.get("id") == sid else _day_ends_h(sid)) - 24)
        d0, d1 = (start - LST - off).date(), (end - LST - off - timedelta(seconds=1)).date()
        try:
            snow = parse_acis_snow(get(acis_url(sid, d0, d1), None).decode())
        except Exception as e:                       # noqa: BLE001 - a fetch gap is retried
            return unverified(f"ACIS fetch failed: {type(e).__name__}", src, fetch=_silent(e))
        inner = outer = 0.0
        missing, straddle = [], []
        d = d0
        while d <= d1:
            day0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + LST + off
            whole = start <= day0 and day0 + timedelta(days=1) <= end
            v = snow.get(d)
            if v is None:
                missing.append(d.isoformat())
            else:
                outer += v
                inner += v if whole else 0.0
                if v > 0 and not whole:
                    straddle.append((day0, v))
            d += timedelta(days=1)
        hit = _two_way(op, thr, inner, outer)
        rising = op in (">=", ">")                     # a missing day can only add snow
        if hit is None:
            used = set()
            for day0, v in straddle:
                side, airport = snow_side(ev, day0, start, end, now, get)
                if side:
                    used.add(airport)
                    inner += v if side == "in" else 0.0
                    outer -= v if side == "out" else 0.0
            hit = _two_way(op, thr, inner, outer)
            if hit is not None and used:
                src += f"; hours of snow from IEM ASOS {', '.join(sorted(used))}"
        if missing and not (hit is True and rising):
            return unverified(f"ACIS missing {', '.join(missing)}", src)
        if hit is None:
            return unverified("snow on a day that straddles the window edge decides it", src) if final else None
        return {**base, "status": "verified", "hit": hit, "value": round(outer if hit else inner, 5),
                "source": src, "near": False, "n": (d1 - d0).days + 1}

    # ASOS kinds
    if now < end + timedelta(hours=cfg["settle_h"]["asos"]):
        return None
    sid, why = station(ev, "asos")
    if not sid:
        return unverified(why)
    src = f"IEM ASOS {sid}"
    if kind == "thunder":
        try:
            wx = [r for r in parse_wx(get(wx_url(sid, start, end), None).decode()) if start < r["t"] <= end]
        except Exception as e:                       # noqa: BLE001
            return unverified(f"IEM fetch failed: {type(e).__name__}", src, fetch=_silent(e))
        hit = any(r["ts"] for r in wx)
        hours = max(1.0, math.ceil((end - start).total_seconds() / 3600))
        if not hit and len({(r["t"].date(), r["t"].hour) for r in wx}) / hours < cfg["precip_min_routine_share"]:
            return unverified(f"{len(wx)} reports for {hours:.0f} hours, none with thunder", src)
        return {**base, "status": "verified", "hit": hit, "value": 1.0 if hit else 0.0, "source": src,
                "near": False, "n": len(wx)}
    try:
        text, source = obs.asos_text(asos_url(sid, start, end), get, now, backup=True)
        rows = parse_asos(text)
    except Exception as e:                           # noqa: BLE001
        return unverified(f"IEM fetch failed: {type(e).__name__}", src, fetch=_silent(e))
    if source != obs.IEM:
        src = f"{source} {sid}"

    if kind in ("temp_min", "temp_max", "wind_max", "gust_max"):
        field = {"temp_min": "temp_k", "temp_max": "temp_k", "wind_max": "wind_ms", "gust_max": "gust_ms"}[kind]
        v, n = _extreme(rows, field, start, end, kind)
        no_gust = False
        if kind == "gust_max" and v is None:
            v, n = _extreme(rows, "wind_ms", start, end, "wind_max")
            no_gust = v is not None
            if no_gust and op in (">=", ">") and v * float(cfg.get("gust_factor", 1.4)) >= thr:
                return unverified("no gust reported, and the sustained wind came close enough that one could "
                                  "have crossed the line unreported", src)
        if v is None:
            return unverified("no reports in the window", src)
        lend = cfg["borrowed_temp"]
        if kind in ("temp_min", "temp_max") and abs(v - thr) <= lend["k"] and (away := borrowed_km(ev, why)) > lend["km"]:
            return unverified(f"too close to tell: {sid} is {away:.0f} km away and read {units.render(v, 'temperature')}", src)
        hit = bool(OPS[op](v, thr))
        near = (not hit) and abs(v - thr) < cfg["near_margin_k"] and kind in ("temp_min", "temp_max")
        out = {**base, "status": "verified", "hit": hit, "value": round(v, 3), "source": src, "near": near, "n": n}
        if no_gust:
            out["reason"] = "no gust reported; value is the highest sustained wind"
        return out

    if kind == "precip_total":
        routine = routine_reports(rows)
        inner = outer = 0.0
        n_inner = n_overlap = 0
        for r in routine:
            a, b = r["t"] - timedelta(hours=1), r["t"]
            if b <= start or a >= end:
                continue
            outer += r["precip_m"]
            n_overlap += 1
            if a >= start and b <= end:
                inner += r["precip_m"]
                n_inner += 1
        hours = (end - start).total_seconds() / 3600
        complete = n_overlap / max(1.0, math.ceil(hours)) >= cfg["precip_min_routine_share"]
        rising = op in (">=", ">")                     # more rain can only turn "no" into "yes"
        if rising and OPS[op](inner, thr):
            hit = True                                 # the reports in hand already meet it
        elif not complete:
            return unverified(f"{n_overlap} routine reports for {hours:.0f} hours", src)
        else:
            hit = _two_way(op, thr, inner, outer)
        if hit is None:
            return unverified("rain in an hour that straddles the window edge decides it", src) if final else None
        return {**base, "status": "verified", "hit": hit, "value": round(outer if hit else inner, 5),
                "source": src, "near": False, "n": n_inner}
    return unverified(f"no outcome source for {kind}")


# ----- the Standing Watch's own truth (level 5.3 segment 2, JC-181) -----------------------------
SCREEN_VALUE = {"snow": "snow_m", "snow_major": "snow_m", "wind": "gust_ms", "cold": "min_k", "rain": "precip_m"}
SCREEN_UNITS = {"snow": "m", "snow_major": "m", "wind": "m/s", "cold": "K", "rain": "m", "high": "K", "low": "K"}


def acis_extremes_url(sid: str, d0: date, d1: date) -> str:
    params = json.dumps({"sid": sid, "sdate": d0.isoformat(), "edate": d1.isoformat(), "elems": "maxt,mint"},
                        separators=(",", ":"))
    return _cfg()["acis_url"] + "?" + urlencode({"params": params})


def parse_acis_extremes(text: str) -> dict[str, dict]:
    out = {}
    for d, mx, mn in json.loads(text).get("data", []):
        f = [None if v.strip() in ("M", "", "S", "T") else float(v.strip().rstrip("AS")) for v in (mx, mn)]
        out[d] = {"high": units.to_si(f[0], "degF", "temperature"), "low": units.to_si(f[1], "degF", "temperature")}
    return out


class ScreenTruth:
    """Daily truth per place, fetched once per run for the span of days asked."""

    def __init__(self, get):
        self.get, self.rows = get, {}

    def load(self, place: str, d0: date, d1: date) -> None:
        from bb import tripreplay
        try:
            rows = {r["date"]: r for r in tripreplay.truth_span(place, d0, d1, self.get)}
            ext = parse_acis_extremes(self.get(acis_extremes_url(config.place(place)["acis"], d0, d1), None).decode())
            for k, v in ext.items():
                rows.setdefault(k, {}).update(v)
            self.rows[place] = rows
        except Exception as e:                       # noqa: BLE001 - a gap, retried next run
            self.rows[place] = {"_error": f"{type(e).__name__}", "_silent": _silent(e)}

    def day(self, place: str, d: str) -> tuple[bool | None, float | None, str | None]:
        from bb import tripreplay
        rows = self.rows.get(place, {})
        if "_error" in rows:
            return None, None, f"truth fetch failed: {rows['_error']}"
        return rows.get(d), None, None

    def outcome(self, place: str, d: str, group: str) -> tuple[bool | None, float | None, str | None]:
        from bb import tripreplay
        row, _, err = self.day(place, d)
        if err:
            return None, None, err
        if row is None or "date" not in row:
            return None, None, f"no truth row for {d}"
        if group in ("high", "low"):
            v = row.get(group)
            return None, v, None if v is not None else f"official daily {group} missing"
        if group in ("heat", "tropical"):
            v = row.get("heat_vtec" if group == "heat" else "trop_vtec")
            return v, None, None if v is not None else f"no {group} record"
        ev = tripreplay.events(row, place)
        if group not in ev:
            return None, None, f"no truth for {group}"
        v = row.get(SCREEN_VALUE[group]) if group in SCREEN_VALUE else None
        return ev[group], v, None if ev[group] is not None else f"{group} truth missing for {d}"


def decide_screen(frame: dict, now: datetime, truth: ScreenTruth) -> dict | None:
    cfg = _cfg()
    days = [frame["date"]] if frame["type"] == "screen_day" else \
        [d.isoformat() for d in _days(date.fromisoformat(frame["first"]), date.fromisoformat(frame["last"]))]
    last = date.fromisoformat(days[-1])
    end = datetime(last.year, last.month, last.day, tzinfo=timezone.utc) + timedelta(days=1) + LST
    if now < end + timedelta(hours=cfg["settle_h"]["acis"]):
        return None
    down = truth.rows.get(frame["place"], {}).get("_silent", False)
    final = now >= end + timedelta(days=cfg["fetch_final_after_days" if down else "final_after_days"])
    g = frame["group"]
    base = {"event_kind": f"screen_{g}", "units": SCREEN_UNITS.get(g), "place": frame["place"],
            "days": days, "source": "replay truth (ACIS daily, IEM ASOS, IEM storm reports, VTEC)"}
    hits, vals, why = [], [], []
    for d in days:
        h, v, err = truth.outcome(frame["place"], d, g)
        hits.append(h)
        vals.append(v)
        if err:
            why.append(err)
    if g in ("high", "low"):
        if vals[0] is None:
            return {**base, "status": "unverified", "hit": None, "value": None, "reason": why[0]} if final else None
        return {**base, "status": "verified", "hit": None, "value": round(vals[0], 3)}
    if any(h is True for h in hits):
        hit = True
    elif all(h is False for h in hits):
        hit = False
    else:
        return {**base, "status": "unverified", "hit": None, "value": None, "reason": "; ".join(why)} if final else None
    known = [v for v in vals if v is not None]
    value = (min(known) if g == "cold" else max(known)) if known else None
    return {**base, "status": "verified", "hit": hit, "value": None if value is None else round(value, 5)}


SCREEN_EVENT = {"snow": ("snow_depth_new", "total", "m"), "snow_major": ("snow_depth_new", "total", "m"),
                "wind": ("wind_gust", "max", "m s-1"), "cold": ("air_temperature", "min", "K"), "rain": ("precip_amount", "total", "m")}


def decide_at(frame: dict, now: datetime, get) -> dict | None:
    """Step 4 V3"""
    from bb import planpush
    g = frame["group"]
    var, stat, unit = SCREEN_EVENT[g]
    days = [frame["date"]] if frame["type"] == "screen_day" else \
        [d.isoformat() for d in _days(date.fromisoformat(frame["first"]), date.fromisoformat(frame["last"]))]
    at, got = dict(frame["at"]), []
    if g.startswith("snow") and not isinstance(at.get("snow_station"), dict) and at.get("snow_station", "unknown") == "unknown":
        from bb import watchspots
        try:
            at["snow_station"] = watchspots.snow_station(float(at["lat"]), float(at["lon"]), now, get)
        except Exception:  # noqa: BLE001 - no answer is a gap, retried next run
            return None
    for d in days:
        a = datetime.combine(date.fromisoformat(d), datetime.min.time(), timezone.utc) + LST
        ev = {"id": d, "variable": var, "statistic": stat,
              "threshold": {"op": planpush.GROUP_VAR[g][1], "units": unit, "value": planpush.group_line(g)},
              "place": {"kind": "point", "station": "", **at},
              "window": {"start_utc": _utc(a), "end_utc": _utc(a + timedelta(days=1)), "tz": "America/New_York"}}
        o = decide(ev, events.classify(ev), now, get)
        if o is None:
            return None
        got.append(o)
    base = {"event_kind": f"screen_{g}", "units": SCREEN_UNITS.get(g), "place": frame["place"], "days": days,
            "source": "; ".join(dict.fromkeys(str(o["source"]) for o in got if o.get("source"))) or None}
    hits = [o["hit"] if o["status"] == "verified" else None for o in got]
    if not any(h is True for h in hits) and any(h is None for h in hits):
        why = "; ".join(dict.fromkeys(str(o.get("reason")) for o in got if o["status"] != "verified"))
        return {**base, "status": "unverified", "hit": None, "value": None, "reason": why}
    vals = [o["value"] for o in got if o.get("value") is not None]
    return {**base, "status": "verified", "hit": any(h is True for h in hits),
            "value": (min(vals) if g == "cold" else max(vals)) if vals else None}


def _days(a: date, b: date):
    while a <= b:
        yield a
        a += timedelta(days=1)


# ----- scan ------------------------------------------------------------------------------------
def framed(cases: Path) -> list[tuple[str, dict]]:
    out = []
    for q in sorted(cases.glob("*/question.json")):
        doc = json.loads(q.read_text())
        for ev in doc.get("events", []):
            out.append((doc.get("case", q.parent.name), ev))
    return out


def recorded(root: Path) -> set[str]:
    return {ln["event"] for ln in ledger.read(root) if ln.get("kind") == "outcome_event"}


def ledger_frames(root: Path) -> dict[str, dict]:
    """Events framed in the ledger itself (the Standing Watch, WPC, WeatherNext): event -> frame."""
    out = {}
    for ln in ledger.read(root):
        if ln.get("kind") == "prediction" and ln.get("frame") and ln["event"] not in out:
            out[ln["event"]] = ln["frame"]
    return out


def run(now: datetime, cases: Path = Path("cases"), root: Path = ledger.ROOT, get=grib.http_get) -> tuple[list[dict], list[str]]:
    """New outcome lines, plus notes (skipped events and why)."""
    done = recorded(root)
    lines, notes = [], []
    cache: dict[str, bytes] = {}

    def cached(url, rng=None):                       # one fetch per URL per run (IEM rate-limits)
        if url not in cache:
            cache[url] = get(url, rng)
        return cache[url]

    for case, ev in framed(cases):
        key = f"{case}:{ev['id']}"
        if key in done:
            continue
        try:
            kind = events.classify(ev)
        except events.EventError as e:
            notes.append(f"{key}: not scored ({e})")
            continue
        try:
            o = decide(ev, kind, now, cached)
        except (KeyError, ValueError, TypeError) as e:
            notes.append(f"{key}: bad event ({type(e).__name__}: {e})")
            continue
        if o is None:
            continue
        lines.append({"kind": "outcome_event", "event": key, "case": case, "event_id": ev["id"], **o})

    frames = {k: f for k, f in ledger_frames(root).items() if k not in done}
    truth = ScreenTruth(cached)
    spans: dict[str, list[date]] = {}
    for f in frames.values():
        if f["type"] in ("screen_day", "screen_span"):
            ds = [f["date"]] if f["type"] == "screen_day" else [f["first"], f["last"]]
            spans.setdefault(f["place"], []).extend(date.fromisoformat(d) for d in ds)
    settled = (now - timedelta(hours=_cfg()["settle_h"]["acis"]) - LST).date() - timedelta(days=1)
    for place, ds in spans.items():
        d0, d1 = min(ds), min(max(ds), settled)
        if d0 <= d1 and place in config.load("places")["places"]:
            truth.load(place, d0, d1)
    known = config.load("places")["places"]
    registry = _plan_places(notes) if any(f["type"] == "event" or f["place"] not in known for f in frames.values()) else {}
    for key, f in sorted(frames.items()):
        try:
            if f["type"] == "event":
                ev = _with_place(f["event"], registry)
                o = decide(ev, events.classify(ev), now, cached)
            elif f["type"] in ("screen_day", "screen_span"):
                if f["place"] not in known and not f.get("at") and (registry.get(f["place"]) or {}).get("lat") is not None:
                    pt = registry[f["place"]]        # a trip's line from before step 4 V3, written without its point
                    f = {**f, "at": {k: pt[k] for k in ("name", "lat", "lon", "snow_station") if pt.get(k) is not None}}
                if f["place"] not in config.load("places")["places"] and f.get("at") and f["group"] in SCREEN_EVENT:
                    o = decide_at(f, now, cached)
                    if o is not None:
                        lines.append({"kind": "outcome_event", "event": key, **o})
                    continue
                if f["place"] not in config.load("places")["places"]:
                    notes.append(f"{key}: place {f['place']} has no stations")
                    continue
                o = decide_screen(f, now, truth)
            else:
                notes.append(f"{key}: unknown frame {f['type']}")
                continue
        except (KeyError, ValueError, TypeError, events.EventError) as e:
            notes.append(f"{key}: bad frame ({type(e).__name__}: {e})")
            continue
        if o is not None:
            lines.append({"kind": "outcome_event", "event": key, **o})
    return lines, notes


def _plan_places(notes: list[str]) -> dict[str, dict]:
    """"""
    from bb import plans
    try:
        return {k: p["place"] for k, p in plans.read_registry().items() if isinstance(p.get("place"), dict)}
    except Exception as e:  # noqa: BLE001 - a broken registry must not stop scoring
        notes.append(f"plans registry unreadable: {type(e).__name__}")
        return {}


def _with_place(ev: dict, registry: dict[str, dict]) -> dict:
    pl = ev.get("place") or {}
    if pl.get("lat") is not None and pl.get("lon") is not None:
        return ev
    rp = registry.get(pl.get("name"))
    if not rp or rp.get("lat") is None or rp.get("lon") is None:
        return ev
    return {**ev, "place": {**pl, "station": "", "lat": rp["lat"], "lon": rp["lon"], "name": pl.get("name")}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.outcomes", description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True)
    ap.add_argument("--cases", type=Path, default=config.ROOT / "cases")
    ap.add_argument("--root", type=Path, default=config.ROOT / "ledger")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    lines, notes = run(now, a.cases, a.root)
    for n in notes:
        print(n, file=sys.stderr)
    for ln in lines:
        tail = "" if ln["status"] == "verified" else f" ({ln['reason']})"
        print(f"{ln['event']}: {ln['status']} hit={ln['hit']} value={ln['value']} {ln['units']}{tail}")
    if lines and not a.dry_run:
        p = ledger.append(lines, a.run, now, root=a.root)
        print(f"outcomes: {len(lines)} lines -> {p}")
    elif not lines:
        print("outcomes: nothing new")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
