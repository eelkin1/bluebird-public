"""The year-round test frame for level 4.4a (ops/prereg/4.4a-yearround.md; JC-136, JC-137).

Days, seasons, folds and the KRDU "not independent" window. No data is read here."""

from __future__ import annotations

from datetime import date, timedelta

from bb import config


def _cfg() -> dict:
    return config.load("yearround")


def season(d: date, cfg: dict | None = None) -> str:
    for name, months in (cfg or _cfg())["seasons"].items():
        if d.month in months:
            return name
    raise ValueError(d)


def not_independent(station: str, d: date, cfg: dict | None = None) -> bool:
    win = (cfg or _cfg())["not_independent"].get(station)
    if not win:
        return False
    (m0, d0), (m1, d1) = win
    md = (d.month, d.day)
    return md >= (m0, d0) or md <= (m1, d1)       # the window wraps the new year


def days(thin: bool = False, cfg: dict | None = None) -> list[date]:
    c = cfg or _cfg()
    out, d = [], date(min(c["years"]), 1, 1)
    end = date(max(c["years"]), 12, 31)
    n = c["thin"]["every_nth_yday"]
    while d <= end:
        if not thin or d.timetuple().tm_yday % n == 0:
            out.append(d)
        d += timedelta(days=1)
    return out


def folds(cfg: dict | None = None) -> list[dict]:
    y0, y1 = (cfg or _cfg())["years"]
    return [{"fit": y0, "score": y1}, {"fit": y1, "score": y0}]


def decision_days(station: str, ds: list[date], cfg: dict | None = None) -> list[date]:
    """Days that may be fitted on or decide: the KRDU winter window is reported apart."""
    return [d for d in ds if not not_independent(station, d, cfg)]
