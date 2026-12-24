"""A trip's snow as 20 futures, and its timing as a band (step 1 F4 preview; the study's "amounts as 20 dots, times
as a band", bluebird-direction.md A1).

Source: Open-Meteo's ECMWF ensemble (51 members) snowfall at the point, as Open-Meteo derives it from the model.
- Each member's total over the window is summed from its own steps (nothing interpolated).
- The 20 dots are 20 of those member totals: sorted, the member at rank floor((i + 0.5) / 20 * n) for i = 0..19,
  so every dot is a real member's total, never a blend of two.
- The band: for each of the model's 3-hour windows, the share of members with any snow (>= 0.1 cm) in it.
- Amounts are stored in metres (SI); the page shows inches.
This preview card is labelled as such. The real feature reads the desk's own totals and snow ratio (plan item A1).
"""

from __future__ import annotations

import argparse
import json
import urllib.parse
from datetime import datetime, timedelta, timezone

from bb import omline

URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
ANY_SNOW_CM = 0.1


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def url(lat: float, lon: float, days: int) -> str:
    q = {"latitude": lat, "longitude": lon, "hourly": "snowfall", "models": "ecmwf_ifs025", "forecast_days": days,
         "timezone": "GMT", "timeformat": "unixtime"}
    return URL + "?" + urllib.parse.urlencode(q)


def members(d: dict) -> dict[str, list[tuple[int, float | None]]]:
    h = d["hourly"]
    t = h["time"]
    return {k: list(zip(t, h[k])) for k in h if k.startswith("snowfall")}


def twenty(totals: list[float]) -> list[float]:
    s = sorted(totals)
    n = len(s)
    return [s[min(n - 1, int((i + 0.5) / 20 * n))] for i in range(20)]


ORDER = ("noaa", "ecmwf", "canada")


def pooled(members: dict, line_m: float) -> dict | None:
    """Step 3 C2 (trip card picture A1): 20 dots from the three ensembles the trip number is counted from, one equal
    share each (7, 7, 6 by ORDER; a missing centre's share goes to the others), each dot a real member's stay total at
    an even rank within its own ensemble. -> {dots_m (sorted), at_or_above, families} or None."""
    fams = [c for c in ORDER if members.get(c)] + sorted(c for c in members if c not in ORDER and members.get(c))
    if not fams:
        return None
    base, extra = divmod(20, len(fams))
    dots = []
    for i, c in enumerate(fams):
        k = base + (1 if i < extra else 0)
        s = sorted(float(v) for v in members[c])
        dots += [s[min(len(s) - 1, int((j + 0.5) / k * len(s)))] for j in range(k)]
    dots.sort()
    return {"dots_m": [round(x, 4) for x in dots], "line_m": line_m,
            "at_or_above": sum(1 for x in dots if x >= line_m - 1e-9), "families": fams}


def by_model(members: dict, line_m: float, beside: dict | None = None) -> list[dict]:
    """Step 4 V4: the same stay, one row an ensemble: ten real member totals at even ranks and the share of all its
    members at or above the line. `beside`: ensembles shown after them and counted in no number (`beside` on their row)."""
    out = []
    for c, vs in [(c, members[c]) for c in ORDER if members.get(c)] + [(c, v) for c, v in sorted((beside or {}).items()) if v]:
        s = sorted(float(v) for v in vs)
        out.append({"centre": c, "dots_m": [round(s[min(len(s) - 1, int((j + 0.5) / 10 * len(s)))], 4) for j in range(10)],
                    "share": round(sum(v >= line_m - 1e-9 for v in s) / len(s), 3)}
                   | ({"beside": True} if c not in members else {}))
    return out


SLOT_H = 3
EARLIEST_SHARE = 0.10        # "earliest reasonable start": the time by which 1 future in 10 has snow falling
LIKELY_SHARE = 0.5


def _utc(s: str) -> datetime:
    return _t(s)


def _txt(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%MZ")


def band_pooled(timing: dict) -> dict | None:
    """Step 3 C2 (study A1, "times as a band ... the earliest-reasonable start marked"): when snow falls over the stay,
    from the three ensembles the trip number counts, one equal share each (each member 1/(families x members)).
    `timing` is {centre: snowfamilies.member_timing}. Each model block is read whole: a 6-hour block (ECMWF past
    144 h) counts for both 3-hour slots inside it, never split by hours.
    -> {band: [{start_utc, end_utc, share}], earliest_utc, likely_utc, snow_share, families} or None.
      share        weighted share of futures with snow falling in that 3-hour slot;
      earliest_utc the slot start by which 10% of futures (weighted) have had snow start;
      likely_utc   the same for half of futures (None when fewer than half ever snow);
      snow_share   weighted share of futures with any snow falling in the stay."""
    fams = [c for c in ORDER if (timing.get(c) or {}).get("n")] + \
        sorted(c for c in timing if c not in ORDER and (timing.get(c) or {}).get("n"))
    if not fams:
        return None
    slots: dict[datetime, float] = {}
    starts: list[tuple[datetime, float]] = []
    snow = 0.0
    for c in fams:
        t = timing[c]
        blocks = [(_utc(a), _utc(b)) for a, b in t["blocks"]]
        w = 1.0 / (len(fams) * t["n"])
        for a, b in blocks:                               # every slot the window covers, even with no snow
            x = a
            while x < b:
                slots.setdefault(x, 0.0)
                x += timedelta(hours=SLOT_H)
        for idx in t["falling"].values():
            if not idx:
                continue
            snow += w
            starts.append((blocks[min(idx)][0], w))
            for j in idx:
                a, b = blocks[j]
                x = a
                while x < b:
                    slots[x] = slots.get(x, 0.0) + w
                    x += timedelta(hours=SLOT_H)

    def by(share: float) -> str | None:
        acc = 0.0
        for t, w in sorted(starts):
            acc += w
            if acc >= share - 1e-9:
                return _txt(t)
        return None
    band = [{"start_utc": _txt(t), "end_utc": _txt(t + timedelta(hours=SLOT_H)), "share": round(min(v, 1.0), 3)}
            for t, v in sorted(slots.items())]
    return {"band": band, "earliest_utc": by(EARLIEST_SHARE), "likely_utc": by(LIKELY_SHARE),
            "snow_share": round(snow, 3), "families": fams}


def inch_pooled(timing: dict | None, now: datetime, line_m: float = 0.0254) -> dict | None:
    """"""
    from bb import planpush
    fams = [c for c, t in sorted((timing or {}).items()) if t.get("n") and t.get("mm")]
    if not fams or len(fams) < len([t for t in timing.values() if t.get("n")]):
        return None
    lines = {g: planpush.group_line(g) * 1000.0 for g in ("snow", "snow_major")}
    at: list[tuple[datetime, float]] = []
    fallen, ahead = 0.0, dict.fromkeys(lines, 0.0)
    for c in fams:
        t = timing[c]
        ends = [_utc(b) for _, b in t["blocks"]]
        w = 1.0 / (len(fams) * t["n"])
        for m, idx in t["falling"].items():
            tot = left = 0.0
            reached = None
            for j, v in zip(idx, t["mm"][m]):
                tot += v
                left += v if ends[j] > now else 0.0
                if reached is None and tot >= line_m * 1000.0 - 0.05:
                    reached = ends[j]
            if reached:
                at.append((reached, w))
                fallen += w if reached <= now else 0.0
            for g, x in lines.items():
                ahead[g] += w if left >= x - 0.05 else 0.0
    acc, likely = 0.0, None
    for x, w in sorted(at):
        acc += w
        if acc >= LIKELY_SHARE - 1e-9:
            likely = _txt(x)
            break
    return {"likely_utc": likely, "fallen": round(fallen, 3), "ahead": {g: round(v, 3) for g, v in ahead.items()}}


def build(d: dict, start: datetime, end: datetime, plan: str, line_m: float = 0.0254, step_h: int = 3) -> dict:
    ms = members(d)
    s0, e0 = start.timestamp(), end.timestamp()
    totals, wins = [], {}
    for series in ms.values():
        tot = 0.0
        for t, v in series:
            # an amount at time t is the snow that fell in the hour ending at t
            if v is None or not (s0 < t <= e0):
                continue
            tot += v
            w = int((t - 1) // (step_h * 3600)) * step_h * 3600
            wins.setdefault(w, []).append(v)
        totals.append(tot / 100.0)
    n = len(totals)
    band = []
    for w in sorted(wins):
        per = {}
        for name, series in ms.items():
            per[name] = sum(v for t, v in series if v is not None and w < t <= w + step_h * 3600 and s0 < t <= e0)
        frac = sum(1 for v in per.values() if v >= ANY_SNOW_CM) / n
        band.append({"start_utc": datetime.fromtimestamp(w, timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
                     "end_utc": datetime.fromtimestamp(w + step_h * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
                     "share": round(frac, 3)})
    dots = twenty(totals)
    return {
        "card_id": f"preview/{plan}/dots",
        "issued_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": {
            "plan_id": plan, "preview": True,
            "source": "Open-Meteo, ECMWF ensemble snowfall", "members": n,
            "window": {"start_utc": start.strftime("%Y-%m-%dT%H:%MZ"), "end_utc": end.strftime("%Y-%m-%dT%H:%MZ")},
            "dots_m": [round(x, 4) for x in dots], "line_m": line_m,
            "at_or_above": sum(1 for x in dots if x >= line_m),
            "members_at_or_above": sum(1 for x in totals if x >= line_m),
            "band": [b for b in band if b["share"] > 0],
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.dots")
    for a in ("--plan", "--start", "--end", "--out"):
        ap.add_argument(a, required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    a = ap.parse_args(argv)
    start, end = _t(a.start), _t(a.end)
    days = max(2, min(15, (end - datetime.now(timezone.utc)).days + 2))
    d = json.loads(omline.get(url(a.lat, a.lon, days)).decode())
    card = build(d, start, end, a.plan)
    with open(a.out, "w") as f:
        json.dump(card, f)
    p = card["payload"]
    print(f"{p['members']} members; {p['at_or_above']} of 20 dots at or above the line; {len(p['band'])} snowy windows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
