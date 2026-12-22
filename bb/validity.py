"""Where a tuned part is valid (overfitting addendum Y-a; level 4.4a segment 4, JC-140).

Every fit, vote, correction and trip-wire line declares in config

    valid: {places: [krdu, ...] | any, near_deg: 0.3, kinds: [...] | any,
            season: [[m, d], [m, d]] | any, leads_h: [lo, hi] | any, tz: America/New_York}

and code applies it only inside that range. Outside, the part is skipped with a plain reason and
the number keeps the "uncalibrated" label. A season may wrap the new year ([[12, 1], [3, 15]]).
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from bb import config

KEYS = ("places", "kinds", "season", "leads_h")


def check_spec(v: dict) -> None:
    """Raise ValueError if a valid block is malformed."""
    missing = [k for k in KEYS if k not in v]
    if missing:
        raise ValueError(f"valid: missing {missing}")
    places = config.load("places")["places"]
    if v["places"] != "any":
        bad = [p for p in v["places"] if p not in places]
        if bad:
            raise ValueError(f"valid.places: {bad} not in config/places.yaml")
    if v["season"] != "any":
        for (m1, d1), (m2, d2) in _ranges(v["season"]):
            if not (1 <= m1 <= 12 and 1 <= m2 <= 12 and 1 <= d1 <= 31 and 1 <= d2 <= 31):
                raise ValueError(f"valid.season: {v['season']}")
    if v["leads_h"] != "any":
        lo, hi = v["leads_h"]
        if not 0 <= lo <= hi:
            raise ValueError(f"valid.leads_h: {v['leads_h']}")


def _ranges(season) -> list:
    """A season is one range [[m, d], [m, d]] or a list of them (level 4.5: winter row + warm row)."""
    return season if isinstance(season[0][0], (list, tuple)) else [season]


def in_season(season, month: int, day: int) -> bool:
    if season == "any":
        return True
    md = (month, day)
    for (m1, d1), (m2, d2) in _ranges(season):
        if ((m1, d1) <= md <= (m2, d2)) if (m1, d1) <= (m2, d2) else (md >= (m1, d1) or md <= (m2, d2)):
            return True
    return False


def check(v: dict, *, lat: float | None = None, lon: float | None = None, place: str | None = None,
          kind: str | None = None, start: datetime | None = None, lead_h: float | None = None) -> tuple[bool, str | None]:
    """(True, None) inside the range; (False, reason) outside. A missing fact counts as outside,
    except where the range is "any"."""
    if v.get("places", "any") != "any":
        names = v["places"]
        ok = place in names if place else False
        if not ok and lat is not None and lon is not None:
            near = float(v.get("near_deg", 0.3))
            allp = config.load("places")["places"]
            ok = any(abs(allp[n]["lat"] - lat) <= near and abs(allp[n]["lon"] - lon) <= near for n in names)
        if not ok:
            return False, f"place outside {', '.join(names)}"
    if v.get("kinds", "any") != "any" and kind not in v["kinds"]:
        return False, f"kind {kind} not tested"
    if v.get("season", "any") != "any":
        if start is None:
            return False, "season unknown"
        st = start.astimezone(ZoneInfo(v.get("tz", "America/New_York")))
        if not in_season(v["season"], st.month, st.day):
            span = ", ".join(f"{d1}/{m1}-{d2}/{m2}" for (m1, d1), (m2, d2) in _ranges(v["season"]))
            return False, f"season outside {span}"
    if v.get("leads_h", "any") != "any":
        lo, hi = v["leads_h"]
        if lead_h is None or not lo <= float(lead_h) <= hi:
            return False, f"lead {lead_h} h outside {lo}-{hi} h"
    return True, None
