"""bb.enginerun makes the numbers before 6:15 am ET and saves them on the engine's own branch: for each place, one to four days ahead, a high, a low
(as its 10, 50 and 90% points), the chance of any rain from 12Z to 00Z, and of a quarter inch. This side only looks them up:

Every look-up can answer "no", with the reason: the file is late or missing, a source was missing or in odd units, the place wasn't among the
morning's, a newer Blend is as good by now, or its lead is gone. Then the simpler number stands: the plain Blend for rain, today's town
number for highs and lows. K-ville is never asked about.

    python -m bb.engine "42.36,-71.06"      what it says there now, switched on or not
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist
from zoneinfo import ZoneInfo

from bb import config, usmap

UTC = timezone.utc
Z = NormalDist().inv_cdf(0.9)
KINDS = ("rain", "heavy", "high", "low")
SWITCH = {"rain": "rain", "heavy": "heavy", "high": "temps", "low": "temps"}
_KEPT: dict = {}


def cfg() -> dict:
    return config.load("engine")


def on(what: str) -> bool:
    """what: "rain", "heavy" (a quarter inch) or "temps"."""
    return cfg()["switches"].get(what) is True


# ----- the morning's file -----------------------------------------------------------------------------------------------------
def newest(now: datetime, store=None) -> tuple[dict | None, str | None]:
    """(the newest morning's file made by `now`, why not). Fetched once in `keep_s`; a failure is remembered as long, so it is never asked for over and over."""
    k = _KEPT.get("file")
    if store is None and k and time.monotonic() - k[0] < float(cfg()["keep_s"]):
        return _young(k[1], now, k[2])
    doc, why = None, None
    try:
        from bb.enginestore import Store, aside
        s = store or Store(aside("read"))
        t = s.tip()
        files = sorted(n for n in (s.names("days/", t) if t else []) if n <= f"days/{now.astimezone(UTC):%Y%m%d}.json")
        doc = json.loads(s.read(files[-1:], t)[files[-1]]) if files else None
        why = None if doc else "no morning saved yet"
    except Exception as e:  # noqa: BLE001 - the simpler number stands
        why = f"its file couldn't be read ({type(e).__name__})"
    if store is None:
        _KEPT["file"] = (time.monotonic(), doc, why)
    return _young(doc, now, why)


def _young(doc: dict | None, now: datetime, why: str | None) -> tuple[dict | None, str | None]:
    if doc is not None and _t(doc["made"]) > now:
        return None, "its newest file was made later than this"
    return doc, why


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _km(a: float, b: float, c: float, d: float) -> float:
    from bb.anyplace import km
    return km(a, b, c, d)


def look(kind: str, lat: float, lon: float, day: date, now: datetime, doc: dict | None = None) -> tuple[object, str | None]:
    """(the number for one place and date, None) or (None, why not). `day`: the date of the afternoon or of the night's morning. Kelvin and shares."""
    from bb import townlive
    if townlive.kville(lat, lon):
        return None, "K-ville has its own number"
    if usmap.state(lat, lon) is None:
        return None, "outside the lower 48"
    if doc is None:
        doc, why = newest(now)
        if doc is None:
            return None, why
    if kind in (doc.get("retired") or {}):
        return None, "its lead over the Blend is gone"
    d0 = date.fromisoformat(doc["day"])
    ahead = (day - d0).days
    if ahead not in cfg()["leads"]:
        return None, "it speaks for one to four days ahead"
    until = (cfg()["until_h"].get("rain" if kind == "heavy" else kind) or {}).get(ahead)
    if until is None or now >= datetime(d0.year, d0.month, d0.day, tzinfo=UTC) + timedelta(hours=float(until)):
        return None, "a newer Blend is as good by now" if until is not None else "not tested that far ahead"
    p = min(doc["places"], key=lambda p: _km(lat, lon, p["lat"], p["lon"]), default=None)
    if p is None or _km(lat, lon, p["lat"], p["lon"]) > float(cfg()["match_km"]):
        return None, "this place wasn't among the morning's"
    v = (p["days"].get(str(ahead)) or {}).get(kind)
    return (v, None) if v is not None else (None, ((p.get("why") or {}).get(str(ahead)) or {}).get(kind) or "no number that morning")


# ----- where the desk asks ----------------------------------------------------------------------------------------------------
def temp(kind: str, lat: float, lon: float, day: date, now: datetime) -> tuple[tuple[float, float] | None, str | None]:
    """The low of the night that ends on `day` ("min") or that day's high ("max"), as (middle, spread) in kelvin. (None, None) while switched off.
    Today's high comes from the same-day numbers (bb.sameday), which have a switch of their own."""
    from bb import sameday
    v, why = sameday.high(lat, lon, day, now) if kind == "max" else (None, None)
    if v is None and on("temps"):               # as `periods` does: from 1 to 3 am ET the new day has no same-day number yet, and the engine still speaks
        v, late = look({"min": "low", "max": "high"}[kind], lat, lon, day, now)
        why = why or late
    return (None, why) if v is None else ((v[1], max((v[2] - v[0]) / (2 * Z), 0.3)), None)


def rain_day(ev) -> tuple[str, date] | None:
    """(which of the two rain numbers, the date) when a question's window is that date's 12Z to 00Z and its line is one of the two."""
    if ev.kind != "precip_total" or ev.op not in (">=", ">"):
        return None
    kind = next((k for k, inch in cfg()["rain_in"].items() if abs(ev.threshold - inch * 0.0254) < 2e-5), None)
    a, slack = ev.start.astimezone(UTC), timedelta(hours=float(cfg()["window_slack_h"]))
    for d in (a.date(), a.date() + timedelta(days=1)):
        s = datetime(d.year, d.month, d.day, 12, tzinfo=UTC)
        if kind and abs(ev.start - s) <= slack and abs(ev.end - s - timedelta(hours=12)) <= slack:
            return kind, d
    return None


def ahead(day: date, now: datetime, doc: dict | None = None) -> int:
    """Days ahead of the morning in force: the engine's day turns at 6 am in New York, or when its new file is in."""
    d0 = (now.astimezone(ZoneInfo(cfg()["display_tz"])) - timedelta(hours=float(cfg()["morning_h"]))).date()
    return (day - max(d0, date.fromisoformat(doc["day"]) if doc else d0)).days


def rain(ev, now: datetime) -> dict | None:
    """What the pull keeps for a rain question: {"p", "day"}, or {"p": None, "why"} when the plain Blend is to stand in. None: not its question,
    switched off, or a day it was never tested for (past its days ahead; for today bb.sameday is asked), where today's rule stands."""
    from bb import sameday
    if got := sameday.rain(ev, now):
        return got
    if not (on("rain") or on("heavy")):
        return None
    from bb import townlive
    k = rain_day(ev)
    if k is None or not on(SWITCH[k[0]]) or townlive.kville(ev.lat, ev.lon) or usmap.state(ev.lat, ev.lon) is None:
        return None
    doc, why = newest(now)
    if ahead(k[1], now, doc) not in cfg()["leads"]:
        return None
    p, why = look(k[0], ev.lat, ev.lon, k[1], now, doc) if doc else (None, why)
    return {"p": p, "day": k[1].isoformat()} | ({"why": why} if why else {})


def quick(ev, now: datetime) -> dict | None:
    """The chance for a quick take, as the full briefing would start from: {"p", "day", "made"}, or {"p": None, "why"}. For a high or low only where
    the briefing would use the town curve, over one night or afternoon. None: not its question, or switched off."""
    from bb import sameday
    if ev.kind == "precip_total":
        out = rain(ev, now)
    elif ev.kind in ("temp_min", "temp_max") and (on("temps") or ev.kind == "temp_max" and sameday.on("high")):
        from bb import townlive
        ds = townlive.dates(ev) if townlive.wanted(ev) is None else []
        if len(ds) != 1:
            return None
        (s, e), slack = townlive._span(ev.kind[5:], ds[0], townlive._west(ev)), townlive.SPARE
        if ev.start < s - slack or ev.end > e + slack:              # hours the numbers weren't tested for
            return None
        v, why = temp(ev.kind[5:], ev.lat, ev.lon, ds[0], now)
        if v is None:
            return {"p": None, "day": ds[0].isoformat(), "why": why} if why else None
        low = NormalDist(*v).cdf(townlive._line(ev))
        out = {"p": round(low if ev.op in ("<", "<=") else 1 - low, 4), "day": ds[0].isoformat()}
    else:
        return None
    if not out or out["p"] is None:
        return out
    ours = "hours" in out
    if ev.kind == "temp_max" and sameday.on("high"):
        ours = sameday.high(ev.lat, ev.lon, date.fromisoformat(out["day"]), now)[0] is not None
    doc = (sameday if ours else sys.modules[__name__]).newest(now)[0]
    return out | {"made": doc["made"]} if doc else out


HIGH, LOW = re.compile(r"(\b[Hh]igh (?:near|around) )-?\d+"), re.compile(r"(\b[Ll]ow (?:near|around) )-?\d+")
CHANCE = re.compile(r"((?:Chance of precipitation is ))\d+(%)")
FALLS = re.compile(r"\b(?:rising|falling) to around|\bsteady\b|\btemperatures? (?:rising|falling)", re.I)


WET = re.compile(r"\b(?:rain|showers?|drizzle|sprinkles?|precipitation|rainfall)\b", re.I)
RISKY = re.compile(r"\b(?:snow\w*|flurr\w+|blizzard|sleet|ice|icy|freezing|wintry|thunder\w*|t-?storms?)\b", re.I)
SKY = re.compile(r"\b(?:(?:mostly|partly|becoming|gradually becoming) )?(?:sunny|cloudy|clear)\b", re.I)
KEPT = re.compile(r"\b(?:high|low) (?:near|around) -?\d+", re.I)
SAYS = ("", "slight chance of {}", "chance of {}", "{} likely", "{}")


def step(p: float) -> int:
    """Which of the Weather Service's own words a chance takes: none, slight chance, chance, likely, or the plain word."""
    return sum(round(p, 2) >= s for s in cfg()["day_list"]["steps"])


def reword(short: str | None, detailed: str, p: float, high_k: float | None) -> tuple[str, str]:
    """A day's words where its rain sentence belongs to another number: that sentence written from `p`, the rest kept, and no amount."""
    c, f = cfg()["day_list"], 99 if high_k is None else round((high_k - 273.15) * 1.8 + 32)
    said, sky = SAYS[step(p)].format("snow" if f <= c["snow_f"] else "rain or snow" if f <= c["snow_too_f"] else "rain"), SKY.search(short or "") or SKY.search(detailed)
    keep, lost = [], []
    for s in re.split(r"(?<=\.)\s+", detailed.strip()):
        (lost if WET.search(s) else keep).append(s)
    if (t := KEPT.search(" ".join(lost))) and not KEPT.search(" ".join(keep)):          # "Rain, with a high near 26."
        keep.insert(0, f"{t[0][0].upper()}{t[0][1:]}.")
    first = [f"{'A ' if 'chance' in said else ''}{said}.".capitalize()] if said else []
    words = ", ".join(x for x in (said.replace("chance of", "chance").title().replace(" Or ", " or "), sky[0].title() if sky else "") if x) or "Mostly Dry"
    return words, " ".join([*first, *(s for s in keep if s), f"Chance of precipitation is {round(100 * p)}%."])


BEFORE = re.compile(r"\b(?:before|until|and) (\d{1,2})\s?am\b", re.I)


SAY = 0.15               # a chance under this isn't added to words that name no rain


def between(a: datetime, b: datetime, zone) -> str:
    """"from 1 pm to 7 pm", there."""
    clock = lambda t: f"{(t.hour - 1) % 12 + 1} {'am' if t.hour < 12 else 'pm'}"        # noqa: E731
    return f"from {clock(a.astimezone(zone))} to {clock(b.astimezone(zone))}"


def early(text: str, p: float, day: date, zone) -> str:
    """The Weather Service's words, where the rain or snow they name is over before the engine's hours begin: its chance then says which hours it is for, or a
    "slight chance of rain before 7am" stands beside a number that has nothing to do with it."""
    a = datetime(day.year, day.month, day.day, 12, tzinfo=UTC).astimezone(zone)
    if not any((WET.search(s) or RISKY.search(s)) and (m := BEFORE.search(s)) and int(m[1]) <= a.hour for s in re.split(r"(?<=\.)\s+", text)):
        return text
    hours = between(a, a + timedelta(hours=12), zone)
    if CHANCE.search(text):
        return CHANCE.sub(lambda m: f"{m[0]} {hours}", text)
    return f"{text.rstrip()} Chance of precipitation is {round(100 * p)}% {hours}."          # its words often leave a small chance out


def same_hours(day: date, zone) -> bool:
    """Whether the engine's rain hours, 12Z to 00Z, are close enough to that date's daytime there to stand for it."""
    c, s = cfg()["day_list"], datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    a, b = (datetime(day.year, day.month, day.day, h, tzinfo=zone) for h in c["hours"])
    return (min(b, s + timedelta(hours=12)) - max(a, s)).total_seconds() / 3600 >= float(c["least_h"])


def periods(rows: list[dict], lat: float, lon: float, now: datetime) -> list[dict]:
    """The Weather Service's day and night periods (bb.nwsapi.parse_forecast) with the engine's numbers where it has them: `temperature_k`, `pop`
    by day, and the same numbers inside its sentences, so that the two never disagree. Where its chance of rain is more than one step of wording from
    the Weather Service's, the rain sentence is its own too, unless that day's words name snow, ice or thunder: then the Weather Service's chance and words
    both stay, because the engine knows none of those. A period it changed carries `engine`: what it changed. Today's own come from bb.sameday, by its
    own switches; its chance always says which hours are left."""
    from bb import sameday
    if not (on("rain") or on("temps") or sameday.on("rain") or sameday.on("high")) or not rows:
        return rows
    from bb import units
    tz, out = ZoneInfo(cfg()["display_tz"]), []
    for x in rows:
        try:
            a, b = _t(x["start"]), _t(x["end"])
        except (KeyError, TypeError, ValueError, AttributeError):
            out.append(x)
            continue
        zone = a.tzinfo if a.utcoffset() else tz
        day, y, text, did = (a if x["daytime"] else b).astimezone(zone).date(), dict(x), x.get("detailed") or "", []
        if (on("temps") or sameday.on("high")) and x.get("temperature_k") is not None and not FALLS.search(text):       # a day whose warmest hour is at midnight reads otherwise: left alone
            v = sameday.high(lat, lon, day, now)[0] if x["daytime"] else None
            if v is None and on("temps"):
                v, _ = look("high" if x["daytime"] else "low", lat, lon, day, now)
            if v is not None:
                y["temperature_k"] = v[1]
                text = (HIGH if x["daytime"] else LOW).sub(lambda m, f=round(units.from_si(v[1], "temperature", "degF")): m[1] + str(f), text)
                did.append("temperature_k")
        if (on("rain") or sameday.on("rain")) and x["daytime"] and same_hours(day, zone):
            v, left = sameday.rest_of(lat, lon, day, now)
            if v is None and on("rain"):
                v, _ = look("rain", lat, lon, day, now)
            far = v is not None and abs(step(v) - step(x.get("pop") or 0)) > 1
            if v is not None and far and not RISKY.search(f"{x.get('short') or ''} {text}"):
                y["pop"] = v
                y["short"], text = reword(x.get("short"), text, v, y.get("temperature_k"))
                text = CHANCE.sub(lambda m, h=between(*left, zone): f"{m[0]} {h}", text) if left else text
                did += ["pop", "words"]
            elif v is not None and not far:
                y["pop"] = v
                text = CHANCE.sub(lambda m, p=round(100 * v): f"{m[1]}{p}{m[2]}", text)
                if left:
                    said = f"Chance of precipitation is {round(100 * v)}% {between(*left, zone)}"
                    text = CHANCE.sub(lambda m, w=said: w, text) if CHANCE.search(text) else f"{text.rstrip()} {said}." if v >= SAY or WET.search(text) else text
                else:
                    text = early(text, v, day, zone)
                did.append("pop")
        if did:
            y |= {"engine": did} | ({"detailed": text} if x.get("detailed") else {})
        out.append(y)
    return out


def main(argv: list[str] | None = None) -> int:
    lat, lon = (float(v) for v in (argv or sys.argv[1:])[0].split(","))
    now = datetime.now(UTC)
    doc, why = newest(now)
    print(f"Switches: {cfg()['switches']}. " + (why or f"Morning of {doc['day']}, made {doc['made']}."))
    for n in cfg()["leads"] if doc else ():
        d = date.fromisoformat(doc["day"]) + timedelta(days=n)
        for k in KINDS:
            v, why = look(k, lat, lon, d, now, doc)
            print(f"{d} {k:5}", why or (f"{100 * v:.0f}%" if k in ("rain", "heavy") else " / ".join(f"{(q - 273.15) * 1.8 + 32:.0f}" for q in v) + " °F"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
