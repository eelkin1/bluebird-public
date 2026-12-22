"""The saved official forecast and National Blend, read back as numbers (step 4 P1 segment 1; bb.officiallog saves them).

Which day a number belongs to: the daytime high to the day it falls on, the overnight low to the morning it ends on, and
a 24-hour amount (ending 12Z, 7 am ET) to the day it starts on.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import officiallog, units

PCT = {"P1": 10, "P2": 25, "P5": 50, "P7": 75, "P9": 90}
# element -> (unit, kind, how many printed units make one)
UNITS = {"TXN": ("degF", "temperature", 1), "W24": ("kt", "speed", 1), "G24": ("kt", "speed", 1),
         "Q24": ("in", "length", 100), "S24": ("in", "length", 10)}
MISSING = {-99, 999, 9999}


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def read(root: Path, kind: str) -> list[dict]:
    """Every saved line of one kind (`daily` or `calls`), oldest first; a line that failed to save is left out."""
    out = []
    for f in sorted((root / officiallog.cfg()["out_dir"] / kind).glob("*/*/*/*.jsonl")):
        for ln in f.read_text().splitlines():
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if not d.get("error"):
                out.append(d)
    return sorted(out, key=lambda d: d["recorded_utc"])


# ----- the Weather Service's grid ------------------------------------------------------------------
def nws_extremes(line: dict, tz: ZoneInfo) -> dict[str, dict[str, float]]:
    """{"high": {date: K}, "low": {date: K}}."""
    s, out = line.get("series") or {}, {"high": {}, "low": {}}
    for start, hours, v in s.get("max_temperature_k") or []:
        if v is not None:
            out["high"][(_t(start) + timedelta(hours=hours / 2)).astimezone(tz).date().isoformat()] = v
    for start, hours, v in s.get("min_temperature_k") or []:
        if v is not None:
            out["low"][(_t(start) + timedelta(hours=hours)).astimezone(tz).date().isoformat()] = v
    return out


def total(rows: list | None, a: datetime, b: datetime) -> float | None:
    """The sum over [a, b] of native [start_utc, hours, value] rows, or None when they don't tile it exactly."""
    got, covered = 0.0, timedelta(0)
    for start, hours, v in rows or []:
        s, e = _t(start), _t(start) + timedelta(hours=hours)
        if e <= a or s >= b:
            continue
        if s < a or e > b or v is None:
            return None
        got += v
        covered += e - s
    return round(got, 6) if covered == b - a else None


def nws_total(line: dict, name: str, a: datetime, b: datetime) -> float | None:
    return total((line.get("series") or {}).get(name), a, b)


# ----- the Blend's bulletin ------------------------------------------------------------------------
def si(element: str, printed: int) -> float:
    unit, kind, per = UNITS[element]
    return round(units.to_si(printed / per, unit, kind), 6)


def blend_days(line: dict) -> dict[str, dict[str, dict[int, float]]]:
    """The probabilistic bulletin (nbp) by day: {"high"|"low"|"gust"|"wind"|"rain"|"snow": {date: {10: SI, ... 90: SI}}}.
    A day is there only with all five percentiles."""
    if line.get("product") != "nbp":
        return {}
    rows = officiallog.parse_block(line["text"])["rows"]
    out: dict[str, dict] = {}
    names = {"W24": "wind", "G24": "gust", "Q24": "rain", "S24": "snow"}
    for el in UNITS:
        for suffix, pct in PCT.items():
            for valid, printed in rows.get(el + suffix) or []:
                if printed in MISSING:
                    continue
                t = _t(valid)
                if el == "TXN":
                    var, day = ("low", t.date()) if t.hour == 12 else ("high", t.date() - timedelta(days=1))
                else:
                    var, day = names[el], t.date() - timedelta(days=1)
                out.setdefault(var, {}).setdefault(day.isoformat(), {})[pct] = si(el, printed)
    return {v: {d: q for d, q in sorted(days.items()) if len(q) == len(PCT)} for v, days in out.items()}


def day_window(d: str | date) -> tuple[datetime, datetime]:
    """The 24 hours the Blend's daily amounts cover, for the day they start on: 12Z to 12Z."""
    x = date.fromisoformat(d) if isinstance(d, str) else d
    a = datetime(x.year, x.month, x.day, 12, tzinfo=timezone.utc)
    return a, a + timedelta(days=1)
