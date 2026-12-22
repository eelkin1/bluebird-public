"""Rain over a window from NBM: chance of measurable rain and amount percentiles (level 4.4a seg 6).

NBM qmd files hold, per accumulation window ("18-24 hour acc fcst"), the probability of more than
0.254 mm (NWS "measurable", PoP) and QPF percentiles. This module reads NBM's own 6-hour buckets
that overlap an asked window; nothing is split or interpolated. When one NBM window (6, 12 or
24 h) matches the covered span exactly, its PoP is the window's chance of any rain. Otherwise the
chance is a range: at least the wettest bucket's PoP, at most the buckets' sum (NBM gives no joint
odds). The amount line sums bucket medians: a central figure, not the median of the total.
All values SI: metres of liquid, probabilities 0-1.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bb import config, grib, nbmwin

ACC = re.compile(r"^(\d+)-(\d+) hour acc fcst$")


def cfg() -> dict:
    return config.load("rain")["nbm"]


def _t(dt: datetime) -> str:
    return f"{dt:%Y-%m-%dT%H:%M:%SZ}"


def rain_windows(cycle: datetime, idx_by_fhour: dict[int, str], c: dict | None = None) -> list[dict]:
    """Every APCP window ending at its file's hour: start/end, hours, PoP entry, percentile entries."""
    c = c or cfg()
    want = {f"{p}% level": int(p) for p in c["percentiles"]}
    found: dict[tuple, dict] = {}
    for fh, text in sorted(idx_by_fhour.items()):
        for e in grib.parse_idx(text):
            m = ACC.match(e.forecast)
            if e.var != "APCP" or e.level != "surface" or not m:
                continue
            a, b = int(m.group(1)), int(m.group(2))
            if b != fh:
                continue
            w = found.setdefault((a, b), {"start_utc": _t(cycle + timedelta(hours=a)),
                                          "end_utc": _t(cycle + timedelta(hours=b)),
                                          "hours": b - a, "fhour": fh, "pop": None, "pcts": {}})
            if e.extra.split(":")[0] == c["pop_extra"] and w["pop"] is None:
                w["pop"] = e
            elif e.extra in want:
                w["pcts"].setdefault(want[e.extra], e)
    return sorted(found.values(), key=lambda w: (w["start_utc"], w["hours"]))


def tile(wins: list[dict], start: datetime, end: datetime, c: dict | None = None) -> tuple[list[dict], dict | None]:
    """NBM's native buckets that overlap [start, end), and the one window matching their span, if any."""
    c = c or cfg()
    s, e = _t(start), _t(end)
    n = len(c["percentiles"])
    buckets = [w for w in wins if w["hours"] == int(c["window_h"]) and w["pop"] is not None
               and len(w["pcts"]) == n and w["start_utc"] < e and w["end_utc"] > s]
    if not buckets:
        return [], None
    a, b = buckets[0]["start_utc"], buckets[-1]["end_utc"]
    exact = next((w for w in wins if w["start_utc"] == a and w["end_utc"] == b and w["pop"] is not None
                  and w["hours"] in [int(h) for h in c["exact_h"]]), None)
    return buckets, exact


def summarise(rows: list[dict], exact_pop: float | None) -> dict:
    """Chance of any measurable rain over the covered span, and the central amount."""
    pops = [r["pop"] for r in rows]
    # NBM blends each window separately, so a 12-hour PoP can sit below one of its own 6-hour
    # buckets; the span's chance can't be lower than its wettest bucket, so that is its floor.
    floor = max(pops) if pops else 0.0
    lo, hi = (max(exact_pop, floor),) * 2 if exact_pop is not None else (floor, min(1.0, sum(pops)))
    mid = sorted(rows[0]["qpf_m"], key=int)[len(rows[0]["qpf_m"]) // 2] if rows else None
    return {"any_rain_lo": round(lo, 4), "any_rain_hi": round(hi, 4), "exact": exact_pop is not None,
            "exact_window_pop": exact_pop,
            "median_key": mid, "sum_median_m": round(sum(r["qpf_m"][mid] for r in rows), 6) if rows else None,
            "wettest_bucket": max(rows, key=lambda r: r["pop"])["start_utc"] if rows else None}


def pull(place: dict, start: datetime, end: datetime, now: datetime, getter=grib.http_get,
         decode=grib.point_value, c: dict | None = None) -> dict:
    """{"cycle_utc", "buckets": [...], "summary", "covers": [a, b], "gaps"}. Never raises for missing data."""
    c = c or cfg()
    step = int(c["window_h"])
    gaps: list[str] = []
    for cyc in nbmwin.cycles(now - timedelta(seconds=float(c["latency_s"]))):
        # buckets (f - step, f] that overlap [start, end): start < f and f - step < end
        s_h, e_h = (start - cyc).total_seconds() / 3600, (end - cyc).total_seconds() / 3600
        fhours = [f for f in range(step, int(c["fhour_max"]) + 1, step) if s_h < f and f - step < e_h]
        if not fhours:
            gaps.append(f"nbm {cyc:%Y%m%d%H}: window outside the run's {c['fhour_max']} h")
            break
        try:
            texts = grib.fetch_text_many([nbmwin.qmd_url(cyc, f) + ".idx" for f in fhours],
                                         workers=int(c["workers"]), getter=getter)
        except Exception as exc:  # noqa: BLE001 - incomplete cycle: try the one before
            gaps.append(f"nbm {cyc:%Y%m%d%H}: {type(exc).__name__}"[:100])
            continue
        wins = rain_windows(cyc, dict(zip(fhours, texts)), c)
        buckets, exact = tile(wins, start, end, c)
        if not buckets:
            gaps.append(f"nbm {cyc:%Y%m%d%H}: no rain buckets in the window")
            continue
        pcts = [int(p) for p in c["percentiles"]]
        jobs = [(nbmwin.qmd_url(cyc, w["fhour"]), w["pop"]) for w in buckets]
        jobs += [(nbmwin.qmd_url(cyc, w["fhour"]), w["pcts"][p]) for w in buckets for p in pcts]
        if exact is not None and exact not in buckets:
            jobs.append((nbmwin.qmd_url(cyc, exact["fhour"]), exact["pop"]))
        try:
            msgs = grib.fetch_messages(jobs, workers=int(c["workers"]), getter=getter)
        except Exception as exc:  # noqa: BLE001
            return {"cycle_utc": _t(cyc), "buckets": [], "summary": None, "covers": None,
                    "gaps": gaps + [f"nbm messages: {type(exc).__name__}: {exc}"[:140]]}
        val = [decode(m, place["lat"], place["lon"]).value for m in msgs]
        nb = len(buckets)
        rows = []
        for i, w in enumerate(buckets):
            rows.append({"start_utc": w["start_utc"], "end_utc": w["end_utc"],
                         "pop": round(min(1.0, max(0.0, val[i] / 100.0)), 4),
                         "qpf_m": {str(p): round(max(0.0, val[nb + i * len(pcts) + k]) / 1000.0, 6)
                                   for k, p in enumerate(pcts)}})
        exact_pop = None
        if exact is not None:
            exact_pop = rows[0]["pop"] if exact in buckets else round(min(1.0, max(0.0, val[-1] / 100.0)), 4)
        summ = summarise(rows, exact_pop)
        return {"cycle_utc": _t(cyc), "buckets": rows, "summary": summ,
                "covers": [rows[0]["start_utc"], rows[-1]["end_utc"]], "gaps": [], "skipped": gaps,
                "native_step_h": step}
    return {"cycle_utc": None, "buckets": [], "summary": None, "covers": None, "gaps": gaps or ["nbm: no cycle answered"]}
