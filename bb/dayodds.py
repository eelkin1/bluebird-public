"""- **lows and highs, days 1 to 7, lower 48:** the town temperature curve (bb.townlive, scored on 750,000 forecasts of a town's low or high that it never saw);
- **to about day 10:** half the Blend's chance, half the three ensembles' shares;
- **after that, to day 15 or so:** the ensembles alone.

Values are read only at each model's own steps. Everything is one Open-Meteo request per ensemble and the Blend's day windows:
about 15 seconds, no Claude.

    rows, whole, gaps = dayodds.build(ev, tz, now)
    rows:  [{day, night, p, typical_k, sure, basis}]     # day: the local date; a night is named by its evening
    whole: the chance it happens on at least one of them
"""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from statistics import NormalDist, median
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from bb import config, events, snowfamilies

UTC = timezone.utc
KINDS = ("temp_min", "temp_max", "gust_max")
META = "https://ensemble-api.open-meteo.com/data/{}/static/meta.json"
HALF_F = 0.5 / 1.8          # thermometers are read in whole °F: "32 or lower" is anything under 32.5
ND = NormalDist()


def cfg() -> dict:
    return config.load("dayodds")


def usa(ev: events.Event) -> bool:
    from bb import usmap
    return usmap.state(ev.lat, ev.lon) is not None


# ----- the days ---------------------------------------------------------------------------------------------------------

def days(ev: events.Event, tz: str, now: datetime, us: bool) -> list[dict]:
    """[{date, day, start, end}]: the nights, afternoons or days whose middle is still ahead and inside the window. `date` is the
    one the window belongs to (a night's morning), `day` the one a person calls it by (a night's evening). A window too short to hold
    any middle ("tonight until midnight") gets the ones it touches."""
    c, z = cfg(), UTC if us else ZoneInfo(tz)
    (h0, long), (c0, c1) = (c["blend_windows"] if us else c["local_windows"])[ev.kind], (c["core"] if us else c["local_core"])[ev.kind]
    at = lambda d, h: datetime.combine(d, time(0), z).astimezone(UTC) + timedelta(hours=h)  # noqa: E731
    out, touch = [], []
    d, last = max(ev.start, now).astimezone(z).date() - timedelta(days=1), ev.end.astimezone(z).date() + timedelta(days=1)
    while d <= last:
        a, b = at(d, h0), at(d, h0 + long)
        row = {"date": d, "day": (d - timedelta(days=1) if ev.kind == "temp_min" else d).isoformat(), "start": a, "end": b}
        if at(d, c1) > now:
            if ev.start <= max(at(d, c0) + timedelta(hours=1), now) and at(d, c1) - timedelta(hours=2) <= ev.end:
                out.append(row)
            elif min(b, ev.end) - max(a, ev.start) >= timedelta(hours=3):
                touch.append(row)
        d += timedelta(days=1)
    return (out or touch)[: int(c["most_days"])]


# ----- the ensembles ----------------------------------------------------------------------------------------------------

def _hours(d: dict, key: str) -> tuple[dict[datetime, int], dict[str, list]]:
    h = d.get("hourly") or {}
    return ({datetime.fromisoformat(t).replace(tzinfo=UTC): i for i, t in enumerate(h.get("time") or [])},
            {k[len(key):] or "_control": v for k, v in h.items() if k.startswith(key)})


def own_steps(init: datetime, start: datetime, end: datetime, native: list) -> list[datetime] | None:
    """The model's own valid times inside [start, end]; None when the run stops before the end."""
    if init + timedelta(hours=native[-1][1]) < end:
        return None
    out, lead = [], 0
    for step, to in native:
        while lead + step <= to:
            lead += step
            t = init + timedelta(hours=lead)
            if start <= t <= end:
                out.append(t)
    return out


def family(name: str, f: dict, ev: events.Event, wins: list[dict], now: datetime, get, raw_ground: bool) -> tuple[dict, list[str]]:
    """{date: {member: K or m/s}} for one ensemble: each member's lowest, highest or gustiest own step in each window."""
    gust = ev.kind == "gust_max"
    key, meta = "wind_gusts_10m" if gust else "temperature_2m", META.format(f["meta"])
    before = snowfamilies._meta(meta, get)
    if before is None:
        return {}, [f"{name}: {snowfamilies.UNREADABLE}"]
    ahead = max(1, min(16, (wins[-1]["end"].date() - now.date()).days + 1))
    q = {"latitude": f"{ev.lat:.4f}", "longitude": f"{ev.lon:.4f}", "models": f["model"], "hourly": key, "timezone": "UTC", "past_days": 1, "forecast_days": ahead}
    if gust:
        q["wind_speed_unit"] = "ms"
    elif raw_ground:                    # the nearest square as it is: its difference from the town is corrected here
        q |= {"elevation": "nan", "cell_selection": "nearest"}
    times, cols = _hours(json.loads(get(f"{snowfamilies.URL}?{urlencode(q)}").decode()), key)
    if snowfamilies._meta(meta, get) != before:
        return {}, [f"{name}: Open-Meteo's run changed during the pull"]
    out: dict = {}
    for w in wins:
        ts = own_steps(before, max(w["start"], now - timedelta(hours=6)), w["end"], f["native"])
        if not ts or gust and snowfamilies._old_gusts(name, before, [(t, 0) for t in ts]):
            continue
        got = {}
        for m, v in cols.items():
            x = [v[times[t]] for t in ts if t in times and times[t] < len(v) and v[times[t]] is not None]
            if len(x) == len(ts):
                got[m] = (min(x) if ev.kind == "temp_min" else max(x)) + (0.0 if gust else 273.15)
        if len(got) >= int(cfg()["few"]):
            out[w["date"]] = got
    return out, [] if out else [f"{name}: its run reaches none of these days"]


# ----- the Blend and the town curve -------------------------------------------------------------------------------------

def blend(ev: events.Event, wins: list[dict], now: datetime, getter=None) -> tuple[dict, dict, str | None, list[str]]:
    """({date: percentiles}, {date: the afternoon before's middle}, run, gaps): the Blend's own window for each day it reaches."""
    from bb import grib, nbmwin
    c, base = cfg(), nbmwin._cfg()
    far = min(int(c["blend_hours"]), 6 * math.ceil(((wins[-1]["end"] - now).total_seconds() / 3600 + 18) / 6))
    place = [{"id": "x", "lat": ev.lat, "lon": ev.lon}]

    def one(kind: str, pcts: list[int]) -> dict:
        return nbmwin.pull(place, now, getter=getter or grib.http_get, cfg=base | {"fhour_max": max(far, 24), "kinds": [kind], "percentiles": pcts})
    jobs = [(ev.kind, list(c["blend_pcts"]))] + ([("temp_max", [50])] if ev.kind == "temp_min" else [])
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda j: one(*j), jobs))
    by = lambda r: {w["start_utc"]: w["pcts"] for w in (r["by_place"].get("x") or [])}  # noqa: E731
    mine, highs = by(got[0]), by(got[1]) if len(got) > 1 else {}
    txt = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    rows = {w["date"]: mine[txt(w["start"])] for w in wins if txt(w["start"]) in mine}
    before = {d: highs[k]["50"] for d in rows if (k := f"{d - timedelta(days=1)}T12:00:00Z") in highs}
    return rows, before, got[0]["cycle_utc"], got[0]["gaps"]


def curve(ev: events.Event, members: dict[str, dict], rows: dict, highs: dict, run: datetime, ground=None, now: datetime | None = None) -> tuple[dict, str | None]:
    """{date: (middle K, spread K)} from the tested town temperature curve, for the days it was tested on."""
    import numpy as np

    from bb import engine, townlive, towntemp
    kind = ev.kind[5:]
    if not townlive.cfg().get("enabled") or kind not in townlive._fit() or townlive.kville(ev.lat, ev.lon):
        return {}, None
    if set(members) != {"gefs", "ecmwf"}:
        return {}, "town temperature curve: a family of members is missing"
    try:
        g = (ground or townlive.ground)(round(ev.lat, 4), round(ev.lon, 4))
    except (OSError, ValueError, LookupError) as e:
        return {}, f"town temperature curve: no ground height ({type(e).__name__})"
    if g["blend"] is None or abs(g["blend"] - g["z"]) > 600 or abs((g["gefs"] + g["ecmwf"]) / 2 - g["z"]) > 1000:
        return {}, "town temperature curve: the models' ground is too far from the place's height"
    par, out, both = np.array(townlive._fit()[kind]["par"]), {}, {}
    for d in rows:
        by = {k: v[d] for k, v in members.items() if d in v}
        if len(by) == 2:
            both[d] = by
    for d, by in both.items():
        w = rows[d]
        t = townlive.terms(kind, d, by, {"pcts": w}, {"pcts": {"50": highs[d]}} if d in highs else None, g, run)
        if 0.4 <= t["lead"] <= 7.6:
            X, S, _ = towntemp.design({k: np.array([v], float) for k, v in t.items()}, kind)
            mu, sig = towntemp.curve(par, X, S)
            code = engine.temp(kind, ev.lat, ev.lon, d, now)[0] if now else None
            out[d] = code or (float(mu[0]), float(sig[0]))
    return out, None


# ----- one chance a day -------------------------------------------------------------------------------------------------

def line(ev: events.Event) -> float:
    """The threshold as a thermometer rounds it; a gust stays as asked."""
    f = (ev.threshold - 273.15) * 1.8 + 32
    if ev.kind == "gust_max" or abs(f - round(f)) > 0.02:
        return ev.threshold
    return ev.threshold + (HALF_F if ev.op in ("<=", ">") else -HALF_F)


def _side(ev: events.Event, below: float) -> float:
    return below if ev.op in ("<=", "<") else 1.0 - below


def chances(ev: events.Event, wins: list[dict], members: dict[str, dict], rows: dict, tested: dict, now: datetime) -> tuple[list[dict], float | None]:
    """Each day's chance and the chance of at least one, from {family: {date: {member: value}}}, the Blend and the curve."""
    from bb.baseline import cdf_from_percentiles
    c, x, temp = cfg(), line(ev), ev.kind != "gust_max"
    # the town's own middle: the curve's; where it stops, the Blend's plus how far the curve sat from it on the days they share
    off = [tested[d][0] - rows[d]["50"] for d in tested if d in rows]
    off = sum(off) / len(off) if off else 0.0
    middle = {d: tested[d][0] if d in tested else r["50"] + off for d, r in rows.items()} if temp else {}
    moved = {}
    for f, by in members.items():
        diff = [sum(v.values()) / len(v) - middle[d] for d, v in by.items() if d in middle]
        s = sum(diff) / len(diff) if diff else 0.0
        moved[f] = {d: {m: v - s for m, v in vs.items()} for d, vs in by.items()}
    out = []
    for w in wins:
        d, near = w["date"], w["date"] in rows or w["date"] in tested
        k = float(c["kernel_k"]["near" if near else "far"])
        have = {f: by[d] for f, by in moved.items() if d in by}
        votes = {f: _side(ev, sum(ND.cdf((x - v) / k) for v in vs.values()) / len(vs)) if temp else sum(ev.hit(v) for v in vs.values()) / len(vs) for f, vs in have.items()}
        ens = sum(votes.values()) / len(votes) if votes else None
        mid = median(m for vs in have.values() for m in [median(vs.values())]) if have else None
        if d in tested:
            p, basis, mid = _side(ev, NormalDist(*tested[d]).cdf(x)), "town curve", tested[d][0]
        else:
            b = cdf_from_percentiles(rows[d], x - (off if temp else 0.0)) if d in rows else None
            if b is not None:
                p, basis, mid = _side(ev, b), "Blend", rows[d]["50"] + (off if temp else 0.0)
                if ens is not None:
                    p, basis = (p + ens) / 2, "Blend and ensembles"
            elif ens is not None:
                p, basis = ens, "ensembles" if len(votes) > 1 else f"one ensemble ({next(iter(votes))})"
            else:
                continue
        ahead = (w["start"] - now).total_seconds() / 86400
        sure = "rough" if d not in rows and len(votes) < 2 else "good" if ahead <= c["sure_days"]["good"] else "fair" if ahead <= c["sure_days"]["fair"] else "rough"
        out.append({"day": w["day"], "night": ev.kind == "temp_min", "p": round(min(max(p, 0.0), 1.0), 4), "sure": sure, "basis": basis,
                    **({"typical_k": round(mid, 2)} if temp else {"typical_ms": round(mid, 2)}), "votes": {f: round(v, 4) for f, v in votes.items()}, "date": d})
    return out, at_least_one(ev, out, members)


def at_least_one(ev: events.Event, out: list[dict], members: dict[str, dict]) -> float | None:
    """The chance of any of the days. Cold nights come in runs, so days aren't independent: each member takes its own rank among
    its fellows each day, and has the day when that rank is inside the day's chance. The ensembles count equally."""
    if not out:
        return None
    ps, shares = {r["date"]: r["p"] for r in out}, []
    for by in members.values():
        hit: dict[str, bool] = {}
        for d, vs in by.items():
            if d not in ps:
                continue
            order = sorted(vs, key=vs.get, reverse=ev.op in (">=", ">"))
            for i, m in enumerate(order):
                hit[m] = hit.get(m, False) or (i + 0.5) / len(order) < ps[d]
        if hit:
            shares.append(sum(hit.values()) / len(hit))
    top = max(ps.values())
    return round(max(top, sum(shares) / len(shares)) if shares else 1 - math.prod(1 - p for p in ps.values()), 4)


def build(ev: events.Event, tz: str, now: datetime, get=None, getter=None, ground=None) -> tuple[list[dict], float | None, list[str]]:
    """Every day's chance. A source that fails is a named gap and the others answer."""
    if ev.kind not in KINDS:
        return [], None, []
    us, get, c = usa(ev), get or snowfamilies._get, cfg()
    wins = days(ev, tz, now, us)
    if not wins:
        return [], None, ["day by day: none of these days is within reach"]
    gaps: list[str] = []
    with ThreadPoolExecutor(6) as pool:
        fams = {f: v for f, v in c["families"].items() if ev.kind != "gust_max" or v["gusts"]}
        asks = {f: pool.submit(family, f, v, ev, wins, now, get, us) for f, v in fams.items()}
        if us and ev.kind != "gust_max":
            asks["curve"] = pool.submit(family, "noaa", c["curve_family"], ev, [w for w in wins if w["end"] - now < timedelta(days=9)] or wins[:1], now, get, True)
        nb = pool.submit(blend, ev, wins, now, getter) if us else None
        got = {}
        for f, j in asks.items():
            try:
                got[f], g = j.result()
            except Exception as x:  # noqa: BLE001
                got[f], g = {}, [f"{f}: {type(x).__name__}: {x}"[:140]]
            gaps += g
        rows, highs, cycle = {}, {}, None
        if nb:
            try:
                rows, highs, cycle, g = nb.result()
            except Exception as x:  # noqa: BLE001
                g = [f"Blend: {type(x).__name__}: {x}"[:140]]
            gaps += g
    first = got.pop("curve", {})
    members = {f: v for f, v in got.items() if v}
    tested = {}
    if rows and first and cycle and members.get("ecmwf"):
        try:
            tested, why = curve(ev, {"gefs": first, "ecmwf": members["ecmwf"]}, rows, highs, datetime.fromisoformat(cycle.replace("Z", "+00:00")), ground, now)
        except Exception as x:  # noqa: BLE001
            why = f"town temperature curve: {type(x).__name__}: {x}"[:140]
        gaps += [why] if why else []
    out, whole = chances(ev, wins, members, rows, tested, now)
    if out and len(out) < len(wins):
        gaps.append(f"day by day: nothing reaches past {out[-1]['day']}")
    for r in out:
        r.pop("date")
    return out, whole, gaps
