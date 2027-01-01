"""    python -m bb.morningbrief start [--now UTC]

Prints one JSON line: {"fire": "case:<id>;tier:<tier>", ...} (exit 0), or {"fire": null, "why": ...} (exit 10).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import case as bbcase  # noqa: E402
from bb import config  # noqa: E402

SEAT_QUESTIONS = {
    "ensemble-analyst": ("For the events framed here, which ensemble members and clusters drive the odds, is the "
                         "spread trustworthy, and has the guidance trended since yesterday?"),
    "mesoscale-analyst": ("Inside 60 hours: what do soundings and the storm-scale runs say about precipitation "
                          "type, timing, banding and wind for these events?"),
    "local-analyst": ("What does the NWS office say, and does the local setting (terrain, coast, cold air, urban "
                      "heat) push these events above or below the guidance?"),
    "observations-analyst": ("What is happening now upstream and at the place, and are the models starting from "
                             "the right state? Name the bust signal to watch today."),
}


def cfg() -> dict:
    return config.load("morningbrief")


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def case_id(now: datetime) -> str:
    return f"morning-{now.astimezone(ZoneInfo(cfg()['tz'])):%Y%m%d}"


def _in_us(lat: float, lon: float) -> bool:
    box = config.load("tripwires")["watch"]["box"]
    return box["lat"][0] <= lat <= box["lat"][1] and box["lon"][0] <= lon <= box["lon"][1]


def _ev(i: int, place: dict, start: datetime, end: datetime, var: str, stat: str, op: str, value: float,
        units: str, verifying: str, wording: str) -> dict:
    return {"id": f"E{i}", "place": place, "window": {"start_utc": _utc(start), "end_utc": _utc(end),
                                                      "tz": cfg()["tz"]},
            "variable": var, "statistic": stat, "threshold": {"op": op, "value": value, "units": units},
            "verifying_source": verifying, "wording": wording[:200]}


def _place(name: str, lat: float, lon: float, code: str | None = None) -> dict:
    p = {"kind": "point", "name": name[:120], "lat": lat, "lon": lon}
    if code and len(code) in (3, 4, 5) and code.isalnum():
        p = {"kind": "station", "name": name[:120], "station": code.upper(), "lat": lat, "lon": lon}
    return p


def _when(a: datetime, b: datetime) -> str:
    z = ZoneInfo(cfg()["tz"])
    a, b = a.astimezone(z), b.astimezone(z)
    return f"{a:%a %-d %b}" if a.date() == b.date() else f"{a:%a %-d %b} to {b:%a %-d %b}"


def storm_event(i: int, place: dict, start: datetime, end: datetime, now: datetime, src: str, tail: str) -> dict | None:
    """The thunderstorm question, in the storm months while the National Blend's chance reaches the end of the window
    (bb.nbmthunder.reaches); None otherwise."""
    from bb import nbmthunder
    month = start.astimezone(ZoneInfo(cfg()["tz"])).month
    if place["lat"] >= cfg()["ice_month_lat"].get(month, 90.0) or month not in cfg()["storm_months"] or not nbmthunder.reaches(end, now):
        return None
    return _ev(i, place, start, end, "thunderstorm", "any", ">=", 1, "1", src, f"A thunderstorm {tail}")


def storm_or_gust(i: int, place: dict, start: datetime, end: datetime, now: datetime, src: str, tail: str) -> dict:
    """The warm-season wind-and-storm question: a thunderstorm, else a 45 mph gust (step 4 W1: from May to September
    that wind comes from storms)."""
    return storm_event(i, place, start, end, now, src, tail) or _ev(i, place, start, end, "wind_gust", "max", ">=", cfg()["thresholds"]["gust_ms"], "m s-1", src,
               f"Gusts of 45 mph or more {tail}")


def plan_events(p: dict, now: datetime, cold: bool) -> tuple[str, str, list[dict]]:
    """(question, playbook, events) for one plan."""
    from bb import wants
    snowy = wants.wants_snow(p, now)
    t = cfg()["thresholds"]
    pl = p["place"]
    src = "NWS observations nearest the place (IEM), totals over the window"
    if p.get("type") == "flight":
        dep = _parse(p["start"])
        arr = _parse(p["end"])
        a0, a1 = max(now, dep - timedelta(hours=cfg()["flight_before_h"])), dep + timedelta(hours=cfg()["flight_after_h"])
        place = _place(pl["name"], pl["lat"], pl["lon"], pl.get("code"))
        evs = [_ev(1, place, a0, a1, "snow_depth_new", "total", ">=", t["snow_travel_m"], "m", src,
                   f"An inch or more of snow at {pl['name']} around take-off")]
        to = p.get("to") if isinstance(p.get("to"), dict) else None
        if to:
            evs.append(_ev(2, _place(to["name"], to["lat"], to["lon"], to.get("code")),
                           max(now, arr - timedelta(hours=cfg()["flight_after_h"])),
                           arr + timedelta(hours=cfg()["flight_after_h"]), "snow_depth_new", "total", ">=",
                           t["snow_travel_m"], "m", src, f"An inch or more of snow at {to['name']} around landing"))
        evs.append(_ev(len(evs) + 1, place, a0, a1, "wind_gust", "max", ">=", t["gust_ms"], "m s-1", src,
                       f"Gusts of 45 mph or more at {pl['name']} around take-off"))
        storm = storm_event(len(evs) + 1, place, a0, a1, now, src, f"at {pl['name']} around take-off")
        if cold:       # April: the storm takes freezing rain's place (the Standing Watch still adds ice it sees)
            evs.append(storm or _ev(len(evs) + 1, place, a0, a1, "ice_accretion", "total", ">=", t["ice_any_m"], "m", src,
                                    f"Any freezing rain at {pl['name']} around take-off"))
        if not cold:
            evs[0] = _ev(1, place, a0, a1, "precip_amount", "total", ">=", t["rain_measurable_m"], "m", src,
                         f"Measurable rain at {pl['name']} around take-off")
            evs = [e for e in evs if e["variable"] != "snow_depth_new"]
            if storm:
                evs.append(storm)
            if to:
                a, b = max(now, arr - timedelta(hours=cfg()["flight_after_h"])), arr + timedelta(hours=cfg()["flight_after_h"])
                land = storm_event(len(evs) + 1, _place(to["name"], to["lat"], to["lon"], to.get("code")), a, b, now, src,
                                   f"at {to['name']} around landing")
                evs += [land] if land else []
            for i, e in enumerate(evs):
                e["id"] = f"E{i + 1}"
        q = f"Weather for your flight {p.get('flight_number') or ''} from {pl['name']} on {_when(dep, dep)}".replace("  ", " ")
        return q, "flight", evs
    start, end = max(now, _parse(p["start"])), _parse(p["end"])
    place = _place(pl["name"], pl["lat"], pl["lon"], pl.get("code"))
    span = _when(_parse(p["start"]), end)
    if cold and not snowy:
        # what the weather there is, whichever kind it turns out to be: `pick` puts the likeliest first (bb.asked.rank)
        evs = [_ev(1, place, start, end, "precip_amount", "total", ">=", t["rain_measurable_m"], "m", src,
                   f"Measurable rain or melted snow at {pl['name']} during the plan ({span})"),
               _ev(2, place, start, end, "wind_gust", "max", ">=", t["gust_ms"], "m s-1", src,
                   f"Gusts of 45 mph or more at {pl['name']} during the plan"),
               _ev(3, place, start, end, "snow_depth_new", "total", ">=", t["snow_travel_m"], "m", src,
                   f"An inch or more of snow at {pl['name']} during the plan ({span})"),
               storm_event(4, place, start, end, now, src, f"at {pl['name']} during the plan")
               or _ev(4, place, start, end, "ice_accretion", "total", ">=", t["ice_any_m"], "m", src,
                      f"Any freezing rain at {pl['name']} during the plan")]
        book = "winter_storm"
    elif cold:
        evs = [_ev(1, place, start, end, "snow_depth_new", "total", ">=", t["snow_travel_m"], "m", src,
                   f"An inch or more of snow at {pl['name']} during the plan ({span})"),
               storm_event(2, place, start, end, now, src, f"at {pl['name']} during the plan")
               or _ev(2, place, start, end, "ice_accretion", "total", ">=", t["ice_any_m"], "m", src,
                      f"Any freezing rain at {pl['name']} during the plan"),
               _ev(3, place, start, end, "wind_gust", "max", ">=", t["gust_ms"], "m s-1", src,
                   f"Gusts of 45 mph or more at {pl['name']} during the plan")]
        book = "winter_storm"
    else:
        evs = [_ev(1, place, start, end, "precip_amount", "total", ">=", t["rain_measurable_m"], "m", src,
                   f"Measurable rain at {pl['name']} during the plan ({span})"),
               _ev(2, place, start, end, "air_temperature", "max", ">=", t["heat_k"], "K", src,
                   f"90°F or hotter at {pl['name']} during the plan"),
               storm_or_gust(3, place, start, end, now, src, f"at {pl['name']} during the plan")]
        book = "rain"
    return f"What's the weather outlook for your plan at {pl['name']} ({span})?", book, evs


def today_events(where: dict, now: datetime, cold: bool) -> tuple[str, str, list[dict]] | None:
    st = next((s for s in where.get("stations", []) if s != "kville"), None)
    if where.get("town"):
        pl, st = where["town"], None
    elif where.get("source") == "manual":
        pl, st = {"name": where["place"], "lat": where["lat"], "lon": where["lon"]}, None
    elif not st:
        return None
    else:
        pl = config.place(st)
    if not _in_us(pl["lat"], pl["lon"]):
        return None
    z = ZoneInfo(cfg()["tz"])
    loc = now.astimezone(z)
    end = datetime(loc.year, loc.month, loc.day, tzinfo=z) + timedelta(days=1)
    t = cfg()["thresholds"]
    place = _place(pl["name"], pl["lat"], pl["lon"], pl.get("station") or st)
    src = f"{st.upper()} observations (IEM), over the window" if st else "NWS observations nearest the place (IEM), totals over the window"
    evs = [_ev(1, place, now, end, "precip_amount", "total", ">=", t["rain_measurable_m"], "m", src,
               f"Measurable rain or melted snow at {pl['name']} today")]
    if cold:
        evs.append(_ev(2, place, now, end, "snow_depth_new", "total", ">=", t["snow_measurable_m"], "m", src,
                       f"Any snow I'd notice (0.1 in or more) at {pl['name']} today"))
    else:
        evs.append(_ev(2, place, now, end, "air_temperature", "max", ">=", t["heat_k"], "K", src,
                       f"90°F or hotter at {pl['name']} today"))
    evs.append(_ev(3, place, now, end, "wind_gust", "max", ">=", t["gust_ms"], "m s-1", src,
                   f"Gusts of 45 mph or more at {pl['name']} today") if cold
               else storm_or_gust(3, place, now, end, now, src, f"at {pl['name']} today"))
    storm = storm_event(4, place, now, end, now, src, f"at {pl['name']} today") if cold else None
    if storm:
        evs.append(storm)
    return f"What's today's weather in {where.get('place') or pl['name']}?", ("winter_storm" if cold else "rain"), evs


HOME_GROUPS = {"snow": "snow", "snow_major": "snow", "wind": "gust", "rain": "rain", "ice": "ice"}


def home_alert_event(now: datetime, root: Path | None, where: dict, n: int) -> dict | None:
    """"""
    from bb import nowrefresh, planpush, watch
    try:
        rec = nowrefresh.last_refresh(root)
        if not (rec and rec.get("cards")):
            rec = watch.latest(root)
    except Exception:  # noqa: BLE001 - no screen record: nothing to add
        return None
    if not rec:
        return None
    z = ZoneInfo(cfg()["tz"])
    today = now.astimezone(z).date()
    tomorrow = (today + timedelta(days=1)).isoformat()
    homes = {p["id"]: p for p in rec.get("places", []) if p.get("role") == "home" or p.get("here")}
    if where.get("source") == "manual":
        from bb import setwhere
        homes = {k: p for k, p in homes.items() if k == setwhere.screen_id(where, now, root)}
    cands = [c for c in rec.get("cards", []) if c.get("level") in ("watching", "heads_up") and c.get("place") in homes
             and c.get("group") in HOME_GROUPS and c.get("first", "9999") <= tomorrow and c.get("last", "") >= today.isoformat()
             and not planpush.elsewhere(c | {"last": min(c["last"], tomorrow)}, rec)]
    if not cands:
        return None
    c = sorted(cands, key=lambda c: (c["level"] != "heads_up", c["first"]))[0]
    hp = homes[c["place"]]
    st = c["place"]                             # the place the watch looked at, so the question is about the same spot
    try:
        pl = config.place(st)
    except Exception:  # noqa: BLE001 - a town of its own, in no list of stations
        pl, st = {"name": hp.get("name") or st, "lat": hp.get("lat"), "lon": hp.get("lon")}, None
    if pl.get("lat") is None:
        return None
    last = min(c["last"], tomorrow)
    if last == tomorrow and tomorrow in (hp.get("away") or {}):
        last = today.isoformat()
    begin = datetime.fromisoformat(tomorrow).replace(tzinfo=z) if today.isoformat() in (hp.get("away") or {}) else now
    end = datetime.fromisoformat(last).replace(tzinfo=z) + timedelta(days=1)
    t = cfg()["thresholds"]
    place = _place(pl["name"], pl["lat"], pl["lon"], pl.get("station") or st)
    src = f"{st.upper()} observations (IEM), over the window" if st else "NWS observations nearest the place (IEM), totals over the window"
    span = "tomorrow" if begin != now else "today" if last == today.isoformat() else "today and tomorrow"
    kind = HOME_GROUPS[c["group"]]
    if kind == "snow":
        return _ev(n, place, begin, end, "snow_depth_new", "total", ">=", t["snow_travel_m"], "m", src,
                   f"An inch or more of snow at {pl['name']} {span} (the Standing Watch is watching it)")
    if kind == "gust":
        return _ev(n, place, begin, end, "wind_gust", "max", ">=", t["gust_ms"], "m s-1", src,
                   f"Gusts of 45 mph or more at {pl['name']} {span} (the Standing Watch is watching it)")
    if kind == "ice":
        return _ev(n, place, begin, end, "ice_accretion", "total", ">=", t["ice_any_m"], "m", src,
                   f"Any freezing rain at {pl['name']} {span} (the Standing Watch is watching it)")
    return _ev(n, place, begin, end, "precip_amount", "total", ">=", t["rain_measurable_m"], "m", src,
               f"Measurable rain at {pl['name']} {span} (the Standing Watch is watching it)")


def _screen(root: Path | None) -> dict | None:
    from bb import nowrefresh, watch
    try:
        rec = nowrefresh.last_refresh(root)
        return rec if rec and rec.get("cards") else watch.latest(root)
    except Exception:  # noqa: BLE001 - no screen record: nothing to add
        return None


def plan_watch_event(now: datetime, root: Path | None, p: dict, evs: list[dict]) -> dict | None:
    """"""
    rec = _screen(root)
    if not rec:
        return None
    z = ZoneInfo(cfg()["tz"])
    p0, p1 = max(now, _parse(p["start"])), _parse(p["end"])
    from bb import wants
    places = {r["id"] for r in (wants._row(p, x, rec) for x in wants._ends(p)[:1]) if r}      # near home, the home station's
    w = config.load("tripwires")["hazards"]
    pl = p["place"]
    place = _place(pl["name"], pl["lat"], pl["lon"], pl.get("code"))
    src = "NWS observations nearest the place (IEM), over the window"
    have = {(e["variable"], round(e["threshold"]["value"], 6)) for e in evs}
    cands = sorted((c for c in rec.get("cards", []) if c.get("place") in places
                    and c.get("level") in ("watching", "heads_up")),
                   key=lambda c: (c["level"] != "heads_up", c.get("first", "")))
    for c in cands:
        a = max(p0, datetime.fromisoformat(c["first"]).replace(tzinfo=z))
        b = min(p1, datetime.fromisoformat(c["last"]).replace(tzinfo=z) + timedelta(days=1))
        if b <= a:
            continue
        g, day = c.get("group"), _when(a, b - timedelta(seconds=1))
        tag = f"at {pl['name']} {'on ' if a.date() == (b - timedelta(seconds=1)).date() else ''}{day} " \
              "(the Standing Watch is watching it)"
        if g == "cold":
            k = float(w["cold"]["event_min_k"])
            ev = ("air_temperature", "min", "<=", k, "K", f"A low of {round((k - 273.15) * 9 / 5 + 32)}°F or colder {tag}")
        elif g == "snow_major":
            ev = ("snow_depth_new", "total", ">=", cfg()["thresholds"]["snow_major_m"], "m", f"4 inches or more of snow {tag}")
        elif g == "snow":
            ev = ("snow_depth_new", "total", ">=", cfg()["thresholds"]["snow_travel_m"], "m", f"An inch or more of snow {tag}")
        elif g == "wind":
            ev = ("wind_gust", "max", ">=", float(w["wind"]["event_gust_ms"]), "m s-1", f"Gusts of 45 mph or more {tag}")
        elif g == "ice":
            ev = ("ice_accretion", "total", ">=", cfg()["thresholds"]["ice_any_m"], "m", f"Any freezing rain {tag}")
        elif g == "ice_hi":
            ev = ("ice_accretion", "total", ">=", cfg()["thresholds"]["ice_heavy_m"], "m", f"A tenth of an inch or more of ice {tag}")
        elif g == "rain":
            ev = ("precip_amount", "total", ">=", float(w["rain"]["event_24h_m"]), "m", f"2 inches or more of rain {tag}")
        else:
            continue
        if (ev[0], round(ev[3], 6)) in have:
            continue
        return _ev(len(evs) + 1, place, a, b, ev[0], ev[1], ev[2], ev[3], ev[4], src, ev[5])
    return None


def _release(now: datetime) -> datetime:
    """Today's release time, 7:00 am where the desk keeps its clock."""
    h, m = (int(x) for x in str(cfg().get("release_local", "07:00")).split(":"))
    return now.astimezone(ZoneInfo(cfg()["tz"])).replace(hour=h, minute=m, second=0, microsecond=0)


def pick(now: datetime, root: Path | None = None) -> dict | None:
    """The morning's question (question.v1), or None when there's no US place to brief."""
    from bb import plans, whereabouts
    c = cfg()
    cold = now.astimezone(ZoneInfo(c["tz"])).month in c["cold_months"]
    horizon = now + timedelta(days=int(c["plan_days"]))
    framed = None
    plan_id = plan_type = None
    try:
        ups = plans.upcoming(now, root)
    except Exception:  # noqa: BLE001 - a broken registry falls back to today's weather
        ups = []
    cands = [p for p in ups if _parse(p["start"]) <= horizon and isinstance(p.get("place"), dict)
             and _in_us(p["place"]["lat"], p["place"]["lon"])]
    z = ZoneInfo(c["tz"])
    cands.sort(key=lambda p: (_parse(p["start"]).astimezone(z).date(), p.get("type") == "flight", p["start"]))
    moved = [p for p in cands if p.get("moves_base") is True and _parse(p["start"]).astimezone(z).date() <= now.astimezone(z).date()]
    if len(moved) > 1:
        newest = max(moved, key=lambda p: _parse(p["start"]))
        cands = [p for p in cands if p is newest or p not in moved]
    opens = max(now, _release(now)) + timedelta(seconds=1)
    if cands:
        p = cands[0]
        from bb import asked, wants
        framed, plan_id, plan_type = plan_events(p, now, cold), p["id"], p.get("type")
        q0, book0, evs0 = framed
        if not wants.wants_snow(p, now):
            evs0 = asked.wanted_first(asked.rank(evs0, _screen(root)), evs0, p.get("want"))
            framed = (q0, book0, evs0)
        if len(evs0) < 4:
            try:
                here = whereabouts.at(opens, root=root)      # on the plan's own trip, home isn't "where you are today"
                extra = None if here.get("source") == "trip" and here.get("plan_id") == p["id"] else home_alert_event(now, root, here, len(evs0) + 1)
            except Exception:  # noqa: BLE001 - the plan briefing stands without it
                extra = None
            if extra:
                from bb.pushwords import _same_ask
                extra = None if any(_same_ask(extra, e) for e in evs0) else extra
            if extra:
                framed = (q0 + " And the weather where you are today.", book0, evs0 + [extra])
            else:       # the home alert keeps its slot (R2 N3); else the plan's own Standing Watch alert
                try:
                    extra = plan_watch_event(now, root, p, evs0)
                except Exception:  # noqa: BLE001 - the plan briefing stands without it
                    extra = None
                if extra:
                    framed = (q0, book0, evs0 + [extra])
    else:
        framed = today_events(whereabouts.at(opens, root=root), now, cold)
    if framed is None:
        return None
    q, book, evs = framed
    if plan_id:     # step 3 3.1: the trip's own question (its window and line), so the briefing's number is the card's
        from bb import answers
        try:
            answers.snap({"plan_id": plan_id, "events": evs}, now, root)
        except Exception:  # noqa: BLE001 - the plan briefing stands with its own window
            pass
    release = _release(now)
    out = {"schema": "question.v1", "case": case_id(now), "asked_utc": _utc(now), "plan_id": plan_id,
           "plan_type": plan_type,
           "release_utc": _utc(release) if release > now else None,
           "question": q[:1000], "playbook": book, "tier": c["tier"], "events": evs[:4],
           "seat_questions": dict(SEAT_QUESTIONS)}
    try:
        from bb import asked, pushwords
        if asked.include(out, now, root):
            his = [pushwords.phrase(e) for e in out["events"] if e.get("asked")]
            out["question"] = f"{q} And what you asked: how likely is {' and '.join(his)}?"[:1000]
    except Exception:  # noqa: BLE001 - the morning's own question stands without it
        pass
    return out


def standing_case(plan_id: str | None, now: datetime, root: Path, skip: str = "") -> dict | None:
    """A case on the same plan framed within `reuse_hours` (step 1 F2 1.8): its briefing, done or still running,
    is this morning's. Newest first. None when the morning has no plan or nothing recent asks about it."""
    if not plan_id:
        return None
    since = now - timedelta(hours=float(cfg().get("reuse_hours", 0)))
    hits = []
    for qp in (root / "cases").glob("*/question.json"):
        if qp.parent.name == skip:
            continue
        try:
            q = json.loads(qp.read_text())
        except (OSError, ValueError):
            continue
        asked = q.get("asked_utc")
        if q.get("plan_id") != plan_id or not asked or not (since <= _parse(asked) <= now):
            continue
        hits.append({"case": qp.parent.name, "asked_utc": asked})
    return max(hits, key=lambda h: h["asked_utc"]) if hits else None


def start(now: datetime, root: Path | None = None) -> tuple[int, dict]:
    from bb import budget
    from bb import question as bbq
    root = root or config.ROOT
    if (root / "ops" / "PAUSE").exists():
        return 10, {"fire": None, "why": "ops/PAUSE exists: no morning briefing"}
    q = pick(now, root)
    if q is None:
        return 10, {"fire": None, "why": "no US place to brief today (abroad, no US plan within "
                                         f"{cfg()['plan_days']} days)"}
    b = budget.check(q["tier"], now)
    tier = b.get("allowed") or q["tier"]
    if tier in ("quick", "baseline"):
        return 10, {"fire": None, "why": f"weekly budget: {b.get('reason')}"}
    q["tier"] = tier
    errs = bbq.check(q)
    if errs:
        return 2, {"fire": None, "why": "framing failed", "errors": errs}
    cdir = bbcase.case_path(q["case"], root / "cases")
    path = cdir / "question.json"
    if path.is_file():
        return 10, {"fire": None, "why": "already framed this morning; that run answers"}
    stands = standing_case(q.get("plan_id"), now, root, skip=q["case"])
    if stands:
        at = _parse(stands["asked_utc"]).astimezone(ZoneInfo(cfg()["tz"]))
        return 10, {"fire": None, "stands": stands["case"],
                    "why": f"the briefing asked at {at:%-I:%M %p} ET on this plan ({stands['case']}) is this "
                           "morning's; no second case for the same plan question"}
    bbcase.new_case(q, f"d{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}", root / "cases", now)   # question + phase
    try:                    # step 3 C3 (JC-S3-21): the side questions for every analyst's brief; never blocks the run
        from bb import skillq
        qs, gaps = skillq.pick(now)
        skillq.write(cdir, qs, gaps, now)
    except Exception:  # noqa: BLE001
        pass
    return 0, {"fire": f"case:{q['case']};tier:{tier}", "question": q["question"], "plan_id": q["plan_id"],
               "words_only": bbq.unnumbered(q)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.morningbrief", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--now")
    a = ap.parse_args(argv)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)
    code, out = start(now)
    print(json.dumps(out))
    return code


if __name__ == "__main__":
    sys.exit(main())
