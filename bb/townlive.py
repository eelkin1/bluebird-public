"""The town temperature curve, live (level D2, part 1; ops/prereg/d2-temperature.md, bb.towntemp).

A day's high or low: the American and European members and the Blend, corrected for the place's own height and its valley. Used
only when `config/events.yaml` town_temp is on and `config/town_temp_fit.json` holds the fit; never at K-ville, never outside the
lower 48. Where an airport's own tested number exists for the same event, bb.baseline uses that one instead. Anything missing
leaves the number as it was and says why.

What was tested is one night's low (18Z to 12Z) or one afternoon's high. When the event's window also holds colder (warmer) hours,
each member keeps its own difference between the two, and the number is labelled uncalibrated (Amendment 4).

    entry, why = townlive.temp_entry(ev, paths, rows)     # rows: the Blend's day windows at the point (bb.nbmwin), to day 8
"""

from __future__ import annotations

import functools
import json
import math
from datetime import date, datetime, time, timedelta, timezone
from statistics import NormalDist

import numpy as np

from bb import config, engine, events, towntemp, usmap

UTC = timezone.utc
CORE = {"min": (6, 12), "max": (17, 22)}          # UTC hours an event must cover for that night's low or that day's high
KERNEL = 0.5                                      # K: each member stands for this much around it, so few members don't make steps
FEW = 20                                          # members a family needs
KVILLE = ("kville", "zip27708", "kville_gps")     # config/places.yaml: these keep their own number
HALF_F = 0.5 / 1.8                                # thermometers are read in whole °F, so "32 or lower" is anything under 32.5
SPARE = timedelta(hours=3)                        # a window this much longer than the tested night is still that night
DIFFER = (0.25, 0.10)                             # K, share: the window asks something else once this many members differ this much


def cfg() -> dict:
    return config.load("events").get("town_temp") or {}


@functools.lru_cache(maxsize=1)
def _fit() -> dict:
    p = config.ROOT / "config" / "town_temp_fit.json"
    return json.loads(p.read_text()) if p.exists() else {}


def kville(lat: float, lon: float) -> bool:
    ps = config.load("places")["places"]
    return any(abs(ps[k]["lat"] - lat) < 0.002 and abs(ps[k]["lon"] - lon) < 0.002 for k in KVILLE if k in ps)


def wanted(ev: events.Event) -> str | None:
    """None when the curve may speak for this event, else why not."""
    if not cfg().get("enabled"):
        return "off"
    if ev.kind not in ("temp_max", "temp_min") or ev.kind[5:] not in _fit():
        return "no fit"
    if kville(ev.lat, ev.lon):
        return "K-ville has its own number"
    if usmap.state(ev.lat, ev.lon) is None:
        return "outside the lower 48"
    if not dates(ev):
        return f"the window doesn't hold a whole {'night' if ev.kind == 'temp_min' else 'afternoon'}"
    return None


def _west(ev: events.Event) -> bool:
    return usmap.state(ev.lat, ev.lon) in towntemp.WEST


def more_members(ev: events.Event, recs: list[dict], now: datetime, getter=None) -> list[dict]:
    """What the curve needs beyond the question's own pull: the start of the first night when it falls before the window (a day
    from midnight), or every hour when that pull has none of a family (its size limit is about 30 hours of window). Lows or highs only."""
    from bb import ens, grib, point
    if wanted(ev):
        return []
    kind = ev.kind[5:]
    a = min(ev.start, _span(kind, dates(ev)[0], False)[0])
    out = []
    for src in ("gefs", "ecmwf"):
        have = next((r for r in recs if r["source"] == src and r.get("inst")), None)
        if have and (kind == "max" or a == ev.start):
            continue                                    # an afternoon's own hours are always inside the window
        init = datetime.fromisoformat(have["init_utc"].replace("Z", "+00:00")) if have else ens.plan_cycle(src, now, ev.end, exists=point.idx_exists)
        if init is None:
            continue
        b = ev.start + timedelta(hours=6) if have else ev.end     # one step past the join, so no hour is lost between the two pulls
        place = {"lat": ev.lat, "lon": ev.lon, "tz": "UTC", "name": f"{ev.lat:.3f},{ev.lon:.3f}"}
        out.append(ens.pull_grib(src, init, max(a, init), b, place, getter=getter or grib.http_get, now=now, maxima=kind == "max", only=kind))
    return out


def dates(ev: events.Event) -> list[date]:
    """The nights (named by their morning) or afternoons the event's window holds whole. One it holds only partly rules the curve out: []."""
    a, b = CORE[ev.kind[5:]]
    out, d = [], ev.start.astimezone(UTC).date() - timedelta(days=1)
    while d <= ev.end.astimezone(UTC).date():
        s, e = (datetime.combine(d, time(h), UTC) for h in (a, b))
        if ev.start <= s and e <= ev.end:
            out.append(d)
        elif ev.start < e - timedelta(hours=1) and s + timedelta(hours=1) < ev.end:
            return []
        d += timedelta(days=1)
    return out


@functools.lru_cache(maxsize=64)
def ground(lat: float, lon: float) -> dict:
    """The place's own height, the ground within 5 km, and each source's ground, as they were fitted."""
    from bb import grib, net
    r = towntemp.relief(lat, lon)
    for m, f in (("ecmwf", "heights"), ("gefs", "heights_gefs")):
        h = np.load(config.ROOT / f"data/snowcut/{f}.npz")["h"]
        r[m] = max(0, int(h[round((lat + 90) * 4), round((lon + 180) * 4) % 1440]))
    get = net.default().get
    e = grib.select(grib.parse_idx(get(towntemp.URMA + ".idx", None).decode()), "HGT", "surface")[0]
    r["blend"] = round(grib.point_value(grib.fetch_one((towntemp.URMA, e), get, 2), lat, lon).value, 1)
    return r


def _day(kind: str, d: date) -> tuple[datetime, datetime]:
    """The 24 hours the fit scored: 12Z to 12Z, the afternoon at its start, the night at its end."""
    s = datetime.combine(d if kind == "max" else d - timedelta(days=1), time(12), UTC)
    return s, s + timedelta(days=1)


def _span(kind: str, d: date, west: bool) -> tuple[datetime, datetime]:
    """The hours whose member periods count: an afternoon's whole day; a night from 18Z to 12Z (18Z in the West), as fitted."""
    s, e = _day(kind, d)
    return (s, e) if kind == "max" else (s + timedelta(hours=6), e + timedelta(hours=6 if west else 0))


def _part(ev: events.Event, ds: list[date], i: int) -> tuple[datetime, datetime]:
    """Day i's share of the window: from its own start (18Z for a night, 12Z for an afternoon) to the next one's."""
    cut = lambda d: _span(ev.kind[5:], d, False)[0]
    return ev.start if i == 0 else cut(ds[i]), ev.end if i == len(ds) - 1 else cut(ds[i + 1])


def _members(paths: list, kind: str, d: date, west: bool, part: tuple[datetime, datetime]) -> dict[str, dict[str, tuple[float, float]]]:
    """{family: {member: (its value over the tested hours, its value over the window's own hours)}}."""
    a, b = CORE[kind]
    lo, hi = (datetime.combine(d, time(h), UTC) for h in (a, b))
    s, e = _span(kind, d, west)
    ext = max if kind == "max" else min
    out: dict[str, dict] = {}
    one: dict[tuple, tuple[list, dict]] = {}
    for p in paths:
        if p.source in ("gefs", "ecmwf"):           # fitted on these two; a member's hours can come from two pulls (more_members)
            qs, vals = one.setdefault((p.source, p.member), ([], {}))
            qs += [q for q in p.periods if q.stat == kind]
            vals.update(p.values)
    for (src, m), (qs, vals) in one.items():
        v = [q.value for q in qs if q.start >= s and q.end <= e]
        reach = [(q.start, q.end) for q in qs if q.start < hi and q.end > lo]
        if v and min(x for x, _ in reach or [(e, e)]) <= lo and max(y for _, y in reach or [(s, s)]) >= hi:
            w = [q.value for q in qs if q.start >= part[0] and q.end <= part[1]] + [x for t, x in vals.items() if part[0] <= t <= part[1]]
            out.setdefault(src, {})[m] = (ext(v), ext(w) if w else ext(v))
    return {k: v for k, v in out.items() if len(v) >= FEW}


def _blend(rows: list[dict], kind: str, d: date) -> dict | None:
    start = f"{d.isoformat()}T{'12' if kind == 'max' else '00'}:00:00Z"
    w = next((r for r in rows if r.get("kind") == f"temp_{kind}" and r.get("start_utc") == start), None)
    return w if w and all(k in w.get("pcts", {}) for k in ("10", "50", "90")) else None


def terms(kind: str, d: date, by: dict, w: dict, prev: dict | None, g: dict, init: datetime) -> dict:
    """The fit's inputs for one day, as bb.towntemp.table made them. by: {family: {member: its value over the tested hours}}."""
    means = [float(np.mean(list(v.values()))) for v in by.values()]
    mbar = sum(means) / len(means)
    var = sum(float(np.var(list(v.values()))) + (m - mbar) ** 2 for v, m in zip(by.values(), means)) / len(means)
    n = {k: float(v) for k, v in w["pcts"].items()}
    lead = ((_day(kind, d)[0] - init).total_seconds() / 3600 + 12) / 24
    end = _day(kind, d)[1].date()
    return {"mbar": mbar, "msd": math.sqrt(var), "n50": n["50"], "nsd": (n["90"] - n["10"]) / 2.563,
            "rng": float(prev["pcts"]["50"]) - n["50"] if prev else 10.0,       # no afternoon to compare with: the valley term's neutral value
            "lead": lead, "doy": end.timetuple().tm_yday, "dz_m": (g["gefs"] + g["ecmwf"]) / 2 - g["z"], "dz_b": g["blend"] - g["z"],
            "valley": max(g["around"] - g["z"], 0.0)}


def _line(ev: events.Event) -> float:
    """A low's threshold as the thermometers round it, which is the line the test used: a low of 32 °F or lower means under 32.5."""
    f = (ev.threshold - 273.15) * 1.8 + 32
    if ev.kind != "temp_min" or abs(f - round(f)) > 0.02:
        return ev.threshold
    return ev.threshold + (HALF_F if ev.op in ("<=", ">") else -HALF_F)


def _untested(ev: events.Event) -> str | None:
    """Where the reviewer found "calibrated" isn't true of the formula (config: town_temp.uncalibrated)."""
    st = usmap.state(ev.lat, ev.lon)
    for r in cfg().get("uncalibrated") or []:
        if st in r["states"] and ev.kind == r["kind"] and r.get("from_k", 0) <= ev.threshold <= r.get("to_k", 999):
            return r["why"]
    return None


def temp_entry(ev: events.Event, paths: list, rows: list[dict], ground_fn=ground, now: datetime | None = None) -> tuple[dict | None, str | None]:
    why = wanted(ev)
    if why:
        return None, None if why in ("off", "no fit") else f"town temperature curve: {why}"
    kind = ev.kind[5:]
    inits = [p.init for p in paths if p.source in ("gefs", "ecmwf")]
    if not inits:
        return None, "town temperature curve: no American or European members"
    try:
        g = ground_fn(round(ev.lat, 4), round(ev.lon, 4))
    except (OSError, ValueError, LookupError) as e:
        return None, f"town temperature curve: no ground height ({type(e).__name__})"
    if g["blend"] is None or abs(g["blend"] - g["z"]) > 600 or abs((g["gefs"] + g["ecmwf"]) / 2 - g["z"]) > 1000:
        return None, "town temperature curve: the models' ground is too far from the place's height"
    par = np.array(_fit()[kind]["par"])
    ds, line, west = dates(ev), _line(ev), _west(ev)
    ext = max if kind == "max" else min
    days, moved, chance, doubts = [], {}, [], []
    for i, d in enumerate(ds):
        both, w = _members(paths, kind, d, west, _part(ev, ds, i)), _blend(rows, kind, d)
        if set(both) != {"gefs", "ecmwf"} or not w:
            return None, f"town temperature curve: {'the Blend' if len(both) == 2 else 'a family of members'} is missing for {d:%d %b}"
        by = {k: {m: x for m, (x, _) in v.items()} for k, v in both.items()}
        prev = _blend(rows, "max", d - timedelta(days=1)) if kind == "min" else None
        t = terms(kind, d, by, w, prev, g, max(inits))
        if not 0.4 <= t["lead"] <= 7.6:
            return None, f"town temperature curve: tested for days 1 to 7 only ({d:%d %b} is outside)"
        X, S, _ = towntemp.design({k: np.array([v], float) for k, v in t.items()}, kind)
        mu, sig = (float(v[0]) for v in towntemp.curve(par, X, S))
        code, code_why = engine.temp(kind, ev.lat, ev.lon, d, now) if now else (None, None)
        mu, sig = code or (mu, sig)
        wide = math.sqrt(max(sig ** 2 - KERNEL ** 2, 0.01)) / max(t["msd"], 0.3)
        own = {k: [mu + (x - t["mbar"]) * wide + (y - x) for x, y in v.values()] for k, v in both.items()}
        for k, v in both.items():                   # each member moved to the curve, then by its own window-to-night difference
            for m, z in zip(v, own[k]):
                moved.setdefault((k, m), []).append(z)
        off = sum(sum(abs(y - x) > DIFFER[0] for x, y in v.values()) / len(v) for v in both.values()) / 2
        chance.append(NormalDist(mu, sig).cdf(line) if off <= DIFFER[1] else _share(own, line))
        days.append({"date": d.isoformat(), "mu_k": round(mu, 2), "sigma_k": round(sig, 2), "blend_k": round(t["n50"], 2), "members_k": round(t["mbar"], 2)})
        if code or code_why:
            days[-1]["engine"] = code_why or "used"
        if off > DIFFER[1]:
            days[-1]["window_differs"] = round(off, 2)
            doubts.append("the window holds hours outside the tested ones that change the answer")
        if kind == "min" and prev is None:
            days[-1]["note"] = "the afternoon before isn't in this run of the Blend; a usual day's swing was used"
    v = {k: ext(x) for k, x in moved.items() if len(x) == len(ds)}
    src = {s: [x for (a, _), x in v.items() if a == s] for s in ("gefs", "ecmwf")}
    if min(len(x) for x in src.values()) < FEW:
        return None, "town temperature curve: too few members cover every day"
    if len(ds) == 1:
        F = chance[0]
    elif kind == "min":                         # any of several nights: nights taken as separate (Amendment 4)
        F = 1 - math.prod(1 - c for c in chance)
    else:                                       # any of several afternoons: each member's own hottest one
        F = _share(src, line)
    if len(ds) == 1 and "window_differs" not in days[0]:
        mu, sig = days[0]["mu_k"], days[0]["sigma_k"]
    else:
        mu = sum(sum(xs) / len(xs) for xs in src.values()) / 2
        sig = max(math.sqrt(sum(sum((x - mu) ** 2 for x in xs) / len(xs) for xs in src.values()) / 2 + KERNEL ** 2), 0.5)
    if kind == "min" and (_span(kind, ds[0], west)[0] - ev.start > SPARE or ev.end - _span(kind, ds[-1], west)[1] > SPARE):
        doubts.append("the test was the night's low, and this window is longer than the night")
    if len(ds) > 3:
        doubts.append("tested for up to three days together")
    if _untested(ev):
        doubts.append(_untested(ev))
    p = F if ev.op in ("<", "<=") else 1 - F
    return {"p": round(min(max(p, 0.0), 1.0), 4), "label": "uncalibrated" if doubts else "calibrated", "mu_k": round(mu, 2), "sigma_k": round(sig, 2),
            "line_k": round(line, 3), "days": days, "ground_m": g, "town": True, "fit": "config/town_temp_fit.json (level D2, reports/towns.md)"} \
        | ({"why_uncalibrated": sorted(set(doubts))} if doubts else {}), None


def _share(by: dict[str, list[float]], line: float) -> float:
    """The chance of `line` or lower, each family counting half."""
    return sum(NormalDist(0, KERNEL).cdf(line - x) / len(xs) / len(by) for xs in by.values() for x in xs)


def needs_blend(evs: list) -> list:
    """The events whose Blend windows must be read past the usual three days."""
    return [ev for ev in evs if ev.kind in ("temp_max", "temp_min") and wanted(ev) is None]
