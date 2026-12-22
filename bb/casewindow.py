"""The case's own time window for the seat tools `bb ens`, `bb nbm` and `bb point` (level 3.5
segment 1; follow-up from level 3.4, JC-80).

Without a framed case these commands show the coming night. With one (`--case` or
BLUEBIRD_CASE, and `cases/<id>/question.json` holding events), they show the span of the
case's events at the asked place instead, so a question about Tuesday night is not answered
with Monday night's tables. A place matches an event when the event names its station or lies
within `match_deg` of it (config/places.yaml coordinates). With no `--place`, the place is the
first event's place when it is a known place.

Times are UTC. Forecast hours only ever land on a model's own steps; nothing is interpolated.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from bb import case as bbcase
from bb import config

MATCH_DEG = 0.1
TEMP_VARS = ("air_temperature",)


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    events: tuple[str, ...]

    def label(self) -> str:
        return f"case window ({', '.join(self.events)})"


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def events(case_id: str | None) -> list[dict]:
    """The case's framed events, or [] when there is no case or no question.json."""
    if not case_id or case_id == "scratch":
        return []
    try:
        path = bbcase.case_path(case_id) / "question.json"
    except bbcase.CaseError:
        return []
    if not path.exists():
        return []
    try:
        return list(json.loads(path.read_text()).get("events") or [])
    except (ValueError, OSError):
        return []


def _matches(ev: dict, key: str, place: dict) -> bool:
    pl = ev.get("place") or {}
    st = str(pl.get("station", "")).upper()
    asos = str(place.get("asos", "")).upper()
    if st and st in {key.upper(), asos, "K" + asos}:
        return True
    if "lat" in pl and "lon" in pl:
        return (abs(float(pl["lat"]) - float(place["lat"])) <= MATCH_DEG
                and abs(float(pl["lon"]) - float(place["lon"])) <= MATCH_DEG)
    return False


def default_place(case_id: str | None) -> str | None:
    """The case's first event place"""
    places = config.load("places")["places"]
    evs = events(case_id)
    for ev in evs:
        for key, p in places.items():
            if _matches(ev, key, p):
                return key
    from bb import anyplace
    return anyplace.case_default(case_id) if evs else None


def window(case_id: str | None, key: str, place: dict, temperature_only: bool = False) -> Window | None:
    """Union of the case's event windows at this place, or None (then: the coming night)."""
    got = []
    for ev in events(case_id):
        if temperature_only and ev.get("variable") not in TEMP_VARS:
            continue
        w = ev.get("window") or {}
        if not (_matches(ev, key, place) and w.get("start_utc") and w.get("end_utc")):
            continue
        s, e = _t(w["start_utc"]), _t(w["end_utc"])
        if e > s:
            got.append((s, e, str(ev.get("id", "?"))))
    if not got:
        return None
    return Window(min(g[0] for g in got), max(g[1] for g in got), tuple(g[2] for g in got))


def fhours(init: datetime, start: datetime, end: datetime, limit: int, now: datetime | None = None) -> list[int]:
    """Hourly forecast hours (1..limit) whose valid time lies in [max(start, now), end]."""
    lo = start if now is None else max(start, now)
    first = max(1, math.ceil((lo - init).total_seconds() / 3600))
    return [f for f in range(first, limit + 1) if init + timedelta(hours=f) <= end]
