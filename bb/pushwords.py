"""What a push says (step 4 Q2"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config, pushofficial, render, skeleton, units

ET = "America/New_York"
STEPS = ("snow_depth_new", "precip_amount", "ice_accretion", "wind_gust")
phrase = render.phrase            # the event in a few words (bb.render, so a briefing says it the same way)


def cfg() -> dict:
    return config.load("alerts")["push_words"]


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def place(name: str | None) -> str:
    """"""
    s = re.sub(r"\s*\([^)]*\)", "", name or "").strip()
    return re.sub(r",\s*[A-Z]{2}$", "", s)


def chance(what: str, p: float) -> str:
    """'an inch or more of snow likely (55%)', 'almost no chance of rain (2%)'."""
    d = render.display_pct(p)
    w = render.word(d)
    return f"{w} of {what} ({d}%)" if w in ("almost no chance", "roughly even odds") else f"{what} {w} ({d}%)"


def day(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def when(start_utc: str, end_utc: str, now: datetime, tz: str = ET) -> str:
    """The window in days"""
    z = ZoneInfo(tz)
    s, e = _parse(start_utc).astimezone(z), (_parse(end_utc) - timedelta(minutes=1)).astimezone(z)
    if e.hour < 7 and e.date() > s.date():        # a window ending in the small hours belongs to the day before
        e -= timedelta(hours=7)
    today = now.astimezone(z).date()
    if e.date() <= today:
        return "today"
    if s <= now + timedelta(hours=1):
        return f"by {day(e.date())}"
    if s.date() == e.date():
        return day(s.date())
    return f"{s:%a} {s.day} to {day(e.date())}" if s.month == e.month else f"{day(s.date())} to {day(e.date())}"


def part_of_today(start_utc: str, end_utc: str, now: datetime, tz: str = ET) -> str | None:
    """'this evening' for a question about a few hours of today"""
    z = ZoneInfo(tz)
    s, e = _parse(start_utc).astimezone(z), (_parse(end_utc) - timedelta(minutes=1)).astimezone(z)
    if s.date() != now.astimezone(z).date() or _parse(end_utc) - _parse(start_utc) > timedelta(hours=PART_H):
        return None
    if s.hour >= 17:
        return "this evening" if e.date() == s.date() else "tonight"
    if e.date() != s.date():
        return None
    parts = [w for w, a, b in (("morning", 0, 12), ("afternoon", 12, 17), ("evening", 17, 24)) if s.hour < b and e.hour >= a]
    return "this " + " and ".join(parts) if len(parts) < 3 else None


PART_H = 9           # a longer question than this is about the day


def clock(utc: str, tz: str = ET) -> str:
    t = _parse(utc).astimezone(ZoneInfo(tz))
    return f"{t:%a} about {t.strftime('%I').lstrip('0')} {t.strftime('%p').lower()}"


def hours_of(start_utc: str, end_utc: str, now: datetime, tz: str = ET) -> str:
    """'1 am to 7 am Wed', '7 pm Tue to 7 am Wed', '1 pm to 7 pm today'."""
    z = ZoneInfo(tz)
    a, b = _parse(start_utc).astimezone(z), _parse(end_utc).astimezone(z)
    h = lambda t: f"{t.strftime('%I').lstrip('0')} {t.strftime('%p').lower()}"  # noqa: E731
    d = lambda t: "today" if t.date() == now.astimezone(z).date() else f"{t:%a}"  # noqa: E731
    return f"{h(a)} to {h(b)} {d(a)}" if (b - timedelta(minutes=1)).date() == a.date() else f"{h(a)} {d(a)} to {h(b)} {d(b)}"


def fit(must: list[str], extra: list[str], cap: int | None = None) -> str:
    """The sentences that must be said, then as many extras as fit, in order of worth."""
    cap = cap or int(cfg()["max_chars"])
    out = " ".join(x for x in must if x)
    for x in extra:
        if x and len(out) + 1 + len(x) <= cap:
            out += " " + x
    return out


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def moved(p: float, before: dict | None, now: datetime, tz: str = ET) -> str | None:
    """'It was 55% yesterday.' when the last push on the same question said a number at least `changed_points` away."""
    if not before or before.get("p") is None:
        return None
    pts = float(config.load("tripwires")["watch"]["push"]["changed_points"])
    if abs(p - before["p"]) * 100 < pts - 1e-9:
        return None
    return f"It was {render.pct_text(before['p'])} {ago(before['at_utc'], now, tz)}."


def ago(at_utc: str, now: datetime, tz: str = ET) -> str:
    z = ZoneInfo(tz)
    d, today = _parse(at_utc).astimezone(z), now.astimezone(z).date()
    if d.date() == today:
        return "this morning" if d.hour < 12 else "earlier today"
    return "yesterday" if d.date() == today - timedelta(days=1) else f"on {d:%a}"


def _same_ask(a: dict, b: dict) -> bool:
    """The same weather at the same place in windows that overlap: to a reader, one question."""
    wa, wb = a.get("window") or {}, b.get("window") or {}
    if not all(w.get(k) for w in (wa, wb) for k in ("start_utc", "end_utc")):
        return False
    names = [place((e.get("place") or {}).get("name")) for e in (a, b)]
    return phrase(a) == phrase(b) and names[0] == names[1] and bool(names[0]) \
        and _parse(wa["start_utc"]) < _parse(wb["end_utc"]) and _parse(wb["start_utc"]) < _parse(wa["end_utc"])


def call(events: list[tuple[dict, float | None]], now: datetime, plan_type: str | None = None,
         starts_utc: str | None = None, before: dict | None = None, also: list[str] = (),
         prefix: str = "", fallen: dict | None = None, official: list[dict] | None = (), there: bool = False,
         briefed: bool | str = False, likeliest: dict[int, date] | None = None,
         wettest: dict | None = None) -> dict | None:
    """The call for one question's events"""
    # snow that is already down (JC-S3-26): the number stays the whole stay's, the action is about what is still ahead
    pointer = briefed if isinstance(briefed, str) else IN_BRIEFING
    down = inch_down(fallen)
    left = [(e, fallen["ahead"][_snow_group(e)] if down and x is not None and _snow_group(e) else x) for e, x in events]
    a = skeleton.advice(left, plan_type)
    if a is None:
        return None
    if not a["act"] and (official is None or official):
        a = {**a, "do": "", "lead": max((i for i, (_, x) in enumerate(events) if x is not None), key=lambda i: (events[i][1], -i))}
    if _any_rain(events[a["lead"]][0]):
        his = [i for i, (e, x) in enumerate(events) if e.get("asked") and x is not None]
        worse = [i for i in his if events[i][0].get("alone")][:1] if his else sorted((i for i, (e, x) in enumerate(events) if x is not None and not _any_rain(e) and skeleton.event_class(e)
                                   and not unlikely(x)), key=lambda i: (-events[i][1], i))[:1]
        if worse:
            own = skeleton.advice([left[worse[0]]], plan_type) or {}
            a = {**a, "lead": worse[0], "over": [i for i in a["over"] if i != a["lead"]]} | ({"do": own["do"]} if own.get("act") else {"do": pointer, "act": False} if briefed else {"act": False})
    if briefed and (not a["act"] or _any_rain(events[a["lead"]][0])) and a["do"]:      # an umbrella is never the briefing's advice
        a = {**a, "do": pointer, "act": False}
    top = a["lead"]
    if there and a["do"].startswith("Pack "):
        a = {**a, "do": skeleton.advice([left[top]], None)["do"]}
    first = next((i for i, (e, x) in enumerate(events) if x is not None and _implied(e, events[top][0])
                  and events[top][0].get("variable") in STEPS
                  and e["threshold"]["value"] < events[top][0]["threshold"]["value"] - 1e-9), top)
    first = next((i for i, (e, x) in enumerate(events) if e.get("asked") and x is not None), first)
    ev, p = events[first]
    w, tz = ev.get("window") or {}, (ev.get("window") or {}).get("tz") or ET
    name = place((ev.get("place") or {}).get("name"))
    def days(e: dict) -> str:
        x = e.get("window") or {}
        if not (x.get("start_utc") and x.get("end_utc")):
            return ""
        z = x.get("tz") or ET
        return part_of_today(x["start_utc"], x["end_utc"], now, z) or when(x["start_utc"], x["end_utc"], now, z)
    span = days(ev)
    if (peak := (likeliest or {}).get(first)) and day(peak) not in span and span not in ("", "today"):
        span += f", most likely {'today' if peak == now.astimezone(ZoneInfo(tz)).date() else day(peak) if peak - now.astimezone(ZoneInfo(tz)).date() > timedelta(days=6) else f'{peak:%a}'}"
    hours = wettest if wettest and first == top and _any_rain(ev) and span else None
    if hours:
        span += f", most likely {hours_of(hours['start_utc'], hours['end_utc'], now, tz)}"
    apart = first != top and days(events[top][0]) not in ("", span)
    said = chance(phrase(ev), p)
    if first != top:
        both = phrase(events[top][0])
        said += (f" {span}" if apart and span else "") + ", " + chance(re.sub(r" of (snow|rain|ice)$", "", both) if events[top][0].get("variable") == ev.get("variable") else both, events[top][1])
    if down and span == "today" and _snow_group(ev):
        began = _parse(w["start_utc"]).astimezone(ZoneInfo(tz)).date()
        if began < now.astimezone(ZoneInfo(tz)).date():
            span = f"since {day(began)}"
    head = (f"{name}: {said}" if name else _cap(said)) + (f" {span}" if span.startswith(("today", "this ", "tonight")) else f", {span}" if span else "")
    if apart:
        head = (f"{name}: {said}" if name else _cap(said)) + f" {days(events[top][0])}"
    head += ". It looks light." if hours and hours.get("light") else "."
    where = lambda i: place((events[i][0].get("place") or {}).get("name"))
    over = [i for i in a["over"] if i not in (first, top) and not _implied(events[i][0], ev)]
    twins = {i: j for n, i in enumerate(over) for j in (first, top, *over[:n]) if _same_ask(events[i][0], events[j][0])
             and render.pct_text(events[i][1]) == render.pct_text(events[j][1])}
    less = {i for i in over if any(_same_ask(events[i][0], events[j][0]) and events[i][1] < events[j][1]
                                   and render.pct_text(events[i][1]) != render.pct_text(events[j][1]) for j in (first, top, *over) if j != i)}
    others = {i: chance(phrase(events[i][0]), events[i][1]) + (f" at {where(i)}" if where(i) and where(i) != name else "")
              + (f", {days(events[i][0])}" if days(events[i][0]) not in ("", days(ev)) else "")
              for i in over if i not in twins and i not in less}
    begins = None
    if starts_utc and _parse(starts_utc) > now and p >= 0.5:
        begins = f"Likely starting {clock(starts_utc, tz)}."
    do = a["do"]
    if down and _snow_group(ev) == "snow":          # the share counts an inch, not the 4 inch line
        head += f" {INCH_DOWN}"
        if not a["act"]:
            a, do = {**a, "do": ""}, ""
        before = None
    if a["act"] and left[top][1] < 0.5:
        do = f"That's past the level you set, so {do[:1].lower() + do[1:]}"
    room = int(cfg()["max_chars"]) - sum(len(x) + 1 for x in (prefix, head, do) if x)
    line = fit([prefix, head, pushofficial.fitted(official, name, room), do], [*also, moved(p, before, now, tz), begins] + [f"Also {o}." for o in others.values()])
    told = {first, top} | {i for i, o in others.items() if f"Also {o}." in line}
    said_at = sorted(told | {i for i, j in twins.items() if j in told})
    return {"line": line, "lead": first, "p": p, "do": a["do"], "act": a["act"], "said": said_at}


def _any_rain(ev: dict) -> bool:
    th = ev.get("threshold") or {}
    return ev.get("variable") == "precip_amount" and th.get("value") is not None and th["value"] < 0.001


def unlikely(p: float) -> bool:
    """"""
    return render.word(render.display_pct(p)) in ("almost no chance", "very unlikely", "unlikely")


FLIGHT = re.compile(r"^(?=.*\b(?:flight|plane)\b)(?=.*\b(?:delay|cancel))", re.I | re.S)


def his_question(ev: dict) -> dict | None:
    """An event no model counts, answered by the forecasters' own odds, as the event that leads a push. A delayed or cancelled flight gets
    plain words, without the flight or its time; None for any other, whose own words may not suit a lock screen."""
    if not FLIGHT.search(ev.get("wording") or ""):
        return None
    return {**ev, "asked": True, "alone": True, "wording": "a weather delay or cancellation"}


IN_BRIEFING = "What to do is in the briefing."
# ...but what to look out for can be named, in code's own words, from the label each piece of advice carries there
LOOK_OUT = ((r"\b(?:ice|icy|slick|refreez\w*)\b", "icy spots"), (r"\bflood\w*", "flooded roads"), (r"\bsnow\w*", "snowy roads"), (r"\b(?:wind\w*|gusts?)\b", "strong wind"),
            (r"\bfog\w*", "fog"), (r"\b(?:thunder\w*|lightning)\b", "thunderstorms"), (r"\bpower\b", "power cuts"), (r"\bheat\b", "heat"))


def watch_for(labels: list[str]) -> str | None:
    """'Watch for icy spots and flooded roads; what to do is in the briefing.' from the briefing's own labels ("Ice:", "Flooding:")."""
    got = list(dict.fromkeys(say for x in labels for rx, say in LOOK_OUT if re.search(rx, x, re.I)))[:3]
    return f"Watch for {', '.join(got[:-1]) + ' and ' + got[-1] if len(got) > 1 else got[0]}; what to do is in the briefing." if got else None

INCH_DOWN = "The models think an inch has already fallen."


_HOUR = r"\d{1,2}(?::\d\d)?\s*(?:am|pm)(?:\s+ET)?"
_LEG = r"(?:take-?off|departure|flight|landing|arrival|drive|trip|train)"
OWN_HOUR = (re.compile(rf"(\b(?:your|the)\s+){_HOUR}\s+(?={_LEG}\b)", re.I), re.compile(rf"(\b{_LEG})\s+(?:at|around)\s+(?:about\s+)?{_HOUR}", re.I))
# What still can't go on a lock screen or doubles the chance: a clock time, a flight's number, a percentage
NOT_ON_LOCK = re.compile(r"\d\s*(?:am|pm|a\.m|p\.m)\b|\d:\d\d|\b(?:noon|midnight|o'clock)\b|\d{3}|\bflight\s+\w*\d|%", re.I)
PLAIN_NAMES = set("Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August September "
                  "October November December Christmas I".split())


def lock_safe(sentence: str, places: list[str]) -> str | None:
    """A briefing's sentence about a plan as a lock screen may show it"""
    s = OWN_HOUR[1].sub(r"\1", OWN_HOUR[0].sub(r"\1", sentence or ""))
    known = PLAIN_NAMES | set(re.findall(r"[A-Z][a-z]+", " ".join(x for x in places if x)))
    names = re.findall(r"(?<![.!?:] )(?<!^)\b[A-Z]\w*", s) + [w for w in re.findall(r"^[A-Z]\w*(?='s\b)", s)]
    return None if not s or s.endswith("…") or NOT_ON_LOCK.search(s) or any(n not in known for n in names) else s


def nothing_rough(c: dict, events: list[tuple[dict, float | None]]) -> bool:
    """"""
    return not c["act"] and not any(e.get("asked") for e, _ in events) \
        and all(p is None or render.word(render.display_pct(p)) in ("almost no chance", "very unlikely") for _, p in events)


def quiet(c: dict, events: list[tuple[dict, float | None]], opening: str | None, places: list[str], now: datetime) -> dict:
    """The call for a plan with nothing rough in it"""
    said = lock_safe(opening, places)
    if not said or not nothing_rough(c, events):
        return c
    i = max((i for i, (_, p) in enumerate(events) if p is not None), key=lambda i: (render.display_pct(events[i][1]), i == c["lead"], -i))
    ev, p = events[i]
    w, name = ev.get("window") or {}, place((ev.get("place") or {}).get("name"))
    z = ZoneInfo(w.get("tz") or ET)
    far = bool(w.get("start_utc") and w.get("end_utc")) and _parse(w["start_utc"]).astimezone(z).date() - now.astimezone(z).date() > timedelta(days=6)
    tag = [name] if name and name.split()[0] not in said else []
    tag += [when(w["start_utc"], w["end_utc"], now, z.key)] if far else []         # "Tuesday" alone is the coming one
    odds = _cap(chance(phrase(ev), p)) + "."
    line = fit([f"{', '.join(tag)}: {said}" if tag else said, c["do"]], [odds])
    return c if len(line) > int(cfg()["max_chars"]) else c | {"line": line, "lead": i, "p": p, "said": [i] if line.endswith(odds) else []}


def inch_down(fallen: dict | None) -> bool:
    """Enough members (dots.inch_pooled `fallen`) already have their inch to say so."""
    least = float(config.load("tripwires")["watch"]["push"]["fallen_min_p"])
    return (fallen or {}).get("fallen", 0.0) >= least - 1e-9


def _snow_group(ev: dict) -> str | None:
    """snow (1 in) or snow_major (4 in): the lines dots.inch_pooled counts; None for anything else."""
    from bb import planpush
    if ev.get("variable") != planpush.SNOW:
        return None
    return next((g for g in ("snow", "snow_major") if abs(ev["threshold"]["value"] - planpush.group_line(g)) < 1e-6), None)


def _implied(ev: dict, lead: dict) -> bool:
    """The same variable at a lower line says less than the lead already does."""
    return ev.get("variable") == lead.get("variable") and (ev.get("place") or {}).get("name") == \
        (lead.get("place") or {}).get("name")


def first_sentence(text: str, cap: int | None = None) -> str:
    """The opening sentence of a published briefing (words-only ones have no number to build a line from)."""
    cap = cap or int(cfg()["max_chars"])
    t = re.sub(r"[*_`#]+", "", re.sub(r"\s+", " ", text or "")).strip()
    s = re.split(r"(?<=[.!?])\s+(?=[A-Z])", t, maxsplit=1)[0]
    return s if len(s) <= cap else s[:cap - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def utc_text(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
