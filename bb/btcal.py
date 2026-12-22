"""Calibrated KRDU winter temperature baseline: coverage classes and the archive table (level 3.5
fix F3; prereg ops/prereg/krdu-calibration.md, JC-83). F4 fits and scores from `table()`; F5 wires.

- `subsample(rec, cfg)`: a bb.ens pull record cut to its centre's coverage class (local EST clock
  times), or None when any class time is missing inside the record's span (live use).
- `in_scope(ev, now_init, cfg)`: whether an event is inside the pre-registered scope.
- `table(framing)`: per archive night, each centre's member class minima, the WN3 night-1 chance,
  the observed minimum and the outcome. Read-only on data/backtest/ and the WN3 station store.
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import backtest, btgeneric as G, btwn3, btwn3vote, config, events, units


def _cfg() -> dict:
    return config.load("calibration")


def subsample(rec: dict, start: datetime, end: datetime, cfg: dict | None = None) -> dict | None:
    """The record keeping only its class times inside [start, end]; None if the centre has no
    class or a class time inside the window is missing for any member."""
    cfg = cfg or _cfg()
    cls = cfg["classes"].get(rec["source"])
    if cls is None:
        return None
    tz = ZoneInfo(cfg["tz"])
    out = dict(rec)
    for key in ("inst", "period_min_end"):
        want = set(cls.get(key, []))
        kept = {}
        for mem, series in rec.get(key, {}).items():
            s = {}
            for ts, v in series.items():
                t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if start <= t <= end and t.astimezone(tz).strftime("%H:%M") in want:
                    s[ts] = v
            kept[mem] = s
        need = _times_in(want, start, end, tz)
        if any(len(s) < len(need) for s in kept.values()):
            return None
        out[key] = kept
    return out


def _times_in(want: set[str], start: datetime, end: datetime, tz: ZoneInfo) -> list[datetime]:
    out, t = [], start.replace(minute=0, second=0, microsecond=0)
    while t <= end:
        if t >= start and t.astimezone(tz).strftime("%H:%M") in want:
            out.append(t)
        t += timedelta(hours=1)
    return out


def in_scope(ev: events.Event, member_init: datetime, cfg: dict | None = None) -> tuple[bool, str | None]:
    cfg = cfg or _cfg()
    s = cfg["scope"]
    tz = ZoneInfo(cfg["tz"])
    if ev.kind not in s["kinds"]:
        return False, f"calibration: {ev.kind} is out of scope"
    pl = config.load("places")["places"][s["station"].lower()]
    if abs(ev.lat - pl["lat"]) > 0.1 or abs(ev.lon - pl["lon"]) > 0.1:
        return False, "calibration: KRDU only"
    lo, hi = (units.f_to_k(x) for x in s["threshold_f"])
    if not lo <= ev.threshold <= hi:
        return False, "calibration: threshold outside the archive's range"
    st = ev.start.astimezone(tz)
    a, b = s["window_start_local"]
    if not a <= st.strftime("%H:%M") <= b or (ev.end - ev.start).total_seconds() < 3600 * s["min_window_h"]:
        return False, "calibration: not an overnight window"
    (m1, d1), (m2, d2) = s["months_days"]
    if not ((st.month, st.day) >= (m1, d1) or (st.month, st.day) <= (m2, d2)):
        return False, "calibration: outside 1 Dec - 15 Mar"
    if (ev.start - member_init).total_seconds() > 3600 * s["night1_max_lead_h"]:
        return False, "calibration: beyond night 1"
    return True, None


def in_holdout(d: date, cfg: dict | None = None) -> bool:
    cfg = cfg or _cfg()
    md = (d.month, d.day)
    return any(tuple(a) <= md <= tuple(b) if tuple(a) <= tuple(b) else (md >= tuple(a) or md <= tuple(b))
               for a, b in cfg["holdout"])


def table(framing: str, ref: str | None = "origin/main") -> list[dict]:
    cfg = _cfg()
    root = config.ROOT / "data" / "backtest"
    nights = [r for r in csv.DictReader(open(root / "nights.csv")) if r["usable"] == "True"]
    members = G.load_members(root)
    station = btwn3.load_station(ref)
    k = config.load("wn3")["kville"]
    ecfg = config.load("events")
    hh = cfg["framings"][framing]
    col = f"krdu_min_by_{framing}_k"
    rows = []
    for r in nights:
        n = r["night"]
        if n not in members or not r[col]:
            continue
        d = date.fromisoformat(n)
        if in_holdout(d, cfg):
            continue                            # never fit on or read the holdout nights
        start, end = backtest.checkpoint_utc(d, "18:00", cfg["tz"]), backtest.checkpoint_utc(d, hh, cfg["tz"])
        ev = events.parse(G.event_json(n, framing, r["s_local"]), ecfg)
        cent = {}
        for rec in members[n]:
            sub = subsample(rec, start, end, cfg)
            if sub is None:
                continue
            vals = [events.member_value(p, ev) for p in events.from_ens(sub, ecfg)]
            vals = [v for v in vals if v is not None]
            if vals:
                cent[ecfg["centres"][rec["source"]]] = vals
        q = None
        s = station.get(n)
        if s:
            init = datetime.strptime(s["init"], "%Y-%m-%dT%HZ").replace(tzinfo=timezone.utc)
            q = btwn3vote.wn3_p(init, [int(h) for h in btwn3vote._get(s, "lead_h")], btwn3vote._get(s, "p10"),
                                btwn3vote._get(s, "p50"), btwn3vote._get(s, "p90"), start, end, G.THRESH_K, k)
        rows.append({"night": n, "winter": int(r["winter"]), "centres": cent, "q_wn3": q,
                     "obs_k": float(r[col]), "y": 1.0 if float(r[col]) < G.THRESH_K else 0.0})
    return rows


# ---- F4: fit and score once (prereg sections 3-5, amendment 3) --------------------------------

import argparse  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import random  # noqa: E402
import sys  # noqa: E402
from statistics import median  # noqa: E402

import numpy as np  # noqa: E402

SHRINK_N = 30
PRIOR_MEAN = np.array([0.0, 1.0, 0.0])
PRIOR_SD = np.array([1.0, 0.5, 0.5])
CLIP = (0.01, 0.99)
SEED, RESAMPLES = 20261208, 2000


def _L(p: float) -> float:
    p = min(max(p, CLIP[0]), CLIP[1])
    return math.log(p / (1 - p))


def shifts(rows: list[dict]) -> dict[str, float]:
    """b_c per centre: shrunk mean of (observed minimum - member-median class minimum)."""
    res: dict[str, list[float]] = {}
    for r in rows:
        for c, vals in r["centres"].items():
            res.setdefault(c, []).append(r["obs_k"] - median(vals))
    return {c: len(v) / (len(v) + SHRINK_N) * (sum(v) / len(v)) for c, v in res.items()}


def p_members(r: dict, b: dict[str, float] | None, q: float | None) -> float | None:
    from bb import baseline as bl
    rows = [{"centre": c, "hit": v + (b or {}).get(c, 0.0) < G.THRESH_K}
            for c, vals in r["centres"].items() for v in vals]
    raw = bl.p_raw(rows, None, {"wn3": q} if q is not None else None)
    return None if raw is None else raw["p"]


def fit_k2(X: np.ndarray, y: np.ndarray, it: int = 100) -> np.ndarray:
    """MAP logistic fit with Gaussian priors centred on 'no change from K1 members'."""
    Xb = np.c_[np.ones(len(X)), X]
    w = PRIOR_MEAN.copy()
    P = np.diag(1 / PRIOR_SD ** 2)
    for _ in range(it):
        p = 1 / (1 + np.exp(-Xb @ w))
        g = Xb.T @ (p - y) + P @ (w - PRIOR_MEAN)
        H = Xb.T @ (Xb * (p * (1 - p))[:, None]) + P
        w -= np.linalg.solve(H, g)
    return w


def _week(night: str, winter: int) -> tuple[int, int]:
    return (winter, date.fromisoformat(night).isocalendar()[1])


def score(rows: list[dict]) -> dict:
    """Leave-one-winter-out over the WN3 winters; b_c from every other archive winter."""
    wn3_w = sorted({r["winter"] for r in rows if r["q_wn3"] is not None})
    out = []
    for w in wn3_w:
        b = shifts([r for r in rows if r["winter"] != w])
        tr = [r for r in rows if r["winter"] != w and r["winter"] in wn3_w and r["q_wn3"] is not None]
        btr = {x["night"]: shifts([r for r in rows if r["winter"] not in (w, x["winter"])]) for x in tr}
        X = np.array([[_L(p_members(r, btr[r["night"]], None)), _L(r["q_wn3"])] for r in tr])
        coef = fit_k2(X, np.array([r["y"] for r in tr]))
        for r in rows:
            if r["winter"] != w or r["q_wn3"] is None:
                continue
            k1m = p_members(r, b, None)
            z = coef @ np.array([1.0, _L(k1m), _L(r["q_wn3"])])
            out.append({"night": r["night"], "winter": w, "y": r["y"],
                        "a": p_members(r, None, r["q_wn3"]), "k1": p_members(r, b, r["q_wn3"]),
                        "k2": float(1 / (1 + math.exp(-z))), "coef": [round(float(c), 3) for c in coef]})
    return out


def _brier(xs, key):
    return sum((x[key] - x["y"]) ** 2 for x in xs) / len(xs)


def margin(pred: list[dict], key: str = "k2") -> dict:
    blocks: dict = {}
    for x in pred:
        blocks.setdefault(_week(x["night"], x["winter"]), []).append(x)
    keys = sorted(blocks)
    rnd = random.Random(SEED)
    gains = []
    for _ in range(RESAMPLES):
        s = [x for _ in keys for x in blocks[keys[rnd.randrange(len(keys))]]]
        gains.append(_brier(s, "a") - _brier(s, key))
    gains.sort()
    lo, hi = gains[int(0.05 * RESAMPLES)], gains[int(0.95 * RESAMPLES) - 1]
    return {"gain": round(_brier(pred, "a") - _brier(pred, key), 5), "range90": [round(lo, 5), round(hi, 5)],
            "above_zero": lo > 0, "week_blocks": len(keys)}


def run(ref: str | None = "origin/main") -> dict:
    cfg = _cfg()
    res = {"prereg": "ops/prereg/krdu-calibration.md", "independent": False,
           "note": "not independent: the candidate was previewed on these nights (data_use.md 13); "
                   "the shoulder-season holdout (F7-F8) decides", "framings": {}}
    ok = True
    for fr in cfg["framings"]:
        rows = table(fr, ref)
        pred = score(rows)
        per = {}
        for w in sorted({x["winter"] for x in pred}):
            s = [x for x in pred if x["winter"] == w]
            per[w] = {k: round(_brier(s, k), 4) for k in ("a", "k1", "k2")} | {"nights": len(s)}
        m = margin(pred)
        f = {"distinct_nights": len(pred), "froze": int(sum(x["y"] for x in pred)),
             "brier": {k: round(_brier(pred, k), 4) for k in ("a", "k1", "k2")},
             "bias_pts": {k: round(100 * sum(x[k] - x["y"] for x in pred) / len(pred), 1) for k in ("a", "k1", "k2")},
             "per_winter": per, "k2_margin": m, "k1_margin_reported_only": margin(pred, "k1"),
             "shifts_all_winters_k": {c: round(v, 3) for c, v in shifts(rows).items()},
             "k2_coef_by_test_winter": {x["winter"]: x["coef"] for x in pred}}
        res["framings"][fr] = f
        ok = ok and m["above_zero"]
    sh = res["framings"]["2am"]["shifts_all_winters_k"]
    sane = all(abs(v) <= float(cfg["sanity_max_abs_shift_k_2am"]) for v in sh.values())
    res["sanity_2am_ok"] = sane
    res["k2_provisional"] = bool(ok and sane)
    res["decision"] = ("K2 provisional: ships in F5 only if not worse than A' on the holdout"
                       if res["k2_provisional"] else "K2 does not enter; the WN3 vote rule stays")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.btcal")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    res = run()
    if a.write:
        p = config.ROOT / "reports" / "krdu_calibration.json"
        if p.exists():
            print(json.dumps({"ok": False, "error": "already written once (prereg section 6)"}))
            return 1
        p.write_text(json.dumps(res, indent=1, default=str) + "\n")
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
