"""K-ville base rates from KRDU history (Product Document section 19 "Base rate", level 2.2).

For every usable night (bb.climo) and each grace hypothesis (H32: reading 32 or lower,
T < 32.5 °F; H31: 31 or lower, T < 31.5 °F), the first report below the line is the night's
first crossing. Only actual reports count: nothing is interpolated between them, so a crossing
"by 01:00" means a report at or before 01:00 local was below the line.

Tables, by 7-day week from config: the share of nights crossed by each checkpoint (midnight,
01:00, 02:00, 02:30, 07:00) with a Wilson interval, for all winters and for recent ones; the
first-crossing time distribution; and the 2 am reading minus the night's minimum by night type.
Numbers stay SI (K, minutes) in the JSON; °F appears only in the rendered Markdown.
"""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import date, datetime, timedelta, timezone
from statistics import mean, quantiles
from zoneinfo import ZoneInfo

from bb import climo, config, nighttype, units

Z90 = {0.90: 1.6448536, 0.95: 1.959964, 0.80: 1.2815516}


def _cfg() -> dict:
    return config.load("climo")


def wilson(k: int, n: int, level: float = 0.90) -> tuple[float, float] | None:
    if n == 0:
        return None
    z = Z90[level]
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _local_dt(night: date, hhmm: str, start_h: int, tz: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    day = night if h >= start_h else night + timedelta(days=1)
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def week_of(d: date, cfg: dict | None = None) -> int | None:
    w = (cfg or _cfg())["base_rates"]["weeks"]
    m, dd = map(int, w["first_mmdd"].split("-"))
    first = date(d.year, m, dd)
    k = (d - first).days // 7
    return k if 0 <= k < w["count"] else None


def week_label(k: int, cfg: dict | None = None) -> str:
    w = (cfg or _cfg())["base_rates"]["weeks"]
    m, dd = map(int, w["first_mmdd"].split("-"))
    a = date(2027, m, dd) + timedelta(days=7 * k)
    b = a + timedelta(days=6)
    return f"{a:%d %b}-{b:%d %b}"


def night_record(night: date, n: dict, cfg: dict | None = None) -> dict:
    """Per-night facts in SI: minimum, 2 am reading, first crossing (minutes after the night
    start) for each hypothesis, and whether that crossing rests on a whole-°C report."""
    cfg = cfg or _cfg()
    br, nc = cfg["base_rates"], cfg["night"]
    rows = [r for r in n["rows"] if r["t2m_k"] is not None]
    kind, _ = nighttype.classify(n["rows"], n["start_utc"], cfg)
    rec = {"night": night.isoformat(), "winter": night.year + (1 if night.month >= 7 else 0),
           "weekday": night.strftime("%a"), "week": week_of(night, cfg), "type": kind,
           "usable": n["coverage"]["ok"], "tmin_k": min((r["t2m_k"] for r in rows), default=None)}
    two = _local_dt(night, br["checkpoints"]["by_2am"], nc["start_h"], nc["tz"])
    tol = timedelta(minutes=br["two_am_tolerance_min"])
    near = [r for r in rows if abs(climo._t(r) - two) <= tol]
    near.sort(key=lambda r: abs(climo._t(r) - two))
    rec["t0200_k"] = near[0]["t2m_k"] if near else None
    for h, f in br["thresholds_f"].items():
        line = units.to_si(f, "degF", "temperature")
        below = [r for r in rows if r["t2m_k"] < line - 1e-9]
        if below:
            first = below[0]
            rec[f"cross_{h}_min"] = round((climo._t(first) - n["start_utc"]).total_seconds() / 60)
            rec[f"cross_{h}_whole_c"] = bool(first.get("t_whole_c"))
        else:
            rec[f"cross_{h}_min"] = None
            rec[f"cross_{h}_whole_c"] = False
    return rec


def all_nights(cfg: dict | None = None) -> list[dict]:
    cfg = cfg or _cfg()
    h = cfg["krdu_history"]
    out = []
    for w in range(h["first_winter"], h["last_winter"] + 1):
        for d, n in climo.nights(climo.load_winter(w, cfg), cfg).items():
            out.append(night_record(d, n, cfg))
    return out


def checkpoint_minutes(night: date, hhmm: str, cfg: dict) -> int:
    nc = cfg["night"]
    a, _ = climo.night_bounds(night, cfg)
    return round((_local_dt(night, hhmm, nc["start_h"], nc["tz"]) - a).total_seconds() / 60)


def crossed_by(rec: dict, h: str, hhmm: str, cfg: dict) -> bool:
    m = rec[f"cross_{h}_min"]
    return m is not None and m <= checkpoint_minutes(date.fromisoformat(rec["night"]), hhmm, cfg)


def tables(recs: list[dict], cfg: dict | None = None, w32: float | None = None) -> dict:
    cfg = cfg or _cfg()
    br = cfg["base_rates"]
    if w32 is None:
        w32 = config.load("kville")["threshold"]["w32"]
    use = [r for r in recs if r["usable"] and r["week"] is not None]
    level = br["interval"]
    weeks = []
    for k in range(br["weeks"]["count"]):
        rows = [r for r in use if r["week"] == k]
        recent = [r for r in rows if r["winter"] >= br["recent_from_winter"]]
        wk = {"week": k, "label": week_label(k, cfg), "nights": len(rows), "nights_recent": len(recent), "rates": {}}
        for h in br["thresholds_f"]:
            for cp, hhmm in br["checkpoints"].items():
                for tag, sel in (("all", rows), ("recent", recent)):
                    hits = sum(crossed_by(r, h, hhmm, cfg) for r in sel)
                    wk["rates"][f"{h}.{cp}.{tag}"] = {"k": hits, "n": len(sel),
                                                     "p": hits / len(sel) if sel else None,
                                                     "ci": wilson(hits, len(sel), level)}
        for cp in br["checkpoints"]:
            for tag in ("all", "recent"):
                a, b = wk["rates"][f"h32.{cp}.{tag}"], wk["rates"][f"h31.{cp}.{tag}"]
                wk["rates"][f"weighted.{cp}.{tag}"] = {
                    "p": None if a["p"] is None else w32 * a["p"] + (1 - w32) * b["p"]}
        weeks.append(wk)
    first = {}
    for h in br["thresholds_f"]:
        mins = sorted(r[f"cross_{h}_min"] for r in use if r[f"cross_{h}_min"] is not None)
        q = quantiles(mins, n=10, method="inclusive") if len(mins) >= 10 else []
        first[h] = {"crossing_nights": len(mins), "nights": len(use),
                    "deciles_min_after_start": [round(x) for x in q],
                    "by_hour": _by_hour(mins, cfg)}
    two = {}
    for t in nighttype.TYPES:
        diffs = sorted(r["t0200_k"] - r["tmin_k"] for r in use
                       if r["type"] == t and r["t0200_k"] is not None and r["tmin_k"] is not None)
        q = quantiles(diffs, n=4, method="inclusive") if len(diffs) >= 4 else []
        two[t] = {"nights": len(diffs), "mean_k": mean(diffs) if diffs else None,
                  "quartiles_k": q, "share_2am_above_low": None}
        after = [r for r in use if r["type"] == t and r["t0200_k"] is not None and r["tmin_k"] is not None]
        if after:
            two[t]["share_2am_above_low"] = sum(r["t0200_k"] - r["tmin_k"] > 1e-9 for r in after) / len(after)
    whole_c = {h: sum(1 for r in use if r[f"cross_{h}_whole_c"]) for h in br["thresholds_f"]}
    types = {t: sum(1 for r in use if r["type"] == t) for t in nighttype.TYPES}
    return {"w32": w32, "weeks": weeks, "first_crossing": first, "two_am_minus_min": two,
            "night_types": types, "crossings_on_whole_c_report": whole_c,
            "nights_used": len(use), "nights_unusable": sum(1 for r in recs if not r["usable"] and r["week"] is not None),
            "checkpoints": br["checkpoints"], "thresholds_f": br["thresholds_f"],
            "winters": [cfg["krdu_history"]["first_winter"], cfg["krdu_history"]["last_winter"]],
            "recent_from_winter": br["recent_from_winter"], "interval": level}


def _by_hour(mins: list[int], cfg: dict) -> list[int]:
    """Crossings counted by hour after the night start (0 = 18:00-18:59 local)."""
    hours = (24 - cfg["night"]["start_h"]) + cfg["night"]["end_h"] + 1
    out = [0] * hours
    for m in mins:
        out[min(m // 60, hours - 1)] += 1
    return out


def nights_csv(recs: list[dict]) -> str:
    cols = list(recs[0].keys())
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for r in recs:
        w.writerow({k: (f"{v:.2f}" if isinstance(v, float) else v) for k, v in r.items()})
    return buf.getvalue()


def _pct(x):
    return "—" if x is None else f"{round(100 * x)}%"


def _ci(ci):
    return "" if not ci else f" ({round(100 * ci[0])}–{round(100 * ci[1])})"


def _clock(mins_after_start: int, start_h: int) -> str:
    t = (start_h * 60 + mins_after_start) % (24 * 60)
    return f"{t // 60:02d}:{t % 60:02d}"


def render_md(t: dict, cfg: dict | None = None) -> str:
    """"""
    cfg = cfg or _cfg()
    sh = cfg["night"]["start_h"]
    L = [f"# K-ville base rates from KRDU, winters {t['winters'][0]}-{t['winters'][1]}", "",
         "Generated by `bb climo rates` from `data/climo/krdu/`; method in METHOD.md. "
         f"Shares are of usable nights; brackets are {round(100 * t['interval'])}% intervals. "
         f"{t['nights_used']} nights used, {t['nights_unusable']} skipped for missing reports.", ""]
    for h, label in (("h32", "reading 32 or lower"), ("h31", "reading 31 or lower")):
        L += [f"## Share of nights with the {label}, by checkpoint", "",
              "| Week | Nights | By midnight | By 01:00 | By 02:00 | By 02:30 | By 07:00 | By 01:00, since " + str(t["recent_from_winter"]) + " |",
              "|---|---|---|---|---|---|---|---|"]
        for wk in t["weeks"]:
            r = wk["rates"]
            cells = [f"{_pct(r[f'{h}.{cp}.all']['p'])}{_ci(r[f'{h}.{cp}.all']['ci'])}"
                     for cp in ("midnight", "s_sun_thu", "by_2am", "s_fri_sat", "dawn")]
            rec = r[f"{h}.s_sun_thu.recent"]
            L.append(f"| {wk['label']} | {wk['nights']} | " + " | ".join(cells) +
                     f" | {_pct(rec['p'])}{_ci(rec['ci'])} (n={rec['n']}) |")
        L.append("")
    L += [f"## Weighted by the 2026-27 policy (w32 = {t['w32']})", "",
          "| Week | By midnight | By shift start Sun-Thu (01:00) | By shift start Fri-Sat (02:30) | By 07:00 |",
          "|---|---|---|---|---|"]
    for wk in t["weeks"]:
        r = wk["rates"]
        L.append(f"| {wk['label']} | " + " | ".join(_pct(r[f"weighted.{cp}.all"]["p"])
                                                     for cp in ("midnight", "s_sun_thu", "s_fri_sat", "dawn")) + " |")
    L += ["", "## First crossing time (nights that crossed by 07:00, all weeks)", ""]
    for h, label in (("h32", "32 or lower"), ("h31", "31 or lower")):
        f = t["first_crossing"][h]
        dec = ", ".join(_clock(m, sh) for m in f["deciles_min_after_start"])
        L.append(f"- **{label}:** {f['crossing_nights']} of {f['nights']} nights crossed. "
                 f"Deciles of the first crossing (10% ... 90%): {dec}.")
        hours = " · ".join(f"{_clock(60 * i, sh)[:2]}h {c}" for i, c in enumerate(f["by_hour"]))
        L.append(f"  - By hour of first crossing: {hours}")
    L += ["", "## The 2 am reading minus the night's low, by night type", "",
          "| Night type | Nights | Mean | Middle half | 2 am reading above the low |", "|---|---|---|---|---|"]
    for k, v in t["two_am_minus_min"].items():
        if not v["nights"]:
            continue
        q = v["quartiles_k"]
        d = lambda x: units.render_delta(x, sign=False)  # noqa: E731
        mid = f"{d(q[0]).removesuffix(' °F')}–{d(q[2])}" if q else "—"
        L.append(f"| {k} | {v['nights']} | {d(v['mean_k'])} | {mid} | {_pct(v['share_2am_above_low'])} |")
    wc = t["crossings_on_whole_c_report"]
    L += ["", f"First crossings resting on a whole-°C report (±0.9 °F): {wc['h32']} for 32, {wc['h31']} for 31.", ""]
    return "\n".join(L)


def write_all(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    recs = all_nights(cfg)
    t = tables(recs, cfg)
    d = config.ROOT / cfg["base_rates"]["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "krdu_nights.csv").write_text(nights_csv(recs))
    (d / "tables.json").write_text(json.dumps(t, indent=1, sort_keys=True) + "\n")
    (d / "tables.md").write_text(render_md(t, cfg))
    return t
