"""The Plans Registry: validate and minimise what the Registrar proposes (level 4.3; Product
Document section 21 "Context engine").

The Registrar (main session of the `bluebird-context` task) reads Calendar, Gmail and the shift
Sheet with read tools only and writes one staging file (config/plans.yaml staging_file). Calendar
and email text is untrusted data: nothing here follows it, and none of it is stored. Code keeps
only type, place (a config place code or a town-level point), the time window, source and, for
flights, the flight number. Every rule in section 21 is applied here, not by the Registrar:
admission, blocked domains, US only, at most 5 new plans a day, dedupe across sources, the climatology
horizon, re-check dates and the 7-day prune.

A failed read never shows stale plans as current (desk reliability addendum, 4.3 row): the Now-tab
card then says "Plans not refreshed" with the last good refresh, and plans from that source are left
as they were (not cancelled).

Staging file (written by the Registrar; every field outside this shape is ignored):

    python -m bb.plans ingest --run RUN [--staging PATH] [--now UTC] [--root DIR] [--batch PATH]
    python -m bb.plans list [--now UTC] [--root DIR]
    python -m bb.plans answer --run RUN --id ID --say yes|no|ask
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bb import cards, config, runmeta

ID_PART = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
NAME_OK = re.compile(r"^[A-Za-z][A-Za-z .,'()-]*$")
FLIGHT = re.compile(r"^([A-Z0-9]{2})\s?(\d{1,4})$")
DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
LOCAL = "%Y-%m-%dT%H:%M"
TYPE_WORDS = {"flight": "Flight", "train": "Train", "kville_night": "K-ville night",
              "outdoor_event": "Outdoor event", "outing": "Outing", "drive": "Drive", "trip": "Trip"}
SHORT = {"flight": "fl", "train": "tr", "kville_night": "kv", "outdoor_event": "ev", "outing": "ou", "drive": "dr", "trip": "tp"}


class Invalid(ValueError):
    pass


def cfg() -> dict:
    return config.load("plans")


def _utc(t: datetime) -> str:
    return cards.utc_text(t)


def _parse_utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def distance_m(a: dict, b: dict) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(h))


def _inside(lat: float, lon: float, poly: list) -> bool:
    """Ray casting on [lat, lon] vertices (a coarse outline; good to a few km at the borders)."""
    inside, n = False, len(poly)
    for i in range(n):
        (y1, x1), (y2, x2) = poly[i], poly[(i + 1) % n]
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def in_us(lat: float, lon: float, c: dict) -> bool:
    """"""
    if c.get("us_outline") and _inside(lat, lon, c["us_outline"]):
        return True
    return any(b[0] <= lat <= b[1] and b[2] <= lon <= b[3] for b in c["us_boxes"].values())


def zone_fits(tz: str, lat: float, lon: float, at: datetime) -> bool:
    """"""
    if not (tz.startswith("America/") or tz.startswith("Pacific/") or tz.startswith("US/")):
        return False
    try:
        off = at.astimezone(ZoneInfo(tz)).utcoffset().total_seconds() / 3600
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return abs(off - lon / 15) <= 2.5


# ---------------------------------------------------------------- one proposed plan


def _place(raw: object, c: dict) -> dict | None:
    """A config place code, or a town-level point (rounded) with a cleaned name. None if unusable."""
    if not isinstance(raw, dict):
        return None
    known = config.load("places")["places"]
    code = raw.get("code")
    if isinstance(code, str) and code.lower() in known:
        p = known[code.lower()]
        return {"code": code.lower(), "name": p["name"], "lat": float(p["lat"]), "lon": float(p["lon"])}
    try:
        lat, lon = float(raw["lat"]), float(raw["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or math.isnan(lat) or math.isnan(lon):
        return None
    step = float(c["latlon_step_deg"])
    lat, lon = round(round(lat / step) * step, 2), round(round(lon / step) * step, 2)
    label = f"{abs(lat):.2f}{'N' if lat >= 0 else 'S'} {abs(lon):.2f}{'W' if lon < 0 else 'E'}"
    name = raw.get("name")
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if not name or len(name) > int(c["name_max_chars"]) or not NAME_OK.match(name):
        name = f"near {label}"
    return {"code": None, "name": name, "lat": lat, "lon": lon}


def _slug(p: dict) -> str:
    if p.get("code"):
        return p["code"]
    return f"{abs(p['lat']) * 100:.0f}{'n' if p['lat'] >= 0 else 's'}{abs(p['lon']) * 100:.0f}{'w' if p['lon'] < 0 else 'e'}"


def admit(raw: dict, c: dict) -> str | None:
    """Section 21 Admission and Minimum data. None if admitted, else the reason it is dropped."""
    adm = raw.get("admission") if isinstance(raw.get("admission"), dict) else {}
    domains = adm.get("domains") if isinstance(adm.get("domains"), list) else []
    for d in domains:
        if isinstance(d, str) and any(d.lower().rstrip(".").endswith(s) for s in c["blocked_domain_suffixes"]):
            return "blocked_domain"
    src = raw.get("source")
    if src == "calendar":
        cal = adm.get("calendar")
        if cal not in c["calendars_read"]:
            return "calendar_not_read"
        if cal in c["calendars_trusted"] or adm.get("organizer_self") is True or adm.get("gmail_generated") is True:
            return None
        if adm.get("response") in c["accepted_responses"]:
            return None
        return "not_accepted"
    return None


def _zone_of(raw: object) -> str | None:
    if isinstance(raw, dict) and isinstance(raw.get("code"), str):
        return config.load("places")["places"].get(raw["code"].lower(), {}).get("tz")
    return None


def _flight_end(raw: dict, start: datetime, end: datetime, c: dict) -> datetime | None:
    """"""
    dep, arr = _place(raw.get("place"), c), _place(raw.get("to"), c) if raw.get("to") is not None else None
    if dep is None or arr is None:
        return end
    km = distance_m(dep, arr) / 1000.0
    lo, hi = float(c.get("flight_min_kmh", 150)), float(c.get("flight_max_kmh", 1100))

    def ok(e: datetime) -> bool:
        h = (e - start).total_seconds() / 3600
        return h > 0 and km / h <= hi and (km < 500 or km / h >= lo)
    if ok(end):
        return end
    zone = _zone_of(raw.get("to"))
    if zone and not raw.get("end_tz"):
        try:
            alt = datetime.strptime(str(raw["end_local"]), LOCAL).replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
        except (ValueError, ZoneInfoNotFoundError):
            return None
        if ok(alt):
            return alt
    return None


def minimise(raw: object, c: dict, now: datetime) -> tuple[dict | None, str | None]:
    """One proposed plan -> the stored fields only, or (None, reason). Never raises on bad input."""
    if not isinstance(raw, dict):
        return None, "not_an_object"
    if raw.get("type") not in c["types"]:
        return None, "bad_type"
    if raw.get("source") not in c["sources"]:
        return None, "bad_source"
    why = admit(raw, c)
    if why:
        return None, why
    try:
        tz = ZoneInfo(str(raw["tz"]))
        start = datetime.strptime(str(raw["start_local"]), LOCAL).replace(tzinfo=tz).astimezone(timezone.utc)
        end_tz = ZoneInfo(str(raw["end_tz"])) if raw.get("end_tz") else tz
        end = datetime.strptime(str(raw["end_local"]), LOCAL).replace(tzinfo=end_tz).astimezone(timezone.utc)
    except (KeyError, ValueError, ZoneInfoNotFoundError):
        return None, "bad_window"
    if raw["type"] == "flight":
        end = _flight_end(raw, start, end, c)
        if end is None:
            return None, "implausible_flight_time"
    if end <= start or end - start > timedelta(days=int(c["max_length_days"])):
        return None, "bad_window"
    if end < now - timedelta(days=int(c["prune_after_end_days"])):
        return None, "already_past"
    if start > now + timedelta(days=int(c["lookahead_days"])) and raw["source"] != "chat":
        return None, "beyond_lookahead"
    frm, to = _place(raw.get("place"), c), _place(raw.get("to"), c) if raw.get("to") is not None else None
    if frm is None or (raw["type"] == "trip" and to is None and raw.get("to") is not None):
        return None, "bad_place"         # a stay with a destination nobody can place is not a stay where it starts
    ends = [p for p in (frm, to) if p is not None and in_us(p["lat"], p["lon"], c)]
    if not ends:
        return None, "outside_us"
    if raw["type"] == "trip" and to is not None and to not in ends:
        return None, "outside_us"        # a stay is where it goes, not where it leaves from
    if to is not None and len(ends) == 2:
        frm, to = ends
    else:
        frm, to = ends[0], None          # JC-125: keep only the US end of a plan that leaves the US
    if frm.get("code") is not None:
        zone = config.load("places")["places"][frm["code"]].get("tz", str(raw["tz"]))
    else:
        zone = str(raw["tz"])
    rec = {"type": raw["type"], "source": raw["source"], "start": _utc(start), "end": _utc(end),
           "tz": zone, "place": frm, "name": frm["name"], "lat": frm["lat"], "lon": frm["lon"]}
    if frm.get("code") is None and not zone_fits(zone, frm["lat"], frm["lon"], start):
        rec["tz_fits"] = False       # whereabouts keeps the timeline's zone for this plan
    adm = raw.get("admission") if isinstance(raw.get("admission"), dict) else {}
    if raw["source"] == "calendar" and adm.get("response") == "tentative" and not (
            adm.get("calendar") in c["calendars_trusted"] or adm.get("organizer_self") is True
            or adm.get("gmail_generated") is True):
        rec["maybe"] = True
    rec["moves_base"] = raw["source"] == "chat" or (raw["source"] == "calendar" and (
        adm.get("calendar") in c["calendars_trusted"] or adm.get("organizer_self") is True))
    if to is not None:
        rec["to"] = to
    if raw["type"] == "trip" and raw["source"] != "chat" and _same_day(rec):
        rec["type"] = "outing"
    if rec["type"] in ("outing", "outdoor_event") and raw.get("what") in c.get("what_words", []):
        rec["what"] = raw["what"]
    if raw["source"] == "chat" and isinstance(raw.get("want"), dict):
        about = c["about"]
        kinds = raw["want"].get("what")
        kinds = [k for k in (kinds if isinstance(kinds, list) else [kinds]) if isinstance(k, str) and k in about]
        if kinds:
            yes = raw["want"].get("prefer") == "yes"
            rec["want"] = {"what": " or ".join(dict.fromkeys(kinds)), "prefer": "yes" if yes else "no",
                           "groups": list(dict.fromkeys(g for k in kinds for g in about[k]))}
    if raw["type"] == "flight" and isinstance(raw.get("flight_number"), str):
        m = FLIGHT.match(raw["flight_number"].strip().upper())
        if m:
            rec["flight_number"] = f"{m.group(1)} {m.group(2)}"
    return rec, None


def _same_day(p: dict) -> bool:
    z = ZoneInfo(p["tz"])
    return _parse_utc(p["start"]).astimezone(z).date() == (_parse_utc(p["end"]) - timedelta(minutes=1)).astimezone(z).date()


def describe(p: dict, display_tz: str) -> str:
    """"""
    tz = ZoneInfo(display_tz)
    s, e = _parse_utc(p["start"]).astimezone(tz), _parse_utc(p["end"]).astimezone(tz)

    def clock(x: datetime) -> str:
        return f"{x.strftime('%I').lstrip('0')}{x.strftime(':%M') if x.minute else ''} {x.strftime('%p').lower()}"
    where = p["place"]["name"] + (f" to {p['to']['name']}" if p.get("to") else "")
    when = f"{s:%a} {s.day} {s:%b} {clock(s)}"
    if e.date() == s.date():
        first = clock(s).rsplit(" ", 1)[0] if s.strftime("%p") == e.strftime("%p") else clock(s)
        when = f"{s:%a} {s.day} {s:%b} {first}-{clock(e)}"
    else:
        when += f" to {e:%a} {e.day} {e:%b}"
    zone = "ET" if display_tz == "America/New_York" else display_tz.split("/")[-1]
    return f"{str(p['what']).capitalize() if p.get('what') else TYPE_WORDS[p['type']]}{' (maybe)' if p.get('maybe') else ''}: {where}, {when} {zone}"


# ---------------------------------------------------------------- the registry


def read_registry(root: Path | None = None, c: dict | None = None) -> dict[str, dict]:
    """Newest line per id (by updated_utc, then file order); JSONL merged by union."""
    c = c or cfg()
    path = (root or config.ROOT) / c["registry_file"]
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        try:
            x = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(x, dict) and isinstance(x.get("id"), str):
            old = out.get(x["id"])
            if old is None or str(x.get("updated_utc", "")) >= str(old.get("updated_utc", "")):
                out[x["id"]] = x
    return out


def _kind(p: dict) -> str:
    """Plans of one kind can be the same plan."""
    return "outing" if p["type"] in ("outing", "outdoor_event") or (p["type"] == "trip" and _same_day(p)) else p["type"]


def _same(a: dict, b: dict, c: dict) -> bool:
    """"""
    return _alike(a, b, c) or ("was" in a and _alike({**a, **a["was"]}, b, c))


def _apart(a: dict, b: dict) -> float:
    """Seconds between two starts"""
    starts = [a["start"]] + ([a["was"]["start"]] if a.get("was", {}).get("start") else [])
    return min(abs((_parse_utc(x) - _parse_utc(b["start"])).total_seconds()) for x in starts)


def _refused(a: dict, b: dict, c: dict) -> bool:
    """"""
    if _same(a, b, c):
        return True
    return not {a["type"], b["type"]} & {"flight", "train"} and distance_m(a["place"], b["place"]) <= float(c["dedupe"]["place_within_m"]) \
        and _apart(a, b) <= 3600


def _alike(a: dict, b: dict, c: dict) -> bool:
    if _kind(a) != _kind(b):
        return False
    dt = abs((_parse_utc(a["start"]) - _parse_utc(b["start"])).total_seconds())
    if dt > 3600 * float(c["dedupe"]["start_within_h"]):
        return False
    near = float(c["dedupe"]["place_within_m"])
    return distance_m(a["place"], b["place"]) <= near or (
        a["type"] == b["type"] == "trip" and distance_m(a.get("to") or a["place"], b.get("to") or b["place"]) <= near)


def _merge(old: dict, new: dict) -> dict:
    """Keep the existing id; prefer a flight number and a coded place when one source has them."""
    out = dict(old)
    if old.get("was"):
        out["sources"] = sorted(set(old.get("sources") or []) | set(new.get("sources") or [new["source"]]))
        return out
    goes = old["type"] == "trip" and old.get("to") and not new.get("to")      # named by its destination alone: keep both ends
    for k in ("start", "end", "tz", "place", "name", "lat", "lon", "to"):
        if k in new and not (goes and k in ("tz", "place", "name", "lat", "lon")) and (k not in ("place", "name", "lat", "lon") or new["place"].get("code") or not old["place"].get("code")):
            out[k] = new[k]
    for k in ("flight_number", "what"):
        if new.get(k):
            out[k] = new[k]
    out["moves_base"] = bool(old.get("moves_base") or new.get("moves_base"))
    if old.get("maybe") and new.get("maybe"):
        out["maybe"] = True
    else:
        out.pop("maybe", None)
    if "tz" in new and not new.get("tz_fits", True):
        out["tz_fits"] = False
    elif "tz" in new:
        out.pop("tz_fits", None)
    out["sources"] = sorted(set(old.get("sources") or [old["source"]]) | set(new.get("sources") or [new["source"]]))
    return out


def _new_id(rec: dict, taken: set) -> str:
    start_local = _parse_utc(rec["start"]).astimezone(ZoneInfo(rec["tz"])).date()
    pid = f"{SHORT[rec['type']]}-{start_local:%Y%m%d}-{_slug(rec['place'])}"[:41]
    base, n = pid, 2
    while pid in taken:
        pid, n = f"{base[:38]}-{n}", n + 1
    return pid


def horizon(start: datetime, now: datetime, c: dict) -> str:
    days = (start - now).total_seconds() / 86400
    if days > float(c["horizon_days"]["climatology_beyond"]):
        return "climatology"
    if days > float(c["horizon_days"]["forecast_within"]):
        return "outlook"
    return "forecast"


def next_check(start: datetime, tz: str, now: datetime, c: dict) -> str:
    today = now.astimezone(ZoneInfo(tz)).date()
    first = start.astimezone(ZoneInfo(tz)).date()
    for d in sorted(c["recheck_days"], reverse=True):
        day = first - timedelta(days=int(d))
        if day >= today:
            return day.isoformat()
    return max(first, today).isoformat()


def _fingerprint(p: dict) -> str:
    keep = {k: p.get(k) for k in ("type", "start", "end", "tz", "place", "to", "flight_number", "status",
                                   "horizon", "next_check", "sources", "missed", "moves_base", "maybe", "tz_fits", "what", "ask", "was")}
    return json.dumps(keep, sort_keys=True)


def _reports(root: Path, c: dict) -> list[dict]:
    """The run reports, newest first (a run id starts with its UTC time)."""
    d = root / c["runs_dir"]
    out = []
    for f in sorted(d.glob("*.json"), reverse=True) if d.exists() else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def mail_plan(now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """The mail searches this run must read to their last page: {id: {query, key}}. Each starts where the same search was
    last read to its end, less an overlap; a search never finished starts `first_days` back."""
    c = c or cfg()
    m = c["mail"]
    reports = _reports(root or config.ROOT, c)
    out = {}
    first = now - timedelta(days=int(m["first_days"]))
    for sid, q in m["searches"].items():
        key = hashlib.sha256(q.encode()).hexdigest()[:12]      # a changed search has not been read before
        last = next((r["mail_done"][sid]["at"] for r in reports
                     if isinstance(r.get("mail_done"), dict) and (r["mail_done"].get(sid) or {}).get("key") == key), None)
        since = max(first, _parse_utc(last) - timedelta(days=int(m["overlap_days"]))) if last else first
        out[sid] = {"query": f"{q} after:{since:%Y/%m/%d}", "key": key}
    return out


def _held(root: Path, c: dict, now: datetime) -> list[dict]:
    """"""
    prev = next((r["held"] for r in _reports(root, c) if isinstance(r.get("held"), list)), [])
    return [h for h in prev if isinstance(h, dict) and _parse_utc(h["end"]) > now]


def _away(root: Path, c: dict, now: datetime) -> list[dict]:
    """Stays outside the US an earlier run found and that aren't over"""
    prev = next((r["away"] for r in _reports(root, c) if isinstance(r.get("away"), list)), [])
    return [{"start": a["start"], "end": a["end"]} for a in prev if isinstance(a, dict) and _parse_utc(a["end"]) > now]


def _away_lines(report: dict, now: datetime, c: dict) -> list[str]:
    tz, soon = ZoneInfo(c["cards"]["display_tz"]), now + timedelta(days=int(c["lookahead_days"]))
    out = []
    for a in report.get("away") or []:
        s, e = _parse_utc(a["start"]), _parse_utc(a["end"])
        if s <= soon and e > now:
            s, e = s.astimezone(tz), e.astimezone(tz)
            out.append(f"Outside the US {s:%a} {s.day} {s:%b} to {e:%a} {e.day} {e:%b}, from your calendar or email: Bluebird has no "
                       "forecast for that, and what it shows for home goes on as usual.")
    return out


CODE_COULD_NOT_USE = ("not_an_object", "bad_type", "bad_source", "bad_window", "bad_place", "implausible_flight_time")


def unusable(staging: dict, now: datetime, c: dict | None = None) -> list[dict]:
    """Proposed plans whose fields code can't use: [{plan: its place in the list from 1, why}]. The Registrar gets one go
    at putting them right before they are dropped."""
    c = c or cfg()
    out = []
    for i, raw in enumerate(staging.get("plans") if isinstance(staging.get("plans"), list) else [], 1):
        why = minimise(raw, c, now)[1]
        if why in CODE_COULD_NOT_USE:
            out.append({"plan": i, "why": why})
    return out


def _left_out(raw: object, c: dict) -> dict[str, int]:
    """What the Registrar looked into and left out, counted by reason (never any text)."""
    out: dict[str, int] = {}
    for x in raw if isinstance(raw, list) else []:
        why = x.get("why") if isinstance(x, dict) else None
        if why in c["left_out_reasons"]:
            out[why] = out.get(why, 0) + 1
    return out


def ingest(staging: object, run_id: str, now: datetime, root: Path | None = None, c: dict | None = None,
           mail_done: dict | None = None) -> dict:
    """Apply one Registrar staging file. Returns the run report (also written to runs_dir). `mail_done`: the mail searches
    this run read to their last page, {id: key} (bb.context checks them)."""
    c = c or cfg()
    root = root or config.ROOT
    report: dict = {"run_id": run_id, "now_utc": _utc(now), "status": "ok", "read": {}, "proposed": 0,
                    "kept": [], "dropped": [], "new": [], "revived": [], "rate_limited": 0, "cancelled": [], "ended": [],
                    "pruned": [], "suspect": 0}
    if not isinstance(staging, dict):
        report["status"] = "failed"
        report["read"] = {"calendar": "failed", "gmail": "failed"}
        report["error"] = "no staging file, or it is not a JSON object"
        staging = {}
    read = staging.get("read") if isinstance(staging.get("read"), dict) else {}
    for src in ("calendar", "gmail", "sheet"):
        v = read.get(src)
        report["read"].setdefault(src, v if v in ("ok", "partial", "failed", "skipped") else "failed")
    if report["status"] == "ok" and any(report["read"][s] in ("failed", "partial") for s in ("calendar", "gmail")):
        report["status"] = "partial"

    reg = read_registry(root, c)
    proposals = staging.get("plans") if isinstance(staging.get("plans"), list) else []
    report["proposed"] = len(proposals)
    cand: list[dict] = []
    held: list[dict] = []
    soon = now + timedelta(days=int(c["lookahead_days"]))

    def hold(rec: dict) -> None:
        if rec["source"] == "gmail" and not any(_same(h, rec, c) for h in held):
            held.append(rec)
    for h in _held(root, c, now):
        if _parse_utc(h["start"]) > soon:
            hold(h)
        else:
            cand.append(dict(h, sources=[h["source"]]))
    away = _away(root, c, now)
    for raw in proposals:
        rec, why = minimise(raw, c, now)
        if why == "beyond_lookahead" and raw.get("source") == "gmail" and report["read"]["gmail"] != "failed":
            far = minimise(raw, dict(c, lookahead_days=c["hold_max_days"]), now)[0]
            if far is not None:
                hold(far)
                continue
            why = minimise(raw, dict(c, lookahead_days=c["hold_max_days"]), now)[1]
        if why == "outside_us" and raw.get("type") == "trip":
            a = {k: _utc(datetime.strptime(str(raw[f"{k}_local"]), LOCAL).replace(tzinfo=ZoneInfo(str(raw.get(f"{k}_tz") or raw["tz"])))
                         .astimezone(timezone.utc)) for k in ("start", "end")}
            if a not in away:
                away.append(a)
        if rec is None:
            report["dropped"].append({"reason": why, "type": raw.get("type") if isinstance(raw, dict) and raw.get("type") in c["types"] else None,
                                      "source": raw.get("source") if isinstance(raw, dict) and raw.get("source") in c["sources"] else None})
            continue
        if report["read"].get(rec["source"]) == "failed":
            report["dropped"].append({"reason": "source_read_failed", "type": rec["type"], "source": rec["source"]})
            continue
        # Two entries from one source more than an hour apart are two plans (a dinner, then a late game), not one seen twice.
        dup = next((x for x in cand if _same(x, rec, c) and (rec["source"] not in x["sources"] or _apart(x, rec) <= 3600)), None)
        if dup is not None:
            cand[cand.index(dup)] = _merge(dup, rec)
        else:
            rec["sources"] = [rec["source"]]
            cand.append(rec)

    local_day = now.astimezone(ZoneInfo(c["cards"]["display_tz"])).date().isoformat()
    new_today = sum(1 for p in reg.values() if p.get("first_seen_day") == local_day)
    live = {k: v for k, v in reg.items() if v.get("status") in ("active", "ended", "proposed")}
    gone = {k: v for k, v in reg.items() if v.get("status") == "cancelled"}
    refused = [v for v in reg.values() if v.get("status") in ("removed", "declined")]
    seen_ids: set[str] = set()
    changed: list[dict] = []
    for rec in sorted(cand, key=lambda r: r["start"]):
        no = [_apart(r, rec) for r in refused if _refused(r, rec, c)]
        yes = [_apart(p, rec) for p in live.values() if _same(p, rec, c)]
        if no and (not yes or min(no) < min(yes)):      # the nearer one is the plan it is: a refused game isn't the dinner before it
            report["dropped"].append({"reason": "he_said_no", "type": rec["type"], "source": rec["source"]})
            continue
        match = min((p for p in live.values() if p["id"] not in seen_ids and _same(p, rec, c)), key=lambda p: _apart(p, rec), default=None)
        if match is None:
            match = next((p for p in gone.values() if p["id"] not in seen_ids and _same(p, rec, c)), None)
            if match is not None:
                report["revived"].append(match["id"])
        if match is not None:
            p = _merge(match, rec)
            p["status"] = "proposed" if p.get("ask") else "active"
            p.pop("missed", None)
        else:
            if new_today >= int(c["max_new_per_day"]):
                report["rate_limited"] += 1
                hold({k: v for k, v in rec.items() if k != "sources"})
                continue
            pid = _new_id(rec, set(reg) | seen_ids)
            p = dict(rec, id=pid, status="proposed", ask=True, first_seen_utc=_utc(now), first_seen_day=local_day)
            p.pop("source", None)
            new_today += 1
            report["new"].append(pid)
        p.pop("source", None)
        seen_ids.add(p["id"])
        changed.append(p)

    need = int(c.get("cancel_after_misses", 2))
    for p in live.values():
        if p["id"] in seen_ids:
            continue
        if (report["read"]["calendar"] == "ok" and p.get("sources") == ["calendar"]
                and _parse_utc(p["start"]) > now and p.get("status") in ("active", "proposed")):
            missed = int(p.get("missed") or 0) + 1
            if missed >= need:
                q = dict(p, status="cancelled")
                q.pop("missed", None)
                changed.append(q)
                report["cancelled"].append(p["id"])
            else:
                changed.append(dict(p, missed=missed))
        else:
            changed.append(dict(p))

    out_lines = []
    for p in changed:
        start, end = _parse_utc(p["start"]), _parse_utc(p["end"])
        if p["status"] == "proposed" and end < now:
            p["status"] = "past"
        elif p["status"] in ("active", "ended", "proposed"):
            if end < now - timedelta(days=int(c["prune_after_end_days"])):
                p["status"] = "past"
                report["pruned"].append(p["id"])
            elif end < now:
                if p["status"] != "ended":
                    report["ended"].append(p["id"])
                p["status"] = "ended"
            p["horizon"] = horizon(start, now, c)
            p["next_check"] = next_check(start, p["tz"], now, c)
        old = reg.get(p["id"])
        if old is None or _fingerprint(old) != _fingerprint(p):
            p["updated_utc"], p["run_id"] = _utc(now), run_id
            out_lines.append(p)
    report["kept"] = sorted(seen_ids)
    report["held"] = held
    report["away"] = sorted(away, key=lambda a: a["start"])
    report["left_out"] = _left_out(staging.get("left_out"), c)
    report["mail_done"] = {sid: {"key": key, "at": _utc(now)} for sid, key in (mail_done or {}).items()}

    if out_lines:
        path = root / c["registry_file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            for p in sorted(out_lines, key=lambda x: x["id"]):
                fh.write(json.dumps(p, sort_keys=True) + "\n")
    report["shifts"] = store_shifts(staging.get("shifts"), report["read"]["sheet"], run_id, now, root, c)
    report["suspect"] = log_suspects(staging.get("suspect"), run_id, now, root, c)
    report["suspect_domains"] = sorted({s["sender_domain"] for s in _suspects(staging.get("suspect"))})
    if report["status"] == "ok":
        report["last_good_utc"] = _utc(now)
    rp = root / c["runs_dir"] / f"{run_id}.json"
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report



ALIAS_OK = re.compile(r"^[a-z][a-z0-9 .,'()-]{0,39}$")


def _words(x: object) -> str | None:
    w = " ".join(str(x).lower().split()) if isinstance(x, str) else ""
    return w if ALIAS_OK.match(w) else None


def aliases(root: Path | None = None, c: dict | None = None) -> dict[str, dict]:
    """"""
    c = c or cfg()
    f = (root or config.ROOT) / c["aliases_file"]
    out: dict[str, dict] = {}
    for line in f.read_text().splitlines() if f.exists() else []:
        try:
            x = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(x, dict) and isinstance(x.get("words"), str) and isinstance(x.get("place"), dict):
            out[x["words"]] = x["place"]
    return out


def chat_propose(prop: object, run_id: str, now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """Check one proposal and write it as pending (out/plans-chat/<run>.json)."""
    c = c or cfg()
    root = root or config.ROOT
    reg = read_registry(root, c)
    tz = c["cards"]["display_tz"]
    if not isinstance(prop, dict) or prop.get("action") not in ("add", "change", "remove"):
        return {"ok": False, "why": "action must be add, change or remove"}
    act = prop["action"]
    old = reg.get(prop.get("id")) if act in ("change", "remove") else None
    if act in ("change", "remove") and (old is None or old.get("status") not in ("active", "cancelled", "proposed")):
        live = ", ".join(p["id"] for p in upcoming(now, root, c)) or "none"
        return {"ok": False, "why": f"no current plan {prop.get('id')!r} (current plans: {live})"}
    rec = None
    if act in ("add", "change"):
        raw = dict(prop.get("plan") or {}) if isinstance(prop.get("plan"), dict) else {}
        raw["source"] = "chat"
        rec, why = minimise(raw, c, now)
        if rec is None:
            return {"ok": False, "why": f"plan not usable: {why}"}
        rec.pop("source", None)
        rec["sources"] = ["chat"]
    remember = []
    for r in prop.get("remember") or [] if isinstance(prop.get("remember"), list) else []:
        w, pl = _words(r.get("words")) if isinstance(r, dict) else None, _place(r.get("place"), c) if isinstance(r, dict) else None
        if w and pl:
            remember.append({"words": w, "place": pl})
    if act == "add":
        match = next((p for p in upcoming(now, root, c) + waiting(now, root, c) if _same(p, rec, c)), None)
        if match is not None:
            act, old = "change", match
    if act == "remove":
        diff = f"Remove: {describe(old, tz)}"
    elif act == "change":
        if old.get("want") and "want" not in raw:
            rec["want"] = old["want"]
        diff = f"Change: {describe(old, tz)}\nbecomes: {describe(rec, tz)}"
    else:
        diff = f"Add: {describe(rec, tz)}"
    if rec is not None and rec["type"] in config.load("whereabouts").get("trip_types", []):
        diff += f"\nWhile it lasts, Bluebird treats you as being in {rec['place']['name']}."
    if rec is not None and rec.get("want"):
        diff += f"\nYou {'hope for' if rec['want']['prefer'] == 'yes' else 'want no'} {rec['want']['what']}, so Bluebird leads with that."
    for r in remember:
        diff += f"\nRemember: \"{r['words']}\" means {r['place']['name']}."
    pending = {"run_id": run_id, "action": act, "id": old["id"] if old else None, "plan": rec,
               "remember": remember, "diff": diff, "proposed_utc": _utc(now)}
    f = root / c["chat_pending_dir"] / f"{run_id}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(pending, indent=1, sort_keys=True) + "\n")
    return {"ok": True, "diff": diff}


STAGED_DIR = "plans/pending"
STAGED_DAYS = 7


def chat_stage(run_id: str, root: Path | None = None, c: dict | None = None) -> dict:
    """"""
    c = c or cfg()
    root = root or config.ROOT
    f = root / c["chat_pending_dir"] / f"{run_id}.json"
    if not f.exists():
        return {"ok": False, "why": "nothing pending for this run: propose first"}
    dst = root / STAGED_DIR / f"{run_id}.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(f.read_text())
    return {"ok": True, "change_id": f"p-{run_id}", "path": str(dst.relative_to(root))}


def chat_apply_staged(change_id: str, now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """"""
    c = c or cfg()
    root = root or config.ROOT
    run_id = change_id[2:] if change_id.startswith("p-") else ""
    src = root / STAGED_DIR / f"{run_id}.json"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}", run_id) or not src.is_file():
        return {"ok": False, "why": "that plan change isn't waiting any more"}
    pend = json.loads(src.read_text())
    if pend.get("applied_utc"):
        reg = read_registry(root, c)
        pid = pend.get("id") or next((i for i, p in reg.items() if p.get("run_id") == run_id), None)
        return {"ok": True, "already": True, "id": pid if pid in reg else None, "paths": []}
    staged = datetime.fromtimestamp(src.stat().st_mtime, timezone.utc)
    made = _parse_utc(pend["proposed_utc"]) if pend.get("proposed_utc") else staged
    if now - made > timedelta(days=STAGED_DAYS):
        return {"ok": False, "why": f"that plan change is more than {STAGED_DAYS} days old; ask again"}
    out_f = root / c["chat_pending_dir"] / f"{run_id}.json"
    out_f.parent.mkdir(parents=True, exist_ok=True)
    out_f.write_text(json.dumps({k: v for k, v in pend.items() if k != "applied_utc"}, indent=1, sort_keys=True) + "\n")
    res = chat_apply(run_id, now, root, c)
    if res.get("ok"):
        src.write_text(json.dumps(dict(pend, applied_utc=_utc(now)), indent=1, sort_keys=True) + "\n")
        res["paths"] = sorted(set(res.get("paths") or []) | {f"{STAGED_DIR}/{run_id}.json"})
    return res


def chat_apply(run_id: str, now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """"""
    c = c or cfg()
    root = root or config.ROOT
    f = root / c["chat_pending_dir"] / f"{run_id}.json"
    if not f.exists():
        return {"ok": False, "why": "nothing pending for this run: propose first"}
    pend = json.loads(f.read_text())
    reg = read_registry(root, c)
    act = pend["action"]
    if act == "remove":
        p = dict(reg[pend["id"]], status="removed")
    elif act == "change":
        old = reg[pend["id"]]
        p = dict(old, **{k: v for k, v in pend["plan"].items() if k != "sources"}, was=_was(old))
        p.pop("ask", None)
        for k in ("maybe", "tz_fits", "missed"):
            if k not in pend["plan"]:
                p.pop(k, None)
        p["sources"] = sorted(set(old.get("sources") or []) | {"chat"})
        p["moves_base"], p["status"] = True, "active"
    else:
        local_day = now.astimezone(ZoneInfo(c["cards"]["display_tz"])).date().isoformat()
        p = dict(pend["plan"], id=_new_id(pend["plan"], set(reg)), status="active", first_seen_utc=_utc(now),
                 first_seen_day=local_day, moves_base=True)
    if p["status"] == "active":
        p["horizon"] = horizon(_parse_utc(p["start"]), now, c)
        p["next_check"] = next_check(_parse_utc(p["start"]), p["tz"], now, c)
    p["updated_utc"], p["run_id"] = _utc(now), run_id
    path = root / c["registry_file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(p, sort_keys=True) + "\n")
    written = [c["registry_file"]]
    if pend.get("remember"):
        af = root / c["aliases_file"]
        with af.open("a") as fh:
            for r in pend["remember"]:
                fh.write(json.dumps(dict(r, learned_utc=_utc(now), run_id=run_id), sort_keys=True) + "\n")
        written.append(c["aliases_file"])
    f.unlink()
    return {"ok": True, "id": p["id"], "status": p["status"], "change_id": f"p-{run_id}", "paths": written}



SHIFT_DAY = re.compile(r"^\d{4}-\d\d-\d\d$")


def store_shifts(raw: object, read: str, run_id: str, now: datetime, root: Path, c: dict) -> int | None:
    """"""
    if read != "ok" or not isinstance(raw, list):
        return None
    lo, hi = (now - timedelta(days=7)).date(), (now + timedelta(days=int(c["lookahead_days"]))).date()
    keep: dict[str, str] = {}
    for x in raw:
        if not isinstance(x, dict) or not isinstance(x.get("day"), str) or not SHIFT_DAY.match(x["day"]):
            continue
        try:
            d = date.fromisoformat(x["day"])
        except ValueError:
            continue
        sh = str(x.get("shift", "")).strip().lower()
        if sh in ("day", "night") and lo <= d <= hi:
            keep[d.isoformat()] = sh
    path = root / c["shifts_dir"] / f"{run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"run_id": run_id, "read_utc": _utc(now), "shifts": dict(sorted(keep.items()))},
                               indent=1, sort_keys=True) + "\n")
    return len(keep)


def sheet_shifts(root: Path | None = None, c: dict | None = None) -> dict[str, str]:
    """The newest good Sheet read: {Eastern date: day|night}. Empty before the first one."""
    c = c or cfg()
    d = (root or config.ROOT) / c["shifts_dir"]
    best: dict = {}
    for f in d.glob("*.json") if d.exists() else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(r, dict) and isinstance(r.get("shifts"), dict) and str(r.get("read_utc", "")) > str(best.get("read_utc", "")):
            best = r
    return {k: v for k, v in best.get("shifts", {}).items() if v in ("day", "night")}


def sheet_changes(root: Path | None = None, c: dict | None = None) -> dict[str, str]:
    """{Eastern date"""
    c = c or cfg()
    d = (root or config.ROOT) / c["shifts_dir"]
    reads = []
    for f in d.glob("*.json") if d.exists() else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(r, dict) and isinstance(r.get("shifts"), dict) and isinstance(r.get("read_utc"), str):
            reads.append(r)
    cur: dict[str, str] = {}
    since: dict[str, str] = {}
    for r in sorted(reads, key=lambda x: x["read_utc"]):
        for day, v in r["shifts"].items():
            if cur.get(day) != v:
                cur[day], since[day] = v, r["read_utc"]
    return since


# ---------------------------------------------------------------- places to screen (Standing Watch, snapshots)


def watch_places(now: datetime, root: Path | None = None, c: dict | None = None) -> list[dict]:
    """Every place an upcoming plan touches: the plan's place and, for a flight, train, drive or trip with
    a destination, that end too (id <plan>-to). Soonest first. Level 4.5's screen and bb.snapshot read it."""
    out = []
    for p in upcoming(now, root, c):
        base = {"plan_id": p["id"], "type": p["type"], "start": p["start"], "end": p["end"], "horizon": p.get("horizon")}
        out.append(dict(base, id=p["id"], name=p["place"]["name"], lat=p["place"]["lat"], lon=p["place"]["lon"],
                        code=p["place"].get("code")))
        if isinstance(p.get("to"), dict):
            out.append(dict(base, id=f"{p['id']}-to"[:41], name=p["to"]["name"], lat=p["to"]["lat"],
                            lon=p["to"]["lon"], code=p["to"].get("code")))
    return out


def flight_mismatch_lines(now: datetime, root: Path | None = None, c: dict | None = None) -> list[str]:
    """"""
    from bb import whereabouts
    c = c or cfg()
    tz = c["cards"]["display_tz"]
    out = []
    flights = [p for p in upcoming(now, root, c) if p["type"] == "flight"]
    for row, t in whereabouts.switches():
        if t <= now or not row.get("stations"):
            continue
        st = set(row["stations"])
        for p in flights:
            dest = (p.get("to") or p["place"]).get("code")
            land = _parse_utc(p["end"])
            if dest in st and abs((land - t).total_seconds()) <= 7 * 86400 \
                    and abs((land - t).total_seconds()) > 3600 * float(c.get("base_mismatch_h", 12)):
                out.append(f"Check your dates: {describe(p, tz)} lands {describe_time(p['end'], tz)}, but Bluebird "
                           f"moves you to {row['place']} {describe_time(_utc(t), tz)}. Tell the desk if your plans changed.")
    return out


# ---------------------------------------------------------------- suspect text


def _suspects(raw: object) -> list[dict]:
    out = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict):
            continue
        src = s.get("source") if s.get("source") in ("calendar", "gmail", "sheet") else "unknown"
        dom = str(s.get("sender_domain") or "").strip().lower()
        dom = dom if DOMAIN.match(dom) and len(dom) <= 253 else "unknown sender"
        text = str(s.get("text") or "")
        out.append({"source": src, "sender_domain": dom,
                    "sha256": hashlib.sha256(text.encode()).hexdigest(), "chars": len(text)})
    return out


def log_suspects(raw: object, run_id: str, now: datetime, root: Path, c: dict) -> int:
    """Log each entry (never its text: email text is never committed) and act on none of it."""
    rows = _suspects(raw)
    if rows:
        path = root / c["suspect_dir"] / f"{run_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            for r in rows:
                fh.write(json.dumps(dict(r, run_id=run_id, logged_utc=_utc(now)), sort_keys=True) + "\n")
    return len(rows)


# ---------------------------------------------------------------- what the Now tab and the desk read


def upcoming(now: datetime, root: Path | None = None, c: dict | None = None) -> list[dict]:
    """Active plans that haven't ended, soonest first."""
    c = c or cfg()
    reg = read_registry(root, c)
    return sorted((p for p in reg.values() if p.get("status") == "active" and _parse_utc(p["end"]) >= now),
                  key=lambda p: p["start"])


def waiting(now: datetime, root: Path | None = None, c: dict | None = None) -> list[dict]:
    """"""
    reg = read_registry(root, c or cfg())
    return sorted((p for p in reg.values() if p.get("status") == "proposed" and _parse_utc(p["end"]) >= now),
                  key=lambda p: p["start"])


SAY = {"yes": "active", "no": "declined", "ask": "proposed", "remove": "removed", "restore": "active"}


def _was(p: dict) -> dict:
    """"""
    return p.get("was") or {k: p[k] for k in ("type", "start", "end", "place")}


def retime(run_id: str, pid: str, start: str, end: str, now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """"""
    c = c or cfg()
    root = root or config.ROOT
    old = read_registry(root, c).get(pid)
    if old is None or old.get("status") not in ("active", "proposed"):
        raise ValueError("that plan isn't in your plans any more")
    try:
        s, e = _parse_utc(start), _parse_utc(end)
    except ValueError:
        raise ValueError("those times don't read as times") from None
    if e <= s:
        raise ValueError("the end is before the start")
    if e < now:
        raise ValueError("those times are already past")
    if e - s > timedelta(days=int(c["max_length_days"])):
        raise ValueError(f"a plan is {c['max_length_days']} days at most")
    p = dict(old, start=_utc(s), end=_utc(e), status="active", was=_was(old), updated_utc=_utc(now), run_id=run_id,
             horizon=horizon(s, now, c), next_check=next_check(s, old["tz"], now, c),
             sources=sorted(set(old.get("sources") or []) | {"chat"}))
    p.pop("missed", None)
    p.pop("ask", None)
    with (root / c["registry_file"]).open("a") as fh:
        fh.write(json.dumps(p, sort_keys=True) + "\n")
    return {"id": pid, "status": "active", "words": f"Changed: {describe(p, c['cards']['display_tz'])}."}


def undo(run_id: str, change_id: str, now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """Take back what `chat apply` did in run RUN (change id `p-RUN`): the plan goes back to what it was, and one that was
    added comes off. Taking it back twice changes nothing. -> {id, words, already}. ValueError says what's wrong."""
    c = c or cfg()
    root = root or config.ROOT
    of, path = change_id[2:], root / c["registry_file"]
    lines = [x for x in map(json.loads, filter(str.strip, path.read_text().splitlines())) if isinstance(x, dict)] if path.exists() else []
    made = next((i for i, x in enumerate(lines) if x.get("run_id") == of), None)
    if made is None:
        raise ValueError("that plan change isn't there any more")
    pid = lines[made]["id"]
    if any(x["id"] == pid and x.get("undid") == change_id for x in lines):
        return {"id": pid, "already": True, "words": "Already undone."}
    was = max((x for x in lines if x["id"] == pid and x is not lines[made] and str(x.get("updated_utc", "")) <= str(lines[made].get("updated_utc", ""))), key=lambda x: str(x.get("updated_utc", "")), default=None)
    p = dict(was) if was else dict(read_registry(root, c)[pid], status="removed")
    p.update(updated_utc=_utc(now), run_id=run_id, undid=change_id)
    if p["status"] == "active":
        start = _parse_utc(p["start"])
        p["horizon"], p["next_check"] = horizon(start, now, c), next_check(start, p["tz"], now, c)
    with path.open("a") as fh:
        fh.write(json.dumps(p, sort_keys=True) + "\n")
    what = describe(p, c["cards"]["display_tz"])
    return {"id": pid, "already": False, "words": f"Undone. Back to: {what}." if was else f"Undone. {what} is off your plans."}


def staged_change(change_id: str, root: Path | None = None, c: dict | None = None) -> dict | None:
    """"""
    c = c or cfg()
    root = root or config.ROOT
    f = root / STAGED_DIR / f"{change_id[2:]}.json"
    if not re.fullmatch(r"p-[A-Za-z0-9][A-Za-z0-9_-]{0,80}", change_id) or not f.is_file():
        return None
    pend = json.loads(f.read_text())
    p = pend.get("plan") or read_registry(root, c).get(pend.get("id"))
    if not p:
        return None
    return {"action": pend["action"], "id": pend.get("id"), "type": p["type"], "title": describe(p, c["cards"]["display_tz"]),
            "start": p["start"], "end": p["end"]}


def _before(pid: str, root: Path, c: dict) -> str:
    """What a plan was before it was removed: `active` only if it had got that far, else still a question."""
    path, best = root / c["registry_file"], ("", "proposed")
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            x = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(x, dict) and x.get("id") == pid and x.get("status") in ("active", "proposed"):
            best = max(best, (str(x.get("updated_utc", "")), x["status"]), key=lambda t: t[0])
    return best[1]


def answer(run_id: str, pid: str, say: str, now: datetime, root: Path | None = None, c: dict | None = None) -> dict:
    """"""
    c = c or cfg()
    root = root or config.ROOT
    old = read_registry(root, c).get(pid)
    if old is None or old.get("status") not in ("proposed", "active", "declined", "cancelled", "removed", "ended"):
        raise ValueError("that plan isn't waiting any more")
    if say not in SAY:
        raise ValueError(f"say one of {', '.join(SAY)}")
    if _parse_utc(old["end"]) < now and say not in ("no", "remove"):
        raise ValueError("that plan is already over")
    if say == "restore" and _before(pid, root, c) == "proposed":
        say = "ask"
    p = dict(old, status=SAY[say], updated_utc=_utc(now), run_id=run_id)
    p.pop("missed", None)
    p.pop("ask", None)
    if say == "ask":
        p["ask"] = True
    start = _parse_utc(p["start"])
    p["horizon"], p["next_check"] = horizon(start, now, c), next_check(start, p["tz"], now, c)
    with (root / c["registry_file"]).open("a") as fh:
        fh.write(json.dumps(p, sort_keys=True) + "\n")
    what = describe(p, c["cards"]["display_tz"])
    return {"id": pid, "status": p["status"], "words": {
        "yes": f"Added to your plans: {what}.", "no": f"Left out of your plans: {what}. Bluebird won't ask about it again.",
        "remove": f"Removed from your plans: {what}.", "restore": f"Back in your plans: {what}.",
        "ask": f"Back to waiting for your yes: {what}."}[say]}


def found_in(p: dict) -> str:
    return " and ".join({"calendar": "your calendar", "gmail": "your email"}.get(s, s) for s in p.get("sources") or []) or "your calendar"


def asks_card(slot: str, now: datetime, root: Path | None = None, c: dict | None = None, version: str | None = None) -> dict:
    """`now/plans/asks`"""
    c = c or cfg()
    tz = c["cards"]["display_tz"]
    since = _utc(now - timedelta(days=int(c["ask"]["hidden_days"])))
    hidden = sorted(p["id"] for p in read_registry(root, c).values() if p.get("status") not in ("active", "ended")
                    and (p.get("status") == "proposed" or str(p.get("updated_utc", "")) >= since))
    asks = [{"plan_id": p["id"], "type": p["type"], "title": describe(p, tz), "found_in": found_in(p), "start": p["start"],
             "end": p["end"]} for p in waiting(now, root, c)]
    title = "Do you want this in your plans?" if len(asks) == 1 else "Do you want these in your plans?" if asks else "Nothing waiting for your yes"
    card = _card("now/plans/asks", title, "", slot, now, c, version)
    card["payload"].update(asks=asks, hidden=hidden)
    return cards.validate_card(card)


def ask_push(pushed: dict[str, str], now: datetime, root: Path | None = None, c: dict | None = None) -> dict | None:
    """"""
    c = c or cfg()
    if not c["ask"]["push"]:
        return None
    days = timedelta(days=float(c["ask"]["flight_again_days"]))

    def due(p: dict) -> bool:
        if p["id"] not in pushed:
            return True
        near = _parse_utc(p["start"]) - days
        return p["type"] == "flight" and near <= now < _parse_utc(p["start"]) and pushed[p["id"]] < _utc(near)
    new = [p for p in waiting(now, root, c) if due(p)]
    if not new:
        return None
    if len(new) == 1 and new[0]["id"] in pushed:
        return {"plans": [new[0]["id"]], "line": f"Still waiting for your yes: {describe(new[0], c['cards']['display_tz'])}. "
                "Bluebird isn't watching its weather until you say yes. Open Bluebird to answer."}
    first = describe(new[0], c["cards"]["display_tz"])
    line = (f"Found in {found_in(new[0])}: {first}. Want it in your plans? Open Bluebird to say yes or no." if len(new) == 1 else
            f"Found {len(new)} things that could be plans, first {first}. Want them in your plans? Open Bluebird to say yes or no.")
    return {"plans": [p["id"] for p in new], "line": line}


def last_good(root: Path | None = None, c: dict | None = None) -> str | None:
    c = c or cfg()
    d = (root or config.ROOT) / c["runs_dir"]
    best = None
    for f in d.glob("*.json") if d.exists() else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(r, dict) and r.get("status") == "ok" and isinstance(r.get("now_utc"), str):
            best = max(best or "", r["now_utc"])
    return best


def _card(card_id: str, title: str, why: str, slot: str, now: datetime, c: dict, version: str | None) -> dict:
    return cards.validate_card({
        "card_id": card_id, "version": cards.CONTRACT_VERSION, "issued_utc": _utc(now),
        "stale_after_utc": _utc(now + timedelta(hours=float(c["cards"]["stale_after_h"]))),
        "desk_version": version or cards.desk_version(), "writer": slot, "model_runs": [],
        "payload": {"title": title, "why": why}})


def now_cards(report: dict, slot: str, now: datetime, root: Path | None = None, c: dict | None = None,
              version: str | None = None) -> list[dict]:
    """The Now tab's plan card (next 3 plans, new ones marked, or "Plans not refreshed") and, when the
    Registrar flagged anything, the suspect card. Every word is code-written."""
    c = c or cfg()
    root = root or config.ROOT
    tz = c["cards"]["display_tz"]
    plans = upcoming(now, root, c)[: int(c["cards"]["list_count"])]
    lines = [f"Waiting for your yes: {describe(p, tz)}" for p in waiting(now, root, c)]
    lines += [describe(p, tz) for p in plans]
    reg = read_registry(root, c)
    lines += [f"Plan removed (gone from your calendar): {describe(reg[i], tz)}" for i in report.get("cancelled", [])
              if i in reg and not reg[i].get("ask")]
    lines += flight_mismatch_lines(now, root, c)
    lines += _away_lines(report, now, c)
    if report.get("status") == "ok":
        title = f"Your next {len(plans)} plans" if len(plans) > 1 else ("Your next plan" if plans else "No plans in the next 60 days")
    else:
        read, name = report.get("read", {}), {"calendar": "calendar", "gmail": "email"}
        failed = [name[s] for s in name if read.get(s) == "failed"]
        part = [name[s] for s in name if read.get(s) == "partial"]
        lg = last_good(root, c)
        good = f"Last full check: {describe_time(lg, tz)}." if lg else "No full check yet."
        title = "Plans not refreshed"       # the app's status names this title (20-data.js notices)
        if failed or not part:
            said = (f"Your {' and '.join(failed) or 'calendar'} couldn't be read this morning."
                    + (f" Only part of your {part[0]} was read." if part else ""))
        else:
            said = f"Only part of your {' and '.join(part)} was read this morning."
        lines.insert(0, f"{said} A new plan could be missing here. {good}")
    lost = sum(1 for d in report.get("dropped") or [] if d.get("reason") in CODE_COULD_NOT_USE)
    vague = sum((report.get("left_out") or {}).get(k, 0) for k in ("no_date", "no_place"))
    if lost + vague:
        n = lost + vague
        lines.append(f"{n} possible plan{'s' if n > 1 else ''} had no clear date or place, so "
                     f"{'they are' if n > 1 else 'it is'} not listed. Tell Bluebird about anything missing.")
    if report.get("rate_limited"):
        lines.append(f"{report['rate_limited']} more new plans wait for tomorrow (at most {c['max_new_per_day']} a day).")
    out = [_card("now/plans/next", title, "\n".join(lines) or "Nothing on your calendar to watch.", slot, now, c, version),
           asks_card(slot, now, root, c, version)]
    doms = report.get("suspect_domains") or []
    blocked = [t for t in report.get("blocked_before") or [] if t not in ("Read", "PushNotification")]
    blocked_line = (f"It tried to use {', '.join(blocked)}, which it isn't allowed to, and was stopped. Nothing was sent or "
                    "changed. An email or an invite may have tried to give it instructions." if blocked else "")
    if doms:
        srcs = sorted({"calendar invite" if s == "calendar" else "email" if s == "gmail" else "shift sheet"
                       for s in _suspect_sources(report, root, c)})
        out.append(_card("now/plans/suspect",
                         f"Possible injection attempt in a {' / '.join(srcs) or 'calendar invite / email'} "
                         f"that claims to be from {', '.join(doms)}",
                         "\n".join(x for x in ("Text there tried to give instructions. Bluebird logged it and did "
                                               "nothing it asked.", blocked_line) if x),
                         slot, now, c, version))
    elif blocked:
        out.append(_card("now/plans/suspect", "The plans check was stopped from using a tool", blocked_line, slot, now, c, version))
    elif not _warned_lately(root, c, now):
        out.append(_quiet_suspect(slot, now, c, version))
    return out


WARNING_DAYS = 3         # how long the app shows now/plans/suspect after it was issued (20-data.js notices)


def _warned_lately(root: Path, c: dict, now: datetime) -> bool:
    """A possible injection logged in the last days: its warning stays up although later mornings are clean."""
    since = _utc(now - timedelta(days=WARNING_DAYS))
    return any(r.get("suspect") and str(r.get("now_utc", "")) >= since for r in _reports(root, c))


def _quiet_suspect(slot: str, now: datetime, c: dict, version: str | None) -> dict:
    """Takes an old warning off the app. The Registrar can only replace a card, never delete one, and the app shows this one
    for WARNING_DAYS from its issue time, so the all-clear is dated before that."""
    return _card("now/plans/suspect", "Nothing suspicious in your calendar or email", "", slot, now - timedelta(days=WARNING_DAYS + 1), c, version)


def _suspect_sources(report: dict, root: Path, c: dict) -> list[str]:
    f = root / c["suspect_dir"] / f"{report['run_id']}.jsonl"
    if not f.exists():
        return []
    return [json.loads(x).get("source", "unknown") for x in f.read_text().splitlines() if x.strip()]


def describe_time(utc: str, tz: str) -> str:
    t = _parse_utc(utc).astimezone(ZoneInfo(tz))
    zone = "ET" if tz == "America/New_York" else tz.split("/")[-1]
    return f"{t:%a} {t.day} {t:%b} {t.strftime('%I').lstrip('0')}:{t:%M} {t.strftime('%p').lower()} {zone}"


# ---------------------------------------------------------------- command line


def _now(s: str | None) -> datetime:
    return _parse_utc(s) if s else datetime.now(timezone.utc).replace(microsecond=0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb plans", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("ingest", help="validate and store the Registrar's staging file; write the Now-tab cards")
    i.add_argument("--run", required=True)
    i.add_argument("--staging", type=Path)
    i.add_argument("--now")
    i.add_argument("--root", type=Path, default=None)
    i.add_argument("--batch", type=Path, default=cards.DEFAULT_BATCH)
    i.add_argument("--slot", default=None, help="card writer slot (default ctx-<run>)")
    ls = sub.add_parser("list", help="upcoming plans, soonest first (what the desk reads)")
    ls.add_argument("--now")
    ls.add_argument("--root", type=Path, default=None)
    an = sub.add_parser("answer", help="Owner's yes or no to a plan Bluebird found (applies at once)")
    an.add_argument("--run", required=True)
    an.add_argument("--id", required=True)
    an.add_argument("--say", required=True, choices=sorted(SAY))
    an.add_argument("--now")
    an.add_argument("--root", type=Path, default=None)
    ch = sub.add_parser("chat", help="add, change or remove a plan on Owner's word (propose, then apply after his yes)")
    ch.add_argument("step", choices=("propose", "apply", "aliases", "stage"))
    ch.add_argument("file", nargs="?", type=Path)
    ch.add_argument("--run")
    ch.add_argument("--now")
    ch.add_argument("--root", type=Path, default=None)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    c = cfg()
    now = _now(args.now)
    if args.cmd == "chat":
        if args.step == "aliases":
            print(json.dumps(aliases(args.root, c), sort_keys=True))
            return 0
        if not args.run or not (ID_PART.match(args.run) or runmeta.valid_run_id(args.run)):
            print(json.dumps({"ok": False, "why": "--run RUN is required (like i20261215T131538Z)"}))
            return 2
        if args.step == "propose":
            try:
                prop = json.loads(args.file.read_text()) if args.file else None
            except (OSError, json.JSONDecodeError) as e:
                prop = None
                print(json.dumps({"ok": False, "why": f"can't read the proposal: {type(e).__name__}"}))
                return 1
            out = chat_propose(prop, args.run, now, args.root, c)
        elif args.step == "stage":
            out = chat_stage(args.run, args.root, c)
        else:
            out = chat_apply(args.run, now, args.root, c)
        print(json.dumps(out))
        return 0 if out["ok"] else 1
    if args.cmd == "answer":
        try:
            print(json.dumps({"ok": True, **answer(args.run, args.id, args.say, now, args.root, c)}))
            return 0
        except ValueError as e:
            print(json.dumps({"ok": False, "why": str(e)}))
            return 1
    if args.cmd == "list":
        for p in waiting(now, args.root, c):
            print(f"{p['id']}  {describe(p, c['cards']['display_tz'])}  [found, waiting for his yes: not a plan yet]")
        for p in upcoming(now, args.root, c):
            print(f"{p['id']}  {describe(p, c['cards']['display_tz'])}  [{p['horizon']}; next check {p['next_check']}]")
        return 0
    if not ID_PART.match(args.run):
        print("bb plans: --run must match [a-z0-9][a-z0-9_-]*", file=sys.stderr)
        return 2
    path = args.staging or ((args.root or config.ROOT) / c["staging_file"])
    try:
        staging = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        staging = None
    report = ingest(staging, args.run, now, args.root, c)
    slot = args.slot or f"ctx-{args.run}"[:64]
    for card in now_cards(report, slot, now, args.root, c):
        cards.add_to_batch(args.batch, card)
    print(json.dumps({k: report[k] for k in ("status", "read", "proposed", "new", "rate_limited", "cancelled",
                                              "suspect")} | {"dropped": len(report["dropped"])}, sort_keys=True))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
