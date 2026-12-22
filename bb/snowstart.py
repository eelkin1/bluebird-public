"""The snow (and precipitation) starting number, one rule for the briefing, the trip card and the trip push.

    p, basis = snowstart.combine({"noaa": 0.06, "ecmwf": 0.40, "canada": 0.50}, short=0.20)
"""

from __future__ import annotations

from bb import config


def short_weight() -> float:
    return float((config.load("events").get("snow_families") or {}).get("short_weight", 0.5))


def ensemble_mean(votes: dict) -> float | None:
    ps = [float(v) for v in votes.values() if v is not None]
    return sum(ps) / len(ps) if ps else None


def combine(votes: dict, short: float | None = None) -> tuple[float | None, str | None]:
    """-> (p, basis). votes: {centre: p or None}; short: the short-range product's p (NBM, WPC or their mean)."""
    ens = ensemble_mean(votes)
    if ens is not None and short is not None:
        w = short_weight()
        return (1 - w) * ens + w * float(short), "ensembles+short"
    if ens is not None:
        return ens, "ensembles"
    if short is not None:
        return float(short), "short"
    return None, None
