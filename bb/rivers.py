""""""

from __future__ import annotations

import re
from datetime import date

from bb import config, ground, nwsapi

WATER = r"(?:River|Brook|Creek|Stream|Bayou|Kill)"
_NAME = rf"((?:[A-Z][\w'.]* ){{1,5}}?{WATER})\b"
NAMED = (re.compile(rf"\* WHERE\.\.\.(?:The )?{_NAME}"), re.compile(r"For the ([A-Z][^.]{2,60}?)\.\.\."), re.compile(rf"\b(?:along|on) the {_NAME}"))
LEVELS = ("major", "moderate", "minor")
URL = f"{nwsapi.API}/alerts/active?event=Flood%20Warning"


def name(text: str) -> str | None:
    """'Example River' from the warning's own words"""
    for rx in NAMED:
        m = rx.search(text)
        if m and re.search(rf"\b{WATER}\b", m.group(1)):
            return m.group(1).strip()
    return None


def level(text: str) -> str | None:
    """The worst flooding the warning says is happening or forecast, for its own stretch of river."""
    what = re.search(r"\* WHAT\.\.\.(.*?)(?=\* [A-Z]{4}|$)", text)
    said = (what.group(1) if what else text).lower()
    return next((x for x in LEVELS if f"{x} flooding" in said), None)


def near(doc: dict, lat: float, lon: float, reach_km: float | None = None) -> list[dict]:
    """[{river, level, km, ends}] within reach of the point: one row per river, its worst level and nearest stretch, worst first."""
    if not isinstance(doc.get("features"), list):
        raise nwsapi.NwsError("river warnings: the reply has no list of alerts")
    reach = reach_km if reach_km is not None else float(config.load("ground")["river_near_km"])
    rank = lambda x: LEVELS.index(x) if x in LEVELS else len(LEVELS)  # noqa: E731
    by: dict[str, dict] = {}
    for f in doc["features"]:
        d = min((ground.km_to_leg(lat, lon, [{"lat": la, "lon": lo}]) for la, lo in ground._verts(f.get("geometry"))), default=None)
        if d is None or d > reach:
            continue
        p = f.get("properties") or {}
        text = re.sub(r"\s+", " ", str(p.get("description") or ""))
        river = name(text)
        if not river:
            continue
        row = {"river": river, "level": level(text), "km": round(d), "ends": p.get("ends")}
        old = by.get(river)
        if old:
            ends = None if not (old["ends"] and row["ends"]) else max(old["ends"], row["ends"])      # no end given: until further notice
            row = {"river": river, "level": min(old["level"], row["level"], key=rank), "km": min(old["km"], row["km"]), "ends": ends}
        by[river] = row
    return sorted(by.values(), key=lambda r: (rank(r["level"]), r["km"]))


def his_places(places: list[dict], today: date) -> list[dict]:
    """"""
    d, out = today.isoformat(), []
    for p in places:
        mine = d not in (p.get("away") or {}) if p.get("role") == "home" else \
            p.get("role") == "plan" and p.get("plan_type") != "flight" and (p.get("here") or str(p.get("from") or "9") <= d <= str(p.get("to_date") or "9"))
        if mine and not any((q["lat"], q["lon"]) == (p["lat"], p["lon"]) for q in out):
            out.append(p)
    return out


def words(rows: list[dict], most: int = 4) -> str:
    """'Example River (major flooding), Sample River (minor)'."""
    said, out = False, []
    for r in rows[:most]:
        out.append(r["river"] + (f" ({r['level']}{'' if said else ' flooding'})" if r.get("level") else ""))
        said = said or bool(r.get("level"))
    return ", ".join(out) + (f" and {len(rows) - most} more" if len(rows) > most else "")
