"""The words of a minute alert. Fixed templates; every number and time comes from code. A title and one or two sentences."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

MI_KM = 1.609344
MODEL = "Radar can't tell {kind} apart; that part is NOAA's short-range model."


def clock(t: dt.datetime, tz: str, half: bool = True) -> str:
    x = t.astimezone(ZoneInfo(tz))
    s = f"{x.hour % 12 or 12}:{x:%M}"
    return s + (" am" if x.hour < 12 else " pm") if half else s


def span(a: dt.datetime, b: dt.datetime, tz: str) -> str:
    """'4:05 and 4:25 pm', '11:50 am and 12:10 pm'."""
    same = (a.astimezone(ZoneInfo(tz)).hour < 12) == (b.astimezone(ZoneInfo(tz)).hour < 12)
    return f"{clock(a, tz, not same)} and {clock(b, tz)}"


def rounded(t: dt.datetime, step: int, up: bool) -> dt.datetime:
    s = step * 60
    n = t.timestamp()
    return dt.datetime.fromtimestamp((-(-n // s) if up else n // s) * s, dt.timezone.utc)


def pct(p: float) -> str:
    return f"{min(95, max(5, round(p * 20) * 5))}%"


def level(rate: float, kind: str, levels: dict) -> str:
    lv = levels["snow" if kind == "snow" else "rain"]
    return "heavy" if rate >= lv["heavy"] else "moderate" if rate >= lv["moderate"] else "light"


def start(kind: str, place: str, tz: str, now: dt.datetime, lo: dt.datetime, hi: dt.datetime, p: float, first: str,
          later: tuple[str, dt.datetime] | None, step: int, model: bool = False) -> tuple[str, str]:
    a, b = rounded(lo, step, False), rounded(hi, step, True)
    when = f"by {clock(b, tz)}" if (a - now).total_seconds() < 5 * 60 else f"between {span(a, b, tz)}"
    s = f"{pct(p)} chance by {clock(now + dt.timedelta(hours=1), tz)}, most likely starting {when}. {first.capitalize()} at first"
    if later:
        s += f", {later[0]} by {clock(rounded(later[1], step, True), tz)}"
    return f"{kind.capitalize()} soon: {place}", s + "." + (f" {MODEL.format(kind=kind)}" if model else "")


def stop(kind: str, place: str, tz: str, now: dt.datetime, lo: dt.datetime, hi: dt.datetime, p: float, dry_until: dt.datetime | None,
         step: int) -> tuple[str, str]:
    a, b = rounded(lo, step, False), rounded(hi, step, True)
    s = f"{pct(p)} chance it ends by {clock(now + dt.timedelta(minutes=30), tz)}, most likely between {span(a, b, tz)}."
    if dry_until:
        s += f" Then likely dry until at least {clock(rounded(dry_until, 15, False), tz)}."
    return f"{kind.capitalize()} ending: {place}", s


def turning(kind: str, place: str, tz: str, at: dt.datetime, model: bool = False) -> tuple[str, str]:
    said = f"As of {clock(at, tz)}. {MODEL.format(kind=kind)}" if model else f"Radar showed {kind} there at {clock(at, tz)}."
    return f"Turning to {kind}: {place}", said


def lightning(place: str, tz: str, km: float, toward: str, at: dt.datetime, chance: float | None) -> tuple[str, str]:
    mi = max(1, round(km / MI_KM))
    s = f"A ground strike {mi} mile{'s' if mi > 1 else ''} {toward} at {clock(at, tz)}."
    if chance is not None and chance >= 0.05:
        s += f" {pct(chance)} chance of another within 10 miles in the next 30 minutes."
    return f"Lightning near {place}", s


def warning(event: str, place: str, tz: str, until: dt.datetime) -> tuple[str, str]:
    what = {"Tornado Warning": "Take shelter now: a low floor, an inside room, away from windows.",
            "Severe Thunderstorm Warning": "Go indoors, away from windows. Damaging wind or large hail is likely."}[event]
    return f"{event}: {place}", f"{what} In effect until {clock(until, tz)} (National Weather Service)."


def meteors(name: str, place: str, tz: str, a: dt.datetime, b: dt.datetime, rate: float, clear: float) -> tuple[str, str]:
    return f"Shooting stars tonight: {place}", (f"{name}, best between {span(a, b, tz)}: about {max(5, round(rate / 5) * 5)} an hour. {pct(clear)} chance it's clear then. "
                                               "Look high, any direction, away from lights.")


def aurora(place: str, tz: str, at: dt.datetime) -> tuple[str, str]:
    return f"Northern lights possible now: {place}", (f"A strong solar storm at {clock(at, tz)}, and a clear sky. Look low in the north, away from lights. "
                                                     "Your phone's night mode shows more than your eye.")
