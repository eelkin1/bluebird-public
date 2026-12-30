"""For the plan's own spot (both airports of a flight): the official warnings in force during the plan with their text, the
National Weather Service's forecast for each of the plan's days, the forecast office's own notes, and a short judgement.
The Dashboard Editor writes the judgement in the hourly run it already makes (bb.dashboard); until it has, or when the
forecast has moved since, code writes it from the same numbers. Hour by hour and what each model says stay on the
place's `now/<place>/hours` card.

A part that couldn't be read is named in the spot's `missing`: the page never shows "no warnings" it didn't check.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, engine, nwsapi, planhours, render, units

HELD = "ops/runs/dashboard/plans.json"
READS = "ops/runs/dashboard/plan-reads.json"      # the last good read of each plan spot
SEVERITY = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3}
_GUST = re.compile(r"gusts? (?:as high as|up to|to) (\d+) mph", re.I)
_AMOUNT = re.compile(r"New (?:rainfall|snow|precipitation|ice)\b.*?(?=\.(?:\s|$))", re.I)


def settings() -> dict:
    return config.load("planpage")


def _t(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _z(t: datetime | None) -> str | None:
    return None if t is None else t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- what the Weather Service says

def windows(p: dict) -> list[dict]:
    """[{role, place, start, end}]: the plan's spots and when it is at each. A flight is at one airport, then the other;
    a drive or train has both its towns."""
    s, e = _t(p["start"]), _t(p["end"])
    if p.get("type") == "flight" and p.get("to"):
        m = timedelta(hours=float(config.load("wants")["hours"]["around_flight_h"]))
        return [{"role": "from", "place": p["place"], "start": s - m, "end": s + m},
                {"role": "to", "place": p["to"], "start": e - m, "end": e + m}]
    if p.get("type") in planhours.ROAD and p.get("to"):
        return [{"role": r, "place": p[k], "start": s, "end": max(e, s + timedelta(hours=1))} for r, k in (("from", "place"), ("to", "to"))]
    return [{"role": "there", "place": p["place"], "start": s, "end": max(e, s + timedelta(hours=1))}]


def own_places(now: datetime, root: Path | None = None, have: list[dict] = ()) -> list[dict]:
    """Each plan's own spots in the next days that no screened place already sits on: they get their own model rows and
    hour-by-hour chart. A trip's own row in the Standing Watch (bb.watch.places) already counts as one."""
    from bb import plans, watch
    c, out = settings(), []
    for p in plans.upcoming(now, root):
        s = _t(p.get("start"))
        if s is None or s > now + timedelta(days=float(c["chart_days"])):
            continue
        for i, x in enumerate((p.get("place"), p.get("to"))):
            if not x or x.get("lat") is None or not watch._in_box(x["lat"], x["lon"]):
                continue
            if any(y.get("lat") is not None and plans.distance_m(x, y) <= float(c["same_spot_km"]) * 1000 for y in [*have, *out]):
                continue
            out.append({"id": p["id"] + ("-to" if i else ""), "name": x.get("name"), "lat": x["lat"], "lon": x["lon"]})
    return out


def days(periods: list[dict], start: datetime, end: datetime, tz: str) -> list[dict]:
    """The forecast's day and night periods that the plan touches, one row per local date. A night belongs to the evening
    it starts, so `low_k` is the low of the night after that day, as the Weather Service gives it."""
    z, out = ZoneInfo(tz), {}
    for x in periods:
        a, b = _t(x.get("start")), _t(x.get("end"))
        if a is None or b is None or a >= end or b <= start:
            continue
        loc = a.astimezone(z)
        d = (loc.date() - timedelta(days=1)) if not x["daytime"] and loc.hour < 6 else loc.date()
        text = x.get("detailed") or ""
        gust, amount = _GUST.search(text), _AMOUNT.search(text)
        coded = {"engine": x["engine"]} if x.get("engine") else {}         # which figures are Bluebird's own code's (bb.engine.periods)
        part = coded | {"words": x.get("short"), "pop": x.get("pop"), "wind_ms": planhours.wind_ms(x.get("wind")),
                "gust_ms": round(units.to_si(float(gust.group(1)), "mph", "speed"), 2) if gust else None,
                "amount": amount.group(0) if amount else None, "text": text or None}
        row = out.setdefault(d.isoformat(), {"date": d.isoformat(), "high_k": None, "low_k": None, "day": None, "night": None})
        row["day" if x["daytime"] else "night"] = part
        row["high_k" if x["daytime"] else "low_k"] = x.get("temperature_k")
    return [out[k] for k in sorted(out)]


def warnings(rows: list[dict], start: datetime, end: datetime, now: datetime) -> list[dict]:
    """Alerts in force at some point of the plan, the most severe first."""
    cap, out = int(settings()["text_max"]), []
    for a in rows:
        on, off = _t(a.get("onset")) or _t(a.get("sent")) or now, _t(a.get("ends")) or _t(a.get("expires"))
        if on >= end or (off and (off <= start or off <= now)):
            continue
        out.append({"event": a.get("event") or "Weather alert", "severity": a.get("severity"), "onset_utc": _z(on), "ends_utc": _z(off),
                    "sent_utc": _z(_t(a.get("sent"))), "by": a.get("senderName"), "headline": a.get("headline"),
                    "text": (a.get("description") or "")[:cap] or None, "do": (a.get("instruction") or "")[:cap] or None})
    return sorted(out, key=lambda a: (SEVERITY.get(a["severity"], 4), a["onset_utc"]))


def fetch(p: dict, now: datetime, session=None) -> list[dict]:
    """One entry per spot. Raises nothing: a part that fails is in `missing`."""
    from bb import watch
    c, out = settings(), []
    for w in windows(p):
        pl, start = w["place"], max(w["start"], now)
        spot = {"role": w["role"], "name": pl.get("name"), "lat": pl["lat"], "lon": pl["lon"], "tz": p.get("tz") or "America/New_York", "covered": True, "alerts": [],
                "days": [], "notes": [], "forecast_utc": None, "notes_utc": None, "starts": None, "through": None, "missing": []}
        out.append(spot)
        if not watch._in_box(pl["lat"], pl["lon"]):
            spot["covered"] = False
            opens = (w["start"] - timedelta(days=int(c["chart_days"]))).date()       # when bb.localcast starts on it
            spot["starts"] = opens.isoformat() if opens > now.date() else None
            continue
        if w["end"] <= now:
            continue
        first = w["start"].astimezone(ZoneInfo(spot["tz"])).date()
        opens = first - timedelta(days=int(c["reach_days"]))
        if opens > now.astimezone(ZoneInfo(spot["tz"])).date():
            spot["starts"] = opens.isoformat()
            continue
        try:
            spot["alerts"] = warnings(nwsapi.alerts(pl["lat"], pl["lon"], session, text=True), start, w["end"], now)
        except Exception:  # noqa: BLE001 - said on the page, never read as "none"
            spot["missing"].append("alerts")
        try:
            pt = nwsapi.points(pl["lat"], pl["lon"], session)
            doc = nwsapi.forecast(pt["forecast_url"], session)
            spot["days"] = days(engine.periods(doc["periods"], pl["lat"], pl["lon"], now), start, w["end"], spot["tz"])
            last = (w["end"] - timedelta(seconds=1)).astimezone(ZoneInfo(spot["tz"])).date().isoformat()
            if spot["days"] and spot["days"][-1]["date"] < last:
                spot["through"] = spot["days"][-1]["date"]
            spot["forecast_utc"] = _z(_t(doc["updated"] or doc["generated"]))
        except Exception:  # noqa: BLE001
            spot["missing"].append("forecast")
            continue
        if w["start"] <= now + timedelta(days=float(c["notes_days"])):
            try:
                afd = nwsapi.afd(pt["wfo"], session)
                spot["notes"], spot["notes_utc"] = afd["key_messages"][:int(c["notes_max"])], _z(_t(afd["issued"]))
            except Exception:  # noqa: BLE001
                spot["missing"].append("notes")
    return out


LIVE = fetch                                      # a test's own `fetch` brings no delay odds with it


# ---------------------------------------------------------------- the judgement

def _day(d: str) -> str:
    return f"{date.fromisoformat(d):%A}"


def _parts(row: dict) -> list[dict]:
    return [x for x in (row["day"], row["night"]) if x]


def _top(row: dict, key: str) -> float | None:
    vals = [x[key] for x in _parts(row) if x.get(key) is not None]
    return max(vals) if vals else None


def _deg(k: float) -> str:
    return units.render(k, "temperature", 0)


# What a forecast's own words name, in the order the judgement says it. The first five are hazards at any chance.
_KINDS = (("a blizzard", r"blizzard"), ("ice", r"freezing (?:rain|drizzle)|sleet|\bice\b|wintry"), ("heavy snow", r"heavy snow"),
          ("thunderstorms", r"thunder|t-?storm"), ("heavy rain", r"heavy rain"), ("snow", r"snow|flurr"), ("rain", r"rain|shower|drizzle"))
HAZARDS = {"a blizzard", "ice", "heavy snow", "thunderstorms", "heavy rain"}


def _kinds(words: str) -> list[str]:
    """["snow"] for "Snow Showers", ["ice"] for "Freezing Rain": what one stretch of the forecast's words says would fall."""
    w = re.sub(r"(snow|rain|thunder)\s?(?:showers|shower|storms?)", r"\1", words.lower())
    out = []
    for name, pat in _KINDS:                       # a word counts once: "freezing rain" is ice, not rain as well
        w, n = re.subn(pat, " ", w)
        if n:
            out.append(name)
    return [k for k in out if not (k == "snow" and {"heavy snow", "a blizzard"} & set(out)) and not (k == "rain" and {"heavy rain", "thunderstorms"} & set(out))]


def _falls(row: dict) -> str:
    """What the chance is of, from the day's own wording: "rain" on a day that says rain; "rain or snow" when it can't tell."""
    ks = {k for x in _parts(row) for k in _kinds(str(x["words"] or ""))}
    rain, snow = bool(ks & {"rain", "heavy rain", "thunderstorms"}), bool(ks & {"snow", "heavy snow", "a blizzard"})
    return "rain, snow or ice" if "ice" in ks else "rain or snow" if rain == snow else "snow" if snow else "rain"


def _short(row: dict) -> str:
    """The day's numbers in a few words: "high 65°F, low 42°F, 97% chance of rain, gusts 46 mph"."""
    pop, gust, wind = _top(row, "pop"), _top(row, "gust_ms"), _top(row, "wind_ms")
    bits = [f"high {_deg(row['high_k'])}" if row["high_k"] is not None else None, f"low {_deg(row['low_k'])}" if row["low_k"] is not None else None,
            f"{render.pct_text(pop)} chance of {_falls(row)}" if pop else None,
            f"gusts {units.render(gust, 'speed', 0)}" if gust else f"steady wind up to {units.render(wind, 'speed', 0)}" if wind else None]
    return ", ".join(b for b in bits if b)


def figures(page: dict) -> list[dict]:
    """[{key, text, short, days}]: every number the judgement may use, worded by code. `key` stays the same from hour to hour;
    `days` are the weekdays it speaks for, so words that name a day can be held to a figure for that day."""
    out, took = [], {}
    for i, s in enumerate(page["spots"]):
        where = str(s["name"] or "").split(",")[0]
        for a in s["alerts"]:
            z = ZoneInfo(s["tz"])
            say = lambda u: f"{_t(u).astimezone(z):%a %-I %p}" if u else "further notice"  # noqa: E731
            key = f"{i}:alert:{a['event']}"
            took[key] = took.get(key, 0) + 1
            on, off = _t(a["onset_utc"]).astimezone(z).date(), (_t(a["ends_utc"]) or _t(a["onset_utc"])).astimezone(z).date()
            out.append({"key": key if took[key] == 1 else f"{key}:{took[key]}", "short": a["event"],
                        "days": [f"{on + timedelta(days=n):%A}".lower() for n in range(min(7, (off - on).days + 1))],
                        "text": f"{a['event']} for {where}, {say(a['onset_utc'])} to {say(a['ends_utc'])}"})
        for d in s["days"]:
            words = " then ".join(dict.fromkeys(b for x in _parts(d) if x["words"] for b in x["words"].split(" then ")))
            out.append({"key": f"{i}:day:{d['date']}", "days": [_day(d["date"]).lower()], "short": f"{_day(d['date'])[:3]}: {_short(d)}",
                        "text": f"{_day(d['date'])} in {where}: {words}; {_short(d)}"})
    late = page.get("flight") or {}
    if late.get("p"):
        from bb import flightodds
        out.append({"key": "flight:late", "days": [], "short": flightodds.sentence(late), "text": f"The flight itself: {flightodds.sentence(late)}"})
    return out


def _rough(row: dict) -> list[str]:
    """What is rough about a day. Ice, heavy snow, a blizzard, thunderstorms and heavy rain count whenever the forecast names them,
    as "possible" while it hedges; plain rain or snow counts once it is likely."""
    r, sure, maybe = settings()["rough"], [], []
    for x in _parts(row):
        likely, named = (x.get("pop") if x.get("pop") is not None else 1.0) >= r["pop"], False
        for bit in str(x["words"] or "").split(" then "):
            hedged = not likely or re.search(r"chance|possible|isolated|scattered", bit.lower())
            for k in _kinds(bit):
                named = True
                if not hedged:
                    sure.append(k)
                elif k in HAZARDS:
                    maybe.append(k)
                elif likely and x.get("pop") is not None:
                    sure.append(k)
        if likely and x.get("pop") is not None and not named:
            sure.append("rain or snow")
    order = [k for k, _ in _KINDS] + ["rain or snow"]
    sure = sorted({k for k in sure if f"heavy {k}" not in sure and not (k == "snow" and "a blizzard" in sure)}, key=order.index)[:2]          # "heavy snow and snow" says one thing twice
    maybe = [k for k in sorted(set(maybe), key=order.index) if k not in sure][:2]
    out = sure
    if (_top(row, "gust_ms") or 0) >= r["gust_ms"]:
        out.append("strong wind")
    lo = [k for k in (row["high_k"], row["low_k"]) if k is not None]
    if lo and min(lo) <= row.get("bitter_k", r["cold_k"]):          # the website's rows say what counts as bitter in that town (web/daily.py)
        out.append("bitter cold")
    if lo and max(lo) >= r["heat_k"]:
        out.append("dangerous heat")
    out += row.get("also", [])
    return out + ([f"{_join(maybe)} possible"] if maybe else [])


def _weight(what: list[str]) -> int:
    """Which day is the roughest: a hazard outweighs wind, and wind plain rain."""
    return sum(4 if w in HAZARDS else 2 if w == "strong wind" else 1 for w in what)


def _headline(what: list[str], day: str) -> str:
    """"Rain and strong wind on Thursday, ice possible"."""
    sure, maybe = [w for w in what if not w.endswith(" possible")], [w for w in what if w.endswith(" possible")]
    said = f"{_join(sure)} on {day}" + (f", {maybe[0]}" if maybe else "") if sure else f"{maybe[0]} on {day}"
    return said[0].upper() + said[1:]


def _join(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _seen_to(page: dict) -> str | None:
    """The last day the forecast covers, when the plan runs past it."""
    return min((s["through"] for s in page["spots"] if s.get("through")), default=None)


def code_judgement(page: dict) -> dict:
    """Code's own words from the same numbers: the warnings, the roughest day, the range of temperatures."""
    spots = page["spots"]
    alerts = [(i, a) for i, s in enumerate(spots) for a in s["alerts"]]
    rows = [(i, d) for i, s in enumerate(spots) for d in s["days"]]
    out = {"by": "code", "tone": "calm", "headline": "", "points": []}
    if not rows and not alerts:
        starts = [s["starts"] for s in spots if s["starts"]]
        if starts:
            d = date.fromisoformat(min(starts))
            out["headline"] = f"Too early for a daily forecast. It starts {d:%A} {d.day} {d:%b}."
        elif not any(s["covered"] for s in spots):
            out["headline"] = "Outside the Weather Service's area, so Bluebird goes by the computer models"
        else:
            out["headline"] = "The forecast couldn't be read this hour. Bluebird tries again next hour."
        return out
    rough = sorted(((i, d, _rough(d)) for i, d in rows if _rough(d)), key=lambda x: -_weight(x[2]))
    if rough:                                          # the warnings themselves sit right above these words on the page
        _, d, what = rough[0]
        out["headline"], out["tone"] = _headline(what, _day(d["date"])), "heads_up"
    elif alerts:
        out["headline"], out["tone"] = f"{_join(list(dict.fromkeys(a['event'] for _, a in alerts))[:3])} during your plan", "heads_up"
    else:
        seen = _seen_to(page)
        out["headline"] = f"Nothing rough through {_day(seen)}; the rest is too far off" if seen else "No rough weather in the forecast"
        if any("alerts" in s["missing"] for s in spots):
            out["headline"] += ", but warnings couldn't be checked"
    if any(a["severity"] in ("Extreme", "Severe") and "Warning" in a["event"] for _, a in alerts):
        out["tone"] = "alert"
    for i, d, _what in sorted(rough[:2], key=lambda x: x[1]["date"]):
        where = f" in {str(spots[i]['name']).split(',')[0]}" if len(spots) > 1 else ""
        out["points"].append({"text": f"{_day(d['date'])}{where}: {_short(d)}.", "keys": []})
    temps = [k for _, d in rows for k in (d["high_k"], d["low_k"]) if k is not None]
    if temps:
        out["points"].append({"text": f"Temperatures run from {_deg(min(temps))} to {_deg(max(temps))}.", "keys": []})
    if _seen_to(page) and (rough or alerts):
        out["points"].append({"text": f"The daily forecast stops at {_day(_seen_to(page))}; the days after it are too far off.", "keys": []})
    return out


def basis(page: dict) -> str:
    """What the words rest on: the warnings, each day's words and which days are rough. Words written on another basis are dropped."""
    keep = [[s["name"], sorted((a["event"], a["severity"] or "", a["ends_utc"] or "") for a in s["alerts"]), s["missing"], s.get("through"),
             [[d["date"], [x["words"] for x in _parts(d)], _rough(d)] for d in s["days"]]] for s in page["spots"]]
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _nums(page: dict) -> dict[str, list]:
    return {f"{i}:{d['date']}": [d["high_k"], d["low_k"], _top(d, "pop"), _top(d, "gust_ms")] for i, s in enumerate(page["spots"]) for d in s["days"]}


def _moved(was: dict, page: dict) -> bool:
    """A temperature, chance or gust far enough from the one the words were written on that they may no longer be true."""
    m = settings()["moved"]
    tol = (m["temp_k"], m["temp_k"], m["pop"], m["gust_ms"])
    return any(a is not None and b is not None and abs(a - b) >= t for k, now_ in _nums(page).items() for a, b, t in zip(was.get(k) or [], now_, tol))


RELATIVE = re.compile(r"\b(?:today|tonight|tomorrow)\b", re.I)


def _stale_day(h: dict, page: dict, at: datetime, now: datetime) -> bool:
    """"Tomorrow" written yesterday means another day."""
    z = ZoneInfo(page["spots"][0]["tz"])
    said = " ".join([h["judgement"]["headline"], *(x["text"] for x in h["judgement"]["points"])])
    return bool(RELATIVE.search(said)) and at.astimezone(z).date() != now.astimezone(z).date()


def worded(judgement: dict, page: dict) -> dict | None:
    """The judgement with this hour's figures beside its words (the warnings are already right above them); None when a figure it leans on is gone."""
    figs = {f["key"]: f for f in figures(page)}
    if any(k not in figs for x in judgement["points"] for k in x["keys"]):
        return None
    pts = [dict(x, figures=[figs[k]["short"] for k in x["keys"] if ":alert:" not in k]) for x in judgement["points"]]
    return dict(judgement, points=pts)


def _read_json(p: Path) -> dict:
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _held(root: Path) -> dict:
    return _read_json(root / HELD)


def judge(pid: str, page: dict, now: datetime, root: Path) -> dict:
    """The Editor's last words on this plan while they still fit the forecast; else code's."""
    h = _held(root).get(pid) or {}
    at = _t(h.get("at_utc"))
    if at and now - at <= timedelta(hours=float(settings()["hold_h"])) and h.get("basis") == basis(page) \
            and not _moved(h.get("nums") or {}, page) and not _stale_day(h, page, at, now):
        w = worded(h["judgement"], page)
        if w:
            return dict(w, written_utc=h["at_utc"])
    return dict(worded(code_judgement(page), page), written_utc=_z(now))


def keep(new: dict[str, dict], pages: dict[str, dict], now: datetime, root: Path) -> None:
    """Remember the Editor's words per plan with the forecast they were written on; words too old to use are let go."""
    old = {k: v for k, v in _held(root).items()
           if (t := _t(v.get("at_utc"))) and now - t <= timedelta(hours=float(settings()["hold_h"]))}
    old.update({pid: {"at_utc": _z(now), "basis": basis(pages[pid]), "nums": _nums(pages[pid]), "judgement": j} for pid, j in new.items()})
    p = root / HELD
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(old, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- cards

def card(pid: str, page: dict, now: datetime, version: str | None, writer: str) -> dict:
    return cards.validate_card({
        "card_id": f"trips/{pid}/page", "version": cards.CONTRACT_VERSION, "issued_utc": _z(now),
        "stale_after_utc": _z(now + timedelta(hours=float(settings()["page_stale_h"]))), "desk_version": version or cards.desk_version(),
        "writer": writer, "model_runs": [], "payload": page})


def _last_good(p: dict, spots: list[dict], reads: dict, now: datetime) -> None:
    """A read that failed this hour shows the last good one, with its time (`alerts_as_of`, `days_as_of`), while it still holds:
    a warning known an hour ago doesn't vanish because the service didn't answer. `missing` still names the failed read."""
    old = reads.get(p["id"]) or {}
    new, keep_h = {}, timedelta(hours=float(settings()["last_good_h"]))
    for i, s in enumerate(spots):
        for part, name in (("alerts", "alerts"), ("days", "forecast")):
            k = f"{i}:{part}"
            if name not in s["missing"]:
                new[k] = {"at_utc": _z(now), "lat": s["lat"], "lon": s["lon"], part: s[part], "through": s["through"], "forecast_utc": s["forecast_utc"]}
                continue
            was = old.get(k) or {}
            at = _t(was.get("at_utc"))
            if at and now - at <= keep_h and (was["lat"], was["lon"]) == (s["lat"], s["lon"]):
                new[k] = was
                if part == "alerts":
                    s["alerts"] = [a for a in was["alerts"] if (_t(a["ends_utc"]) or at + timedelta(hours=3)) > now]
                else:
                    today = now.astimezone(ZoneInfo(s["tz"])).date().isoformat()
                    s.update(days=[d for d in was["days"] if d["date"] >= today], through=was["through"], forecast_utc=was["forecast_utc"])
                s[f"{part}_as_of"] = was["at_utc"]
    reads[p["id"]] = new


def page_cards(now: datetime, root: Path | None = None, version: str | None = None, writer: str = "planpage", fetch=fetch,
               only: str | None = None) -> list[dict]:
    """One card per plan that isn't over. A plan whose every read failed gets none: the last page stands, with its time."""
    from bb import flightodds, plans
    root, out = root or config.ROOT, []
    if fetch is None:
        return out
    blend = flightodds.Blend(now) if fetch is LIVE else None              # one read of the Blend's files for every flight
    known = config.load("wants")["defaults"]
    reads = _read_json(root / READS)
    for p in plans.read_registry(root).values():
        end = _t(p.get("end"))
        if (only and p["id"] != only) or p.get("status") != "active" or end is None or end <= now or p.get("type") not in known:
            continue
        spots = fetch(p, now)
        _last_good(p, spots, reads, now)
        if not spots or all({"alerts", "forecast"} <= set(s["missing"]) for s in spots):
            continue
        page = {"plan_id": p["id"], "spots": spots}
        late = flightodds.for_plan(p, now, root=root, blend=blend) if blend else None
        if late:
            page["flight"] = late
        page["judgement"] = judge(p["id"], page, now, root)
        out.append(card(p["id"], page, now, version, writer))
    if not only:
        (root / READS).parent.mkdir(parents=True, exist_ok=True)
        (root / READS).write_text(json.dumps({c["payload"]["plan_id"]: reads[c["payload"]["plan_id"]] for c in out if c["payload"]["plan_id"] in reads},
                                             indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return out
