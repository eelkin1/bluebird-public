"""Snow odds from the GEFS members for a snow-total event (level 3.5 long-range fix L1).

Window rule (native steps only, no interpolation): a 6-hour bucket counts when it lies inside
the window, with up to `slack_h` (3 h) allowed at each end; the buckets actually used are
reported. A window past the newest run's reach (240 h) is out of range: no number, a named gap.

    entry = snowens.event_entry(ev, now)        # {"p", "n", "init_utc", "used_start_utc", ...}
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import cards, config, ens, grib, net, point, tripgefs, tripnbm

PRODUCT = "GEFS members, snowfall = 6-h precipitation x snow fraction x 10 (JC-36 recipe), none in air above 3 C at both ends of a step"
PRODUCT_LIQUID = "GEFS members, 6-h precipitation summed over the window (rain and melted snow, JC-93)"


def _cfg() -> dict:
    return config.load("events")["snow_members"]


def buckets(init: datetime, start: datetime, end: datetime, bucket_h: int = 6, slack_h: float = 3,
            max_fhour: int = 240) -> list[int] | None:
    """Forecast hours f (multiples of bucket_h) whose bucket (f - bucket_h, f] fits the window
    within slack at each end; None if the window's end is past max_fhour."""
    lo = start - timedelta(hours=slack_h)
    hi = end + timedelta(hours=slack_h)
    need_end = (end - init).total_seconds() / 3600
    if need_end - slack_h > max_fhour:
        return None
    out = []
    f = bucket_h
    while f <= max_fhour:
        b0, b1 = init + timedelta(hours=f - bucket_h), init + timedelta(hours=f)
        if b0 >= lo and b1 <= hi:
            out.append(f)
        f += bucket_h
    return out


def totals(fields: dict[tuple, float], members: list[str], hours: list[int],
           liquid: bool = False) -> dict[str, float]:
    """fields[(member, f, "APCP"|"CSNOW")] -> member window snowfall (m), or with `liquid` the
    precipitation total (m of water, JC-93); a member missing any bucket is left out."""
    out = {}
    for m in members:
        try:
            out[m] = (sum(max(fields[(m, f, "APCP")], 0.0) / 1000.0 for f in hours) if liquid else
                      sum(tripgefs.snowfall_m(fields[(m, f, "APCP")], fields[(m, f, "CSNOW")]) for f in hours))
        except KeyError:
            continue
    return out


def share(tot: dict[str, float], ev) -> float | None:
    """Share of members whose window total meets the event (Event.hit: op and tolerance)."""
    if not tot:
        return None
    return sum(1 for v in tot.values() if ev.hit(v)) / len(tot)


def pull(lat: float, lon: float, start: datetime, end: datetime, now: datetime,
         idx_getter=None, msg_getter=None, exists=point.idx_exists,
         liquid: bool = False) -> tuple[dict | None, list[str]]:
    """Member window snowfall at a point from the newest GEFS cycle that reaches the window."""
    c = _cfg()
    src = ens._src("gefs")
    max_f = int(src["max_fhour"])
    init = ens.plan_cycle("gefs", now, end, exists=exists)
    if init is None:
        return None, [f"gefs snow: no available cycle reaches {end:%Y-%m-%dT%H}Z (the members run "
                      f"{max_f} h ahead)"]
    hours = buckets(init, start, end, int(c["bucket_h"]), float(c["slack_h"]), max_f)
    if not hours:
        return None, ["gefs snow: no whole 6-hour bucket fits the window"]
    get = idx_getter or (lambda u: net.default().get(u, None, cache=False))
    mems = tripgefs.members()
    files = [(m, f) for m in mems for f in hours]
    texts = grib.fetch_text_many([tripgefs.url(m, init, f) + ".idx" for m, f in files], int(c["workers"]),
                                 lambda u, r=None: tripgefs._safe(get, u))
    jobs = []
    for (m, f), t in zip(files, texts):
        ents = grib.parse_idx(t) if t else []
        for var, fc in tripgefs.labels(f).items():
            e = next((x for x in ents if x.var == var and x.level == "surface" and x.forecast == fc), None)
            if e is not None:
                jobs.append(((m, f, var), tripgefs.url(m, init, f), e))
    if not jobs:
        return None, [f"gefs snow: no APCP/CSNOW fields in the {init:%Y-%m-%dT%HZ} run"]
    msgs = grib.fetch_messages([(u, e) for _, u, e in jobs], int(c["workers"]),
                               msg_getter or (lambda u, r: net.default().get(u, r, cache=False)))
    pts = {"x": (lat, lon)}
    fields = {k: tripnbm.values(m, pts)["x"] for (k, _, _), m in zip(jobs, msgs)}
    if not liquid:
        from bb import warmsnow
        snowy = {(m, f, "x") for m in mems for f in hours if fields.get((m, f, "APCP"), 0) > 0 and fields.get((m, f, "CSNOW"), 0) > 0}
        for m, f, _ in warmsnow.steps(snowy, init, pts, get, msg_getter, int(c["workers"])):
            fields[(m, f, "CSNOW")] = 0.0
    tot = totals(fields, mems, hours, liquid)
    gaps = [] if len(tot) == len(mems) else [f"gefs snow: {len(mems) - len(tot)} of {len(mems)} members incomplete"]
    step = int(c["bucket_h"])
    by_bucket = {}                      # liquid per member per native bucket (m): rain timing, dry windows
    if liquid:
        for f in hours:
            by_bucket[str(f)] = {m: round(max(fields[(m, f, "APCP")], 0.0) / 1000.0, 6)
                                 for m in mems if (m, f, "APCP") in fields}
    return {"init_utc": cards.utc_text(init), "hours": hours, "totals_m": tot, "by_bucket_m": by_bucket,
            "used_start_utc": cards.utc_text(init + timedelta(hours=hours[0] - step)),
            "used_end_utc": cards.utc_text(init + timedelta(hours=hours[-1]))}, gaps


def split_end(now: datetime, start: datetime, tz: str, exists=point.idx_exists) -> datetime | None:
    """Where the members' reach ends for a window that runs past it: the last local midnight
    before the newest GEFS cycle's last hour (so the rest is whole local days for the history
    number), or None if that leaves less than a day of the window."""
    src = ens._src("gefs")
    probe_end = now + timedelta(hours=float(src["step_h"]))
    init = ens.plan_cycle("gefs", now, probe_end, exists=exists)
    if init is None:
        return None
    reach = (init + timedelta(hours=int(src["max_fhour"]))).astimezone(ZoneInfo(tz))
    cut = reach.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return cut if cut - start >= timedelta(days=1) else None


def event_entry(ev, now: datetime | None = None, tz: str = "America/New_York",
                **kw) -> tuple[dict | None, list[str]]:
    """See _entry; a precipitation total's gaps say "gefs precipitation", not "gefs snow"."""
    entry, gaps = _entry(ev, now, tz, **kw)
    if ev.kind == "precip_total":
        gaps = [g.replace("gefs snow:", "gefs precipitation:") for g in gaps]
    return entry, gaps


def _entry(ev, now: datetime | None = None, tz: str = "America/New_York",
           **kw) -> tuple[dict | None, list[str]]:
    """The baseline input for one snow_total (or precip_total, JC-93) event: p = share of members
    at or above the threshold.

    A window that runs past the members' reach is split (level 3.5 fix pass, JC-89): the members
    cover it up to `split_end_utc` and the entry says so; bb pull --full adds the history share
    for the rest and the baseline combines the two into one number for the whole window."""
    now = now or datetime.now(timezone.utc)
    kw.setdefault("liquid", ev.kind == "precip_total")
    raw, gaps = pull(ev.lat, ev.lon, ev.start, ev.end, now, **kw)
    cut = None
    if raw is None and gaps and "no available cycle reaches" in gaps[0] and _cfg().get("split", True):
        cut = split_end(now, ev.start, tz, kw.get("exists", point.idx_exists))
        if cut is not None:
            raw, g2 = pull(ev.lat, ev.lon, ev.start, cut, now, **kw)
            gaps = [f"gefs snow: members cover the window only to {cut:%Y-%m-%dT%H}Z (240 h reach); "
                    "past years cover the rest"] + g2
    if raw is None:
        return None, gaps
    p = share(raw["totals_m"], ev)
    if p is None:
        return None, gaps + ["gefs snow: no complete member"]
    vals = sorted(raw["totals_m"].values())

    def q(f: float) -> float:          # member quantile, nearest rank (no interpolation)
        return round(vals[min(len(vals) - 1, max(0, round(f * (len(vals) - 1))))], 5)
    return {"p": p, "n": len(raw["totals_m"]), "product": PRODUCT_LIQUID if kw["liquid"] else PRODUCT,
            "liquid": kw["liquid"], "total_p10_m": q(0.1), "total_p50_m": q(0.5), "total_p90_m": q(0.9),
            "init_utc": raw["init_utc"],
            "used_start_utc": raw["used_start_utc"], "used_end_utc": raw["used_end_utc"],
            "members_hit": sum(1 for v in raw["totals_m"].values() if ev.hit(v)),
            "max_member_m": round(max(raw["totals_m"].values()), 4),
            "split_end_utc": cards.utc_text(cut) if cut else None}, gaps
