"""The chance of a thunderstorm at a point over an asked window, from the National Blend (step 4 W1).

NBM core files carry `TSTM`: the chance of a thunderstorm in 1, 3, 6 and 12-hour windows. An asked window is
answered from NBM's own windows and nothing is interpolated:

- one NBM window equal to the asked window: its chance;
- otherwise the fewest back-to-back windows that make it up exactly, joined;
- otherwise the ones that cover it with the least to spare (the record then says it covers more than was asked).

Joining (config/thunder.yaml `join`, tested in reports/thunder.md): "independent" is 1 minus the product of the
misses, "largest" the biggest one. Either way the answer can't be below any window inside the span, nor above a
window that contains it. NBM's thunder covers an area around the point, so on its own it runs high for the point
itself. Where a correction was tested (`correction`), each 6-hour window is corrected before joining; a shorter window
is scaled by the same ratio as the 6-hour window it sits in. The label is "calibrated" only for what was shown to work
(`tested`): one or both of the tested 6-hour windows, at the places that beat the usual rate on their own. NBM's
12-hour windows are not used, because the correction was not tested on them.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

from bb import config, grib, nbmwin

ACC = re.compile(r"^(\d+)-(\d+) hour acc fcst$")


def cfg() -> dict:
    return config.load("thunder")


def _t(dt: datetime) -> str:
    return f"{dt:%Y-%m-%dT%H:%M:%SZ}"


def core_url(cycle: datetime, fhour: int) -> str:
    m = config.load("models")
    return f"{m['nbm']['bucket']}/" + m["nbm_core_path"].format(ymd=f"{cycle:%Y%m%d}", hh=f"{cycle:%H}",
                                                                fff=f"{fhour:03d}")


def fhours(a_h: float, b_h: float, c: dict) -> list[int]:
    """The files whose windows can touch hours (a_h, b_h] of a run, and those that can contain it."""
    out = [f for f in range(1, int(c["hourly_to_h"]) + 1)]
    out += list(range(int(c["hourly_to_h"]) + 3, int(c["three_hourly_to_h"]) + 1, 3))
    top = max(int(w) for w in c["widths_h"])
    # past b_h only the 6-hourly ends matter: 6 and 12-hour windows end there
    return [f for f in out if a_h < f <= b_h or (b_h < f < b_h + top and f % 3 == 0)]


def windows(idx_by_fhour: dict[int, str], c: dict) -> dict[tuple[int, int], grib.IdxEntry]:
    out: dict[tuple[int, int], grib.IdxEntry] = {}
    for fh, text in sorted(idx_by_fhour.items()):
        for e in grib.parse_idx(text):
            m = ACC.match(e.forecast)
            if e.var == c["var"] and m and e.extra.startswith(c["extra"]) and int(m.group(2)) == fh \
                    and fh - int(m.group(1)) in c["widths_h"]:
                out.setdefault((int(m.group(1)), fh), e)
    return out


def cover(wins, a: float, b: float) -> list[tuple[int, int]]:
    """The back-to-back windows that answer (a, b]: least time outside what was asked, then the fewest windows (each
    join adds error, so long windows beat many short ones)."""
    best: dict[int, tuple[float, int, list]] = {}      # end hour: (hours covered before a, windows used, path)
    for t in sorted(wins, key=lambda t: (t[1], t[0])):
        if t[1] <= a or t[0] >= b:
            continue
        options = [(a - t[0], 1, [t])] if t[0] <= a else []
        if t[0] in best:
            early, n, path = best[t[0]]
            options.append((early, n + 1, path + [t]))
        for o in options:
            if t[1] not in best or o[:2] < best[t[1]][:2]:
                best[t[1]] = o
    done = [(early + end - b, n, path) for end, (early, n, path) in best.items() if end >= b]
    return min(done, key=lambda x: x[:2])[2] if done else []


def correction(lat: float, lon: float, when: datetime, c: dict | None = None) -> dict | None:
    """{a, b} where the tested correction applies (place and season), else None."""
    k = (c or cfg()).get("correction")
    if not k or not k.get("enabled"):
        return None
    from bb import validity
    ok, _ = validity.check(k["valid"], lat=lat, lon=lon, start=when)
    return {"a": float(k["a"]), "b": float(k["b"])} if ok else None


def reaches(end: datetime, now: datetime, c: dict | None = None) -> bool:
    """Is a window ending then close enough to ask about? Counted from now, whatever the age of the run that answers;
    bb.morningbrief asks this before it frames a storm question."""
    return end - now <= timedelta(days=float((c or cfg())["reach_days"]))


def is_tested(lat: float, lon: float, starts: list[datetime], c: dict) -> bool:
    """Every window starts at an hour the test covered, at a place it was shown for (config `tested`)."""
    from bb import validity
    t = c.get("tested")
    return bool(t) and all(s.hour in t["starts_utc"] and validity.check(t["valid"], lat=lat, lon=lon, start=s)[0] for s in starts)


def corrected(p: float, k: dict | None) -> float:
    if not k:
        return p
    q = min(max(p, 0.005), 0.995)
    return 1 / (1 + math.exp(-(k["a"] + k["b"] * math.log(q / (1 - q)))))


def corrected_all(raw: dict[tuple[int, int], float], k: dict | None) -> dict[tuple[int, int], float]:
    """Every window corrected: a 6-hour one directly, a shorter one by the ratio its own 6-hour window moved."""
    if not k:
        return dict(raw)
    six = {t: corrected(p, k) for t, p in raw.items() if t[1] - t[0] == 6}
    out = {}
    for t, p in raw.items():
        home = next((s for s in six if s[0] <= t[0] and t[1] <= s[1]), None)
        out[t] = six[t] if t in six else p * six[home] / raw[home] if home and raw[home] > 0 else corrected(p, k)
        out[t] = min(1.0, out[t])
    return out


def join(ps: list[float], how: str) -> float:
    return max(ps) if how == "largest" else 1 - math.prod(1 - p for p in ps)


def pull(lat: float, lon: float, start: datetime, end: datetime, now: datetime, getter=grib.http_get,
         decode=grib.point_value, c: dict | None = None, tile_h: int | None = None) -> dict:
    """tile_h: answer in windows of this length (the storm timeline). {p, p_nbm, label, product, cycle_utc, start_utc, end_utc, windows: [...], exact, gaps}. p None: no number."""
    full = c or cfg()
    n = full["nbm"]
    out: dict = {"p": None, "gaps": []}
    if end <= now:
        return out | {"gaps": ["thunder: the window has ended"]}
    if not reaches(end, now, full):
        return out | {"gaps": [f"thunder: ends past the {full['reach_days']} days NBM's thunder chance was tested to"]}
    start = max(start, now.replace(minute=0, second=0, microsecond=0))   # only what is left of the window
    end = end if end == end.replace(minute=0, second=0, microsecond=0) else \
        end.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    start = start.replace(minute=0, second=0, microsecond=0)
    gaps: list[str] = []
    for cyc in nbmwin.cycles(now - timedelta(seconds=float(n["latency_s"]))):
        a, b = (start - cyc).total_seconds() / 3600, (end - cyc).total_seconds() / 3600
        fhs = fhours(a, b, n)
        try:
            texts = grib.fetch_text_many([core_url(cyc, f) + ".idx" for f in fhs], workers=int(n["workers"]), getter=getter)
            wins = windows(dict(zip(fhs, texts)), n)
            use = cover([t for t in wins if tile_h is None or t[1] - t[0] == tile_h], a, b)
            if not use:
                gaps.append(f"nbm {cyc:%Y%m%d%H}: no thunder windows cover the time asked")
                continue
            lo, hi = use[0][0], use[-1][1]
            inside = [t for t in wins if lo <= t[0] and t[1] <= hi and t not in use and t[1] - t[0] >= 3]
            over = [t for t in wins if t[0] <= lo and t[1] >= hi and t not in use]
            homes = [t for t in wins if t[1] - t[0] == 6 and any(t[0] <= u[0] and u[1] <= t[1] for u in use)]
            want = list(dict.fromkeys(use + inside + over + homes))
            msgs = grib.fetch_messages([(core_url(cyc, t[1]), wins[t]) for t in want], workers=int(n["workers"]), getter=getter)
        except Exception as exc:  # noqa: BLE001 - incomplete or unreachable run: the one before
            gaps.append(f"nbm {cyc:%Y%m%d%H}: {type(exc).__name__}"[:100])
            continue
        raw = {t: min(1.0, max(0.0, decode(m, lat, lon).value / 100)) for t, m in zip(want, msgs)}
        k = correction(lat, lon, start, full)
        fix = corrected_all(raw, k)

        def joined(v: dict) -> float:
            p = join([v[t] for t in use], full["join"])
            p = max([p] + [v[t] for t in inside])
            return round(min([p] + [v[t] for t in over]), 4)
        tested = k is not None and lo == a and hi == b and len(use) <= 2 and all(t[1] - t[0] == 6 for t in use) \
            and is_tested(lat, lon, [cyc + timedelta(hours=t[0]) for t in use], full)
        rows = [{"start_utc": _t(cyc + timedelta(hours=t[0])), "end_utc": _t(cyc + timedelta(hours=t[1])),
                 "p": round(fix[t], 4), "p_nbm": round(raw[t], 4)} for t in use]
        return {"p": joined(fix), "p_nbm": joined(raw), "label": "calibrated" if tested else "uncalibrated", "corrected": k is not None,
                "product": f"NBM core {cyc:%Y%m%d %H}Z thunder", "cycle_utc": _t(cyc),
                "start_utc": rows[0]["start_utc"], "end_utc": rows[-1]["end_utc"], "windows": rows,
                "exact": lo == a and hi == b, "asked": [_t(start), _t(end)], "gaps": [], "skipped": gaps}
    return out | {"gaps": gaps or ["thunder: no NBM run answered"]}


def timeline(lat: float, lon: float, start: datetime, end: datetime, now: datetime, getter=grib.http_get,
             decode=grib.point_value, c: dict | None = None) -> dict:
    """The whole window's chance, plus the chance in each 3-hour block: when storms are likeliest (bb rain)."""
    out = pull(lat, lon, start, end, now, getter, decode, c)
    if out["p"] is not None:
        out["blocks"] = pull(lat, lon, start, end, now, getter, decode, c, tile_h=3).get("windows") or []
    return out


def event_entry(ev, now: datetime, getter=grib.http_get, decode=grib.point_value) -> tuple[dict | None, list[str]]:
    """The starting number for a framed thunder event (bb.fullpull, bb.quickpull)."""
    r = pull(ev.lat, ev.lon, ev.start, ev.end, now, getter=getter, decode=decode)
    return (r if r["p"] is not None else None), r["gaps"]
