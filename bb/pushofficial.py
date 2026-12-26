"""The Weather Service's own watches, advisories and warnings behind a push (JC-AT-10)."""

from __future__ import annotations

import json
import sys
import urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo

from bb import config, net, nwsapi

KINDS = ("Warning", "Watch", "Advisory")


def _t(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def read(lat: float, lon: float) -> list[dict]:
    """What is in force or issued for a point (nwsapi.parse_alerts). [] outside the Weather Service's area."""
    url = f"{nwsapi.API}/alerts/active?point={lat:.4f},{lon:.4f}"
    try:
        doc = net.default().get(url, cache=False, timeout=float(config.load("pushofficial")["timeout_s"]))
    except urllib.error.HTTPError as e:
        if e.code == 400 and b"out of bounds" in (e.read() or b""):
            return []
        raise
    return nwsapi.parse_alerts(json.loads(doc))


READ = read


def standing(events: list[tuple[dict, float | None]], now: datetime) -> list[dict] | None:
    """[{name, place, hours?}] for each product over an event's place in what is left of its window, warnings first, one line per
    product and town."""
    from bb import pushwords
    spots: dict[tuple, list[tuple[datetime, datetime]]] = {}
    names: dict[tuple, str] = {}
    zones: dict[tuple, str] = {}
    unread = False
    for ev, p in events:
        pl, w = ev.get("place") or {}, ev.get("window") or {}
        if p is None:
            continue
        if pl.get("lat") is None or pl.get("lon") is None or not (w.get("start_utc") and w.get("end_utc")):
            unread = True                       # no way to look it up: the same as not knowing
            continue
        at = (float(pl["lat"]), float(pl["lon"]))
        names.setdefault(at, pushwords.place(pl.get("name")))
        zones.setdefault(at, w.get("tz") or pushwords.ET)
        spots.setdefault(at, []).append((max(_t(w["start_utc"]), now), _t(w["end_utc"])))
    out: list[dict] = []
    for at, spans in spots.items():
        try:
            for a in READ(*at):
                name = (a.get("event") or "").strip()
                if not name.endswith(KINDS):
                    continue
                a0, a1 = _t(a.get("onset")), _t(a.get("ends") or a.get("expires"))
                if any((a0 is None or a0 < e) and (a1 is None or a1 > s) for s, e in spans):
                    got = {"name": name, "place": names[at]}
                    if not any(got.items() <= g.items() for g in out):
                        h = hours(a0, _t(a.get("ends")), now, zones[at]) if name.endswith("Warning") else ""
                        out.append(got | ({"hours": h} if h else {}))
        except Exception as e:  # noqa: BLE001
            print(f"bb.pushofficial: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            unread = True
            if not isinstance(e, urllib.error.HTTPError):
                break                           # the server isn't answering: don't hold the push for the next place too
    out.sort(key=lambda g: KINDS.index(g["name"].rsplit(" ", 1)[-1]))
    return None if unread and not out else out


def hours(a0: datetime | None, a1: datetime | None, now: datetime, tz: str) -> str:
    """'7 am Thu to 1 am Fri', 'until 1 am Fri' once it has begun, '' when the Weather Service gives no end."""
    if a0 is None or a1 is None:
        return ""
    z = ZoneInfo(tz)

    def at(t: datetime) -> str:
        t = t.astimezone(z)
        return f"{t.strftime('%I').lstrip('0')}{f':{t:%M}' if t.minute else ''} {t.strftime('%p').lower()} {t:%a}"
    return f"until {at(a1)}" if a0 <= now else f"{at(a0)} to {at(a1)}"


def sentence(products: list[dict] | None, lead_place: str, most: int | None = None, hours: bool = True) -> str:
    """'A Flood Watch and a Wind Advisory are out.' A town other than the push's own is named."""
    here = [g["name"] for g in products or [] if g["place"] == lead_place]
    when = lambda g: f" ({g['hours']})" if hours and g.get("hours") else ""
    said = [_a(g["name"]) + when(g) for g in products or [] if g["place"] == lead_place] + \
        [(f"{_a(g['name'])} for {g['place']}" if g["place"] else _a(g["name"])) + when(g)
                                    for g in products or [] if g["place"] != lead_place and g["name"] not in here]
    most = most or int(config.load("pushofficial")["most"])
    if len(said) > most:
        said = [*said[:most], f"{len(said) - most} more"]
    if not said:
        return ""
    line = f"{', '.join(said[:-1]) + ' and ' if len(said) > 1 else ''}{said[-1]} {'are' if len(said) > 1 else 'is'} out."
    return line[:1].upper() + line[1:]


def fitted(products: list[dict] | None, lead_place: str, room: int) -> str:
    """`sentence` in at most `room` letters, so what to do still fits on the lock screen (JC-AT-11): fewer names first,
    warnings kept longest, then without the hours. The shortest one when even that is too long: never silent."""
    line = sentence(products, lead_place)
    c = config.load("pushofficial")
    timed = any(g.get("hours") for g in products or [])
    for hours in (True, False) if timed else (False,):
        for most in range(int(c["most"]), 0, -1):
            line = sentence(products, lead_place, most, hours)
            if len(line) <= room + (int(c["hours_extra"]) if hours else 0):
                return line
    return line


def _a(name: str) -> str:
    return f"{'an' if name[:1] in 'AEIOU' else 'a'} {name}"
