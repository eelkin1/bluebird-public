"""Generic events for the non-K-ville baseline, part 1 (level 3.2 segment 2).

The Chief frames events in `question.json` (variable, statistic, threshold, place, window,
verifying source). This module turns one framed event into something code can count on
ensemble members, without ever interpolating in time (CLAUDE.md; Product Document section 10):

- `classify(ev)` gives the event's kind from `config/events.yaml` (temp_min, temp_max,
  snow_total, ice_total, gust_max, wind_max), or refuses with the reason;
- `point(ev)` resolves the place to lat/lon (a point, or a station listed in config/places.yaml);
- `MemberPath` holds one member's series at its native step, plus any period-extreme windows
  (GEFS TMIN 6 h, ECMWF mn2t3 3 h); a value off the native step is refused, so an interpolated
  series can't get in;
- `member_value(path, ev)` is the event statistic on that member: the extreme of its native
  valid times inside the window and of period windows lying wholly inside; None if the member
  has nothing inside the window;
- `member_hits(paths, ev)` is one row per member: value, hit, centre.

p_raw (one vote per centre), the NBM blend and the "uncalibrated" label are part 2 (segment 3).
"""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from bb import config

OPS = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt}
EPS = 1e-9


class EventError(ValueError):
    pass


def _cfg() -> dict:
    return config.load("events")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def utc_text(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- kinds -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    id: str
    kind: str
    op: str
    threshold: float          # SI
    start: datetime
    end: datetime
    lat: float
    lon: float
    place: str

    @property
    def extreme(self) -> str:
        return "min" if self.kind == "temp_min" else "max"

    def hit(self, value: float) -> bool:
        # A tolerance so a member exactly on the line counts as on it, not a rounding coin-flip.
        if self.op in (">=", "<="):
            return OPS[self.op](value + (EPS if self.op == ">=" else -EPS), self.threshold)
        return OPS[self.op](value, self.threshold)


def classify(ev: dict, cfg: dict | None = None) -> str:
    cfg = cfg or _cfg()
    var, stat, op = ev["variable"], ev["statistic"], ev["threshold"]["op"]
    if op == "==":
        raise EventError(f"{ev['id']}: '==' can't be counted on members; frame a threshold")
    for kind, row in cfg["kinds"].items():
        if row["variable"] != var:
            continue
        if stat in row["statistics"] or (stat == "any" and op in row.get("any_ops", [])):
            return kind
    raise EventError(f"{ev['id']}: {var} {stat} {op} is not a generic baseline event yet")


def stops(place: dict) -> list[dict]:
    return [w for w in place.get("waypoints") or [] if w.get("lat") is not None and w.get("lon") is not None]


def route_point(place: dict) -> dict | None:
    """{lat, lon, name} the route is counted at: the settled stop, else the middle one."""
    ws = stops(place)
    if place.get("lat") is not None and place.get("lon") is not None:
        near = [w for w in ws if abs(w["lat"] - place["lat"]) < 1e-6 and abs(w["lon"] - place["lon"]) < 1e-6]
        return {"lat": float(place["lat"]), "lon": float(place["lon"]), "name": (near[0] if near else place).get("name")}
    return dict(ws[len(ws) // 2]) if ws else None


def counted_at(ev: dict) -> str | None:
    """The stop a route's number is for, by name; None for an event that isn't a route."""
    pl = ev.get("place") or {}
    got = route_point(pl) if pl.get("kind") == "route" else None
    return (got or {}).get("name")


def point(ev: dict) -> tuple[float, float, str]:
    pl = ev["place"]
    if pl["kind"] == "route":
        got = route_point(pl)                 # a drive is counted at its likeliest stop (bb/route.py settles which)
        if got is None:
            raise EventError(f"{ev['id']}: the route names no stop with a position")
        return got["lat"], got["lon"], pl["name"]
    if pl.get("lat") is not None and pl.get("lon") is not None:
        return float(pl["lat"]), float(pl["lon"]), pl["name"]
    st = (pl.get("station") or "").upper()
    for key, p in config.load("places")["places"].items():
        if st and st in {str(p.get("asos", "")).upper(), "K" + str(p.get("asos", "")).upper(),
                         key.upper()}:
            return float(p["lat"]), float(p["lon"]), key
    raise EventError(f"{ev['id']}: station {st or '?'} is not in config/places.yaml; give lat and lon")


def parse(ev: dict, cfg: dict | None = None) -> Event:
    kind = classify(ev, cfg)
    lat, lon, name = point(ev)
    w = ev["window"]
    start, end = _t(w["start_utc"]), _t(w["end_utc"])
    if end <= start:
        raise EventError(f"{ev['id']}: window ends before it starts")
    return Event(ev["id"], kind, ev["threshold"]["op"], float(ev["threshold"]["value"]),
                 start, end, lat, lon, name)


# ---- member paths ------------------------------------------------------------------------------

@dataclass
class Period:
    start: datetime
    end: datetime
    value: float
    stat: str                 # "min" or "max"


@dataclass
class MemberPath:
    source: str
    member: str
    init: datetime
    native_step_h: float
    values: dict[datetime, float] = field(default_factory=dict)
    periods: list[Period] = field(default_factory=list)

    def __post_init__(self):
        step = self.native_step_h * 3600
        for t in self.values:
            lead = (t - self.init).total_seconds()
            if lead < 0 or abs(lead / step - round(lead / step)) > 1e-6:
                raise EventError(f"{self.source} {self.member}: {utc_text(t)} is off the native "
                                 f"{self.native_step_h:g} h step from {utc_text(self.init)}")

    @property
    def centre(self) -> str:
        return _cfg()["centres"][self.source]


def from_ens(raw: dict, cfg: dict | None = None) -> list[MemberPath]:
    """Member paths from a `bb.ens` pull record (inst, period_min_end, init_utc, native_step_h).

    GEPS from Open-Meteo may carry no run time (its cycle gap); its paths then anchor the step
    check at the first valid time's step boundary, which still refuses off-step values."""
    cfg = cfg or _cfg()
    src, step = raw["source"], float(raw["native_step_h"])
    out = []
    for mem, series in (raw.get("inst") or {m: {} for k in ("period_min_end", "period_max_end") for m in raw.get(k) or {}}).items():
        vals = {_t(k): float(v) for k, v in series.items()}
        if raw.get("init_utc"):
            init = _t(raw["init_utc"])
        else:
            first = min(vals) if vals else datetime(1970, 1, 1, tzinfo=timezone.utc)
            init = first - timedelta(hours=first.hour % step)
        periods = []
        ph = cfg["period_h"].get(src)
        for end_s, v in raw.get("period_min_end", {}).get(mem, {}).items():
            e = _t(end_s)
            periods.append(Period(e - timedelta(hours=ph), e, float(v), "min"))
        for end_s, v in raw.get("period_max_end", {}).get(mem, {}).items():
            e = _t(end_s)
            periods.append(Period(e - timedelta(hours=ph), e, float(v), "max"))
        out.append(MemberPath(src, mem, init, step, vals, periods))
    return out


def member_value(path: MemberPath, ev: Event) -> float | None:
    cand = [v for t, v in path.values.items() if ev.start <= t <= ev.end]
    cand += [p.value for p in path.periods
             if p.stat == ev.extreme and p.start >= ev.start and p.end <= ev.end]
    if not cand:
        return None
    return min(cand) if ev.extreme == "min" else max(cand)


def member_hits(paths: list[MemberPath], ev: Event, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or _cfg()
    allowed = set(cfg["member_sources"][ev.kind])
    rows = []
    for p in paths:
        if p.source not in allowed:
            continue
        v = member_value(p, ev)
        rows.append({"source": p.source, "centre": cfg["centres"][p.source], "member": p.member,
                     "native_step_h": p.native_step_h, "value": v,
                     "hit": None if v is None else ev.hit(v)})
    return rows
