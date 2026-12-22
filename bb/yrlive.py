"""The fitted blend F live (level 4.4a segment 10; ops/prereg/4.4a-yearround.md section 6, JC-161).

Where T2 shipped (config/yearround_fit.json: KBOS daily highs and lows, KRDU daily highs Mar-Nov),
a daily high or low event at lead 1-2 gets F's chance instead of the uncalibrated G, labelled
"calibrated". F reads what it was fitted on: GEFS and ECMWF members (one vote per centre), NBM's own
MaxT/MinT window for the day, and WeatherNext's 0.1° grid hours. Anything missing, or an event outside
the valid range, leaves G as it is and says why.
"""

from __future__ import annotations

import contextvars
import dataclasses
import json
import math
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist
from zoneinfo import ZoneInfo

from bb import config, events, validity, yrframe

LST = timedelta(hours=5)
Z90 = 2.563
CALENDAR_SLACK = timedelta(hours=1)          # an EDT midnight-to-midnight day is 1 h off the LST day


def fits() -> dict:
    p = config.ROOT / "config" / "yearround_fit.json"
    return json.loads(p.read_text()) if p.exists() else {}


def station_of(ev: events.Event) -> str | None:
    v = config.load("yearround")["valid"]
    places = config.load("places")["places"]
    near = float(v["near_deg"])
    for name in v["places"]:
        p = places[name]
        if abs(p["lat"] - ev.lat) <= near and abs(p["lon"] - ev.lon) <= near:
            return name.upper()
    return None


def lst_day(ev: events.Event) -> date | None:
    """The climate day the event is, if its window is a calendar day (LST, or local midnight in EDT)."""
    d = (ev.start - LST + CALENDAR_SLACK).date()
    s = datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + LST
    if abs(ev.start - s) <= CALENDAR_SLACK and abs(ev.end - (s + timedelta(days=1))) <= CALENDAR_SLACK:
        return d
    return None


# When the question was asked (the case's asked_utc): bb.baseline and bb.assemble set it for the case they work on.
ASKED: contextvars.ContextVar[datetime | None] = contextvars.ContextVar("yrlive_asked", default=None)

LEAD_BAND_H = (11.0, 54.0)


def f_entry(ev: events.Event, paths: list[events.MemberPath], nbm_day: dict | None, wn3: dict | None,
            fit_table: dict | None = None, now: datetime | None = None) -> tuple[dict | None, str | None]:
    """(F's entry, None) or (None, why G stays)."""
    if ev.kind not in ("temp_max", "temp_min"):
        return None, None
    st = station_of(ev)
    if st is None:
        return None, None
    ft = (fit_table if fit_table is not None else fits()).get(f"{st} {ev.kind}")
    if not ft:
        return None, f"fitted blend: not shipped for {st} {ev.kind} (T2)"
    D = lst_day(ev)
    if D is None:
        return None, "fitted blend: the window isn't a calendar day"
    season = yrframe.season(D)
    vs = ft.get("valid_season", "any")
    in_valid = validity.in_season(vs, D.month, D.day)
    if not in_valid and not ft.get("show_outside_valid"):
        return None, f"fitted blend: {D:%d %b} is outside its valid range at {st}"
    if in_valid and season not in ft["seasons"]:
        return None, f"fitted blend: {season} didn't pass at {st} (T2 season guard)"
    now = now or ASKED.get() or datetime.now(timezone.utc)
    lead = (D - now.astimezone(ZoneInfo(config.load("yearround")["valid"]["tz"])).date()).days
    if lead not in (1, 2):
        return None, f"fitted blend: tested for tomorrow and the day after only (this is day {lead})"
    s = datetime(D.year, D.month, D.day, tzinfo=timezone.utc) + LST
    day = events.Event(ev.id, ev.kind, ev.op, ev.threshold, s, s + timedelta(days=1), ev.lat, ev.lon, ev.place)
    by: dict[str, list[float]] = {}
    inits = []
    for p in paths:
        if p.source not in ("gefs", "ecmwf"):
            continue                              # fitted without GEPS (amendment 1)
        p = dataclasses.replace(p, periods=[q for q in p.periods if q.stat != "max"])
        v = events.member_value(p, day)
        if v is not None:
            by.setdefault(p.source, []).append(v)
            inits.append(p.init)
    if "gefs" not in by:
        return None, "fitted blend: no GEFS members for the day"
    lead_h = (s - max(inits)).total_seconds() / 3600
    if not LEAD_BAND_H[0] <= lead_h <= LEAD_BAND_H[1]:
        return None, (f"fitted blend: the members' newest run is {lead_h:.0f} h before the day starts; "
                      f"tested {LEAD_BAND_H[0]:.0f}-{LEAD_BAND_H[1]:.0f} h")
    if not nbm_day or not all(k in nbm_day.get("pcts", {}) for k in ("10", "50", "90")):
        return None, "fitted blend: no NBM MaxT/MinT window for the day"
    hrs = (wn3 or {}).get("grid_hourly")
    if not hrs or len(hrs) < 20:
        return None, "fitted blend: no WeatherNext 0.1° grid hours for the day"
    w = 1 / len(by)
    mbar = sum(w * sum(v) / len(v) for v in by.values())
    msd = math.sqrt(sum(w * (sum((x - sum(v) / len(v)) ** 2 for x in v) / len(v) + (sum(v) / len(v) - mbar) ** 2)
                        for v in by.values()))
    ext = max if ev.kind == "temp_max" else min
    w10, w50, w90 = (ext(h[i] for h in hrs) for i in range(3))
    n = nbm_day["pcts"]
    nsd, wsd = (float(n["90"]) - float(n["10"])) / Z90, (w90 - w10) / Z90
    sp = max(math.sqrt((msd ** 2 + nsd ** 2 + wsd ** 2) / 3), 1e-3)
    b = ft["b"]
    mu = ft["a_season"][season] + b["members"] * mbar + b["nbm"] * float(n["50"]) + b["wn3"] * w50
    floor = float(config.load("yearround")["fit"]["sigma_floor_k"])
    sig = max(math.exp(ft["c"] + ft["d"] * math.log(sp) + ft["e"] * (1 if lead == 2 else 0)), floor)
    F = NormalDist(mu, sig).cdf(ev.threshold)
    p = F if ev.op in ("<", "<=") else 1 - F
    return {"p": round(min(max(p, 0.0), 1.0), 4), "label": "calibrated" if in_valid else "uncalibrated", "mu_k": round(mu, 2), "sigma_k": round(sig, 2), "lead_day": lead,
            "season": season, "station": st, "climate_day": D.isoformat(), "centres": sorted(by),
            "nbm_product": nbm_day.get("product"), "wn3_grid_init_utc": (wn3 or {}).get("grid_init_utc"),
            "fit": "config/yearround_fit.json (T2, reports/yearround_t2.md)"}, None


def nbm_day_entry(ev: events.Event, rows: list[dict]) -> dict | None:
    """NBM's own MaxT (12Z-06Z) or MinT (00Z-18Z) window for the event's climate day, as fitted."""
    D = lst_day(ev) if ev.kind in ("temp_max", "temp_min") else None
    if D is None:
        return None
    start = f"{D.isoformat()}T{'12' if ev.kind == 'temp_max' else '00'}:00:00Z"
    w = next((r for r in rows if r.get("kind") == ev.kind and r.get("start_utc") == start), None)
    return None if w is None else {k: w[k] for k in ("product", "cycle_utc", "start_utc", "end_utc", "pcts")}


def set_asked(q: dict) -> None:
    t = q.get("asked_utc")
    ASKED.set(datetime.fromisoformat(t.replace("Z", "+00:00")) if t else None)


def high_shift(ev: events.Event, now: datetime | None = None) -> tuple[dict[str, float] | None, str | None]:
    """Level 5.3 R2 (JC-187): ({source: bias K}, None) to subtract from each centre's members' day high
    before G counts them, or (None, why not). Only climate-day highs at the stations and seasons that
    passed, days 1-2 by the calendar; never in KRDU's not-independent window."""
    if ev.kind != "temp_max":
        return None, None
    hb = config.load("yearround").get("high_bias") or {}
    st = station_of(ev)
    if st is None or st not in hb:
        return None, None
    D = lst_day(ev)
    if D is None:
        return None, None
    if yrframe.not_independent(st, D):
        return None, None
    now = now or ASKED.get() or datetime.now(timezone.utc)
    lead = (D - now.astimezone(ZoneInfo(config.load("yearround")["valid"]["tz"])).date()).days
    if lead not in hb.get("leads_days", [1, 2]):
        return None, None
    season = yrframe.season(D)
    by = {src: float(v[season]) for src, v in hb[st].items() if isinstance(v, dict) and season in v}
    if not by:
        return None, None
    return by, (f"centre high bias removed ({st} {season}): "
                + ", ".join(f"{s} {b * 1.8:+.1f} °F" for s, b in sorted(by.items())))
