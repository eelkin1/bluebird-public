"""The Weather Channel proxy offset (Product Document section 19, "The arbiter").

Until logged app readings exist, the K-ville baseline adds an offset to KRDU: RTMA at the
arbiter point (ZIP 27708, Duke Chapel for now) minus KRDU's own report. For each RTMA hour,
the KRDU report nearest the hour within config `proxy.match_min` is paired with it (KRDU's
routine report is at :51, nine minutes before the analysis hour); nothing is interpolated.
Per night, the gaps in a window are averaged (a night needs `min_hours_per_night` pairs);
over nights, the mean with a 90% interval (normal, nights treated as independent), the SD of
night means, and the quartiles, by night type from `bb.baserate`'s per-night records. Also
reported: the hour-by-hour profile, the tents point, and RTMA's own error at KRDU's grid point.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from statistics import mean, quantiles, stdev
from zoneinfo import ZoneInfo

from bb import climo, config, nighttype, rtmahist, units

Z90 = 1.6448536


def _cfg() -> dict:
    return config.load("climo")


def _ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def night_of(t: datetime, cfg: dict) -> date:
    """Local date the night began: hours before noon belong to the previous evening."""
    lt = t.astimezone(ZoneInfo(cfg["night"]["tz"]))
    return lt.date() - timedelta(days=1) if lt.hour < 12 else lt.date()


def in_window(t: datetime, win: list[str], cfg: dict) -> bool:
    lt = t.astimezone(ZoneInfo(cfg["night"]["tz"]))
    m = lt.hour * 60 + lt.minute
    a, b = (int(x[:2]) * 60 + int(x[3:]) for x in win)
    return m >= a or m <= b if a > b else a <= m <= b


def pair(rtma_rows: list[dict], krdu_rows: list[dict], cfg: dict | None = None) -> list[dict]:
    """One record per RTMA hour that has a KRDU report within match_min: gaps in K."""
    cfg = cfg or _cfg()
    p = cfg["proxy"]
    tol = timedelta(minutes=p["match_min"])
    obs = sorted((climo._t(r), r["t2m_k"]) for r in krdu_rows if r["t2m_k"] is not None)
    times = [t for t, _ in obs]
    import bisect
    out = []
    for r in rtma_rows:
        if r.get(f"t_{p['point']}_k") is None:
            continue
        v = _ts(r["valid_utc"])
        i = bisect.bisect_left(times, v)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(times) and abs(times[j] - v) <= tol:
                if best is None or abs(times[j] - v) < abs(times[best] - v):
                    best = j
        if best is None:
            continue
        k = obs[best][1]
        rec = {"valid_utc": r["valid_utc"], "night": night_of(v, cfg).isoformat(),
               "gap_k": r[f"t_{p['point']}_k"] - k}
        if r.get("t_krdu_k") is not None:
            # RTMA vs RTMA: the arbiter point minus RTMA at KRDU's grid point, which removes
            # RTMA's own error at the airport (it runs about 1 °F below KRDU's thermometer).
            rec["gap_rtma_only_k"] = r[f"t_{p['point']}_k"] - r["t_krdu_k"]
        for other in p["also"]:
            if r.get(f"t_{other}_k") is not None:
                rec[f"gap_{other}_k"] = r[f"t_{other}_k"] - k
        out.append(rec)
    return out


def summarize(vals: list[float]) -> dict:
    n = len(vals)
    if n == 0:
        return {"nights": 0}
    m = mean(vals)
    sd = stdev(vals) if n > 1 else None
    half = Z90 * sd / math.sqrt(n) if sd is not None else None
    return {"nights": n, "mean_k": m, "ci90_k": [m - half, m + half] if half is not None else None,
            "sd_k": sd, "quartiles_k": quantiles(vals, n=4, method="inclusive") if n >= 4 else None}


def night_means(pairs: list[dict], win: list[str], key: str, cfg: dict) -> dict[str, float]:
    by: dict[str, list[float]] = {}
    for p in pairs:
        if key in p and in_window(_ts(p["valid_utc"]), win, cfg):
            by.setdefault(p["night"], []).append(p[key])
    need = cfg["proxy"]["min_hours_per_night"]
    return {n: mean(v) for n, v in by.items() if len(v) >= need}


def tables(pairs: list[dict], types: dict[str, str], cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    p = cfg["proxy"]
    out = {"point": p["point"], "windows": p["windows"], "by_type": {}, "all": {}, "also": {},
           "profile": {}, "nights_without_type": 0}
    for wname, win in p["windows"].items():
        nm = night_means(pairs, win, "gap_k", cfg)
        out["all"][wname] = summarize(list(nm.values()))
        out["by_type"][wname] = {t: summarize([v for n, v in nm.items() if types.get(n) == t])
                                 for t in nighttype.TYPES}
        ro = night_means(pairs, win, "gap_rtma_only_k", cfg)
        out.setdefault("rtma_only", {})[wname] = {
            "all": summarize(list(ro.values())),
            "by_type": {t: summarize([v for n, v in ro.items() if types.get(n) == t]) for t in nighttype.TYPES}}
        out["nights_without_type"] = max(out["nights_without_type"], sum(1 for n in nm if n not in types))
        out["also"][wname] = {o: summarize(list(night_means(pairs, win, f"gap_{o}_k", cfg).values()))
                              for o in p["also"]}
    z = ZoneInfo(cfg["night"]["tz"])
    hours: dict[int, list[float]] = {}
    for q in pairs:
        hours.setdefault(_ts(q["valid_utc"]).astimezone(z).hour, []).append(q["gap_k"])
    order = sorted(hours, key=lambda h: (h < 12, h))
    out["profile"] = {f"{h:02d}:00": summarize(hours[h]) for h in order}
    for h in out["profile"].values():  # hourly values are hours, not nights
        h["hours"] = h.pop("nights")
    return out


def load_types(cfg: dict) -> dict[str, str]:
    import csv
    path = config.ROOT / cfg["base_rates"]["out_dir"] / "krdu_nights.csv"
    with open(path, newline="") as f:
        return {r["night"]: r["type"] for r in csv.DictReader(f) if r["usable"] == "True"}


def build(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    r = cfg["rtma_history"]
    pairs = []
    for w in range(r["first_winter"], r["last_winter"] + 1):
        pairs += pair(rtmahist.load_winter(w, cfg), climo.load_winter(w, cfg), cfg)
    t = tables(pairs, load_types(cfg), cfg)
    t["hours_paired"] = len(pairs)
    t["winters"] = [r["first_winter"], r["last_winter"]]
    return t


def _f(x):
    return units.render_delta(x).removesuffix(" °F")


def render_md(t: dict) -> str:
    L = [f"# Weather Channel proxy: RTMA at {t['point']} minus KRDU, winters {t['winters'][0]}-{t['winters'][1]}", "",
         "Generated by `bb climo proxy`. Positive = the arbiter point reads warmer than the airport. "
         "Night means first, then over nights; brackets are 90% intervals of the mean. "
         f"{t['hours_paired']} hours paired. °F differences.", ""]
    for wname, win in t["windows"].items():
        a = t["all"][wname]
        L += [f"## Window {win[0]}-{win[1]} local ({wname})", "",
              f"All nights: {_f(a.get('mean_k'))} °F "
              f"({_f(a['ci90_k'][0]) if a.get('ci90_k') else '—'} to {_f(a['ci90_k'][1]) if a.get('ci90_k') else '—'}), "
              f"night-to-night SD {_f(a.get('sd_k')).lstrip('+')} °F, {a['nights']} nights.", "",
              "| Night type | Nights | Mean | 90% interval | Middle half of nights | RTMA vs RTMA |",
              "|---|---|---|---|---|---|"]
        for k, v in t["by_type"][wname].items():
            if not v["nights"]:
                continue
            ci = f"{_f(v['ci90_k'][0])} to {_f(v['ci90_k'][1])}" if v.get("ci90_k") else "—"
            q = v.get("quartiles_k")
            mid = f"{_f(q[0])} to {_f(q[2])}" if q else "—"
            ro = t["rtma_only"][wname]["by_type"][k]
            L.append(f"| {k} | {v['nights']} | {_f(v['mean_k'])} | {ci} | {mid} | {_f(ro.get('mean_k'))} |")
        L.append("")
        for o, v in t["also"][wname].items():
            L.append(f"- RTMA at {o} minus KRDU: {_f(v.get('mean_k'))} °F ({v['nights']} nights).")
        ro = t["rtma_only"][wname]["all"]
        L.append(f"- RTMA vs RTMA (arbiter point minus RTMA at KRDU's grid point): {_f(ro.get('mean_k'))} °F.")
        L.append("")
    L += ["## Hour by hour (all nights)", "", "| Local hour | Hours | Mean | SD |", "|---|---|---|---|"]
    for h, v in t["profile"].items():
        L.append(f"| {h} | {v['hours']} | {_f(v['mean_k'])} | {_f(v['sd_k']).lstrip('+')} |")
    return "\n".join(L) + "\n"


def write_all(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    t = build(cfg)
    d = config.ROOT / cfg["proxy"]["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "offset.json").write_text(json.dumps(t, indent=1, sort_keys=True) + "\n")
    (d / "offset.md").write_text(render_md(t))
    return t
