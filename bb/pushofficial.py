"""The Weather Service's own watches, advisories and warnings behind a push (JC-AT-10)."""

from __future__ import annotations

import json
import sys
import urllib.error
from datetime import datetime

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
    """[{name, place}] for each product over an event's place in what is left of its window, warnings first, one line per
    product and town. None when a place's list couldn't be read and nothing was found elsewhere."""
    from bb import pushwords
    spots: dict[tuple, list[tuple[datetime, datetime]]] = {}
    names: dict[tuple, str] = {}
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
                    if got not in out:
                        out.append(got)
        except Exception as e:  # noqa: BLE001
            print(f"bb.pushofficial: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            unread = True
            if not isinstance(e, urllib.error.HTTPError):
                break                           # the server isn't answering: don't hold the push for the next place too
    out.sort(key=lambda g: KINDS.index(g["name"].rsplit(" ", 1)[-1]))
    return None if unread and not out else out


def sentence(products: list[dict] | None, lead_place: str) -> str:
    """'A Flood Watch and a Wind Advisory are out.' A town other than the push's own is named."""
    here = [g["name"] for g in products or [] if g["place"] == lead_place]
    said = [_a(n) for n in here] + [f"{_a(g['name'])} for {g['place']}" if g["place"] else _a(g["name"])
                                    for g in products or [] if g["place"] != lead_place and g["name"] not in here]
    most = int(config.load("pushofficial")["most"])
    if len(said) > most:
        said = [*said[:most], f"{len(said) - most} more"]
    if not said:
        return ""
    line = f"{', '.join(said[:-1]) + ' and ' if len(said) > 1 else ''}{said[-1]} {'are' if len(said) > 1 else 'is'} out."
    return line[:1].upper() + line[1:]


def _a(name: str) -> str:
    return f"{'an' if name[:1] in 'AEIOU' else 'a'} {name}"
