"""What a push says (step 4 Q2"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import config, pushofficial, render, skeleton, units

ET = "America/New_York"
STEPS = ("snow_depth_new", "precip_amount", "ice_accretion", "wind_gust")
SMALL = {0.5: "half an inch", 1.0: "an inch"}


def cfg() -> dict:
    return config.load("alerts")["push_words"]


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def place(name: str | None) -> str:
    """"""
    s = re.sub(r"\s*\([^)]*\)", "", name or "").strip()
    return re.sub(r",\s*[A-Z]{2}$", "", s)


def _amount(m: float) -> str:
    inches = round(units.from_si(m, "length", "inch"), 2)
    return SMALL.get(inches) or f"{inches:g} inches"


def phrase(ev: dict) -> str:
    """The event in a few words, from its variable and line; its own wording when code has no phrase for it."""
    th = ev.get("threshold") or {}
    v, var, cold = th.get("value"), ev.get("variable"), str(th.get("op", ">=")).startswith("<")
    if v is not None and var == "snow_depth_new":
        return "any snow" if v < 0.005 else f"{_amount(v)} or more of snow"
    if v is not None and var == "ice_accretion":
        return "freezing rain" if v < 0.001 else f"{_amount(v)} or more of ice"
    if v is not None and var == "precip_amount":
        if v < 0.001:
            return "rain or snow" if "snow" in (ev.get("wording") or "").lower() else "rain"
        return f"{_amount(v)} or more of rain"
    if v is not None and var == "wind_gust":
        return f"gusts of {units.render(v, 'speed', 0)} or more"
    if var == "thunderstorm":
        return "a thunderstorm"
    if v is not None and var == "air_temperature":
        deg = units.render(v, "temperature", 0)
        strict = str(th.get("op")) in ("<", ">")
        if cold:
            return f"a low below {deg}" if strict else f"a low of {deg} or colder"
        return f"a high above {deg}" if strict else f"a high of {deg} or hotter"
    return (ev.get("wording") or "the weather you asked about").rstrip(".")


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


def clock(utc: str, tz: str = ET) -> str:
    t = _parse(utc).astimezone(ZoneInfo(tz))
    return f"{t:%a} about {t.strftime('%I').lstrip('0')} {t.strftime('%p').lower()}"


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
         prefix: str = "", fallen: dict | None = None, official: list[dict] | None = ()) -> dict | None:
    """The call for one question's events"""
    # snow that is already down (JC-S3-26): the number stays the whole stay's, the action is about what is still ahead
    down = inch_down(fallen)
    left = [(e, fallen["ahead"][_snow_group(e)] if down and x is not None and _snow_group(e) else x) for e, x in events]
    a = skeleton.advice(left, plan_type)
    if a is None:
        return None
    if not a["act"] and (official is None or official):
        a = {**a, "do": "", "lead": max((i for i, (_, x) in enumerate(events) if x is not None), key=lambda i: (events[i][1], -i))}
    top = a["lead"]
    first = next((i for i, (e, x) in enumerate(events) if x is not None and _implied(e, events[top][0])
                  and events[top][0].get("variable") in STEPS
                  and e["threshold"]["value"] < events[top][0]["threshold"]["value"] - 1e-9), top)
    ev, p = events[first]
    w, tz = ev.get("window") or {}, (ev.get("window") or {}).get("tz") or ET
    name = place((ev.get("place") or {}).get("name"))
    said = chance(phrase(ev), p)
    if first != top:
        said += ", " + chance(re.sub(r" of (snow|rain|ice)$", "", phrase(events[top][0])), events[top][1])
    span = when(w["start_utc"], w["end_utc"], now, tz) if w.get("start_utc") and w.get("end_utc") else ""
    if down and span == "today" and _snow_group(ev):
        began = _parse(w["start_utc"]).astimezone(ZoneInfo(tz)).date()
        if began < now.astimezone(ZoneInfo(tz)).date():
            span = f"since {day(began)}"
    head = (f"{name}: {said}" if name else _cap(said)) + (f", {span}" if span and span != "today" else " today" if span else "")
    head += "."
    where = lambda i: place((events[i][0].get("place") or {}).get("name"))
    over = [i for i in a["over"] if i not in (first, top) and not _implied(events[i][0], ev)]
    twins = {i: j for n, i in enumerate(over) for j in (first, top, *over[:n]) if _same_ask(events[i][0], events[j][0])
             and render.pct_text(events[i][1]) == render.pct_text(events[j][1])}
    less = {i for i in over if any(_same_ask(events[i][0], events[j][0]) and events[i][1] < events[j][1]
                                   and render.pct_text(events[i][1]) != render.pct_text(events[j][1]) for j in (first, top, *over) if j != i)}
    others = {i: chance(phrase(events[i][0]), events[i][1]) + (f" at {where(i)}" if where(i) and where(i) != name else "")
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
    line = fit([prefix, head, pushofficial.sentence(official, name), do], [*also, moved(p, before, now, tz), begins] + [f"Also {o}." for o in others.values()])
    told = {first, top} | {i for i, o in others.items() if f"Also {o}." in line}
    said_at = sorted(told | {i for i, j in twins.items() if j in told})
    return {"line": line, "lead": first, "p": p, "do": a["do"], "act": a["act"], "said": said_at}


INCH_DOWN = "The models think an inch has already fallen."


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
