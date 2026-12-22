"""Trip-wire lines: the one lookup the replay and the live screen share (section 18; JC-38)."""

from __future__ import annotations

from bb import config

GROUPS = ["snow", "snow_major", "ice", "ice_hi", "wind", "cold", "rain"]


def lines(hazards: dict | None = None, overrides: bool = True) -> dict:
    """{group: default p} plus {(place, group): p} for every override."""
    hz = hazards or config.load("tripwires")["hazards"]
    out: dict = {g: hz[g]["trip_p"] for g in GROUPS}
    if overrides:
        for g in GROUPS:
            for place, p in (hz[g].get("place_trip_p") or {}).items():
                out[(place, g)] = p
    return out


def line(table: dict, place: str, group: str) -> float | None:
    """The line for one place and hazard: the place's override, else the default, else None."""
    return table.get((place, group), table.get(group))


def trip_p(place: str, group: str, start=None, lead_h: float | None = None) -> float | None:
    """The line, or None outside the range it was tuned on (Y-a, JC-140) when `start` is given."""
    if start is not None:
        from bb import validity
        ok, _ = validity.check(config.load("tripwires")["valid"], place=place, kind=group, start=start,
                               lead_h=0 if lead_h is None else lead_h)
        if not ok:
            return None
    return line(lines(), place, group)
