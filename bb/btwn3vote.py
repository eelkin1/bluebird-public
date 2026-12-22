"""WeatherNext 3 as a second ECMWF-family vote in the generic baseline: the check pre-registered in
ops/prereg/wn3-generic-vote.md (level 3.5 fix segment F2, JC-82). Read-only on data/backtest/ and
the WN3 archive stores; nothing fitted.

    python -m bb.btwn3vote            # prints the result
    python -m bb.btwn3vote --write    # writes reports/wn3_generic_vote.json (once)
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from bb import backtest, btgeneric as G, btwn3, btwn3lead, config

TZ = "America/New_York"


def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def wn3_p(init: datetime, lead_h: list[int], p10, p50, p90, start: datetime, end: datetime,
          thresh_k: float, k: dict) -> float | None:
    """Largest hourly chance below the line over [start, end] (the live bb.desk.wn3_event form)."""
    pos = {int(h): i for i, h in enumerate(lead_h)}
    probs, t = [], start
    while t <= end:
        h = int((t - init).total_seconds() // 3600)
        if h not in pos:
            return None
        i = pos[h]
        sig = max((p90[i] - p10[i]) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
        probs.append(_phi((thresh_k - p50[i]) / sig))
        t += timedelta(hours=1)
    return max(probs) if probs else None


def vote(shares: dict[str, float], q: float) -> float:
    """p_raw with WN3 as a second ECMWF-family centre (family capped at half)."""
    fam = [v for c, v in shares.items() if c == "ecmwf"] + [q]
    rest = [v for c, v in shares.items() if c != "ecmwf"]
    fam_p = sum(fam) / len(fam)
    if not rest:
        return fam_p
    return 0.5 * (sum(rest) / len(rest)) + 0.5 * fam_p


def _get(rec, f):
    v = rec[f]
    return json.loads(v) if isinstance(v, str) else v


def night1(nights: list[dict], k: dict, ref: str | None, root=None) -> dict:
    """`root`: the raw-data folder (data/backtest; the holdout scorer passes data/holdout)."""
    bl = G.bl
    cfg = bl._cfg()
    members = G.load_members(root or config.ROOT / "data" / "backtest")
    station = btwn3.load_station(ref)
    out = {}
    for fr, col, hh in (("2am", "krdu_min_by_2am_k", "02:00"), ("6am", "krdu_min_by_6am_k", "06:00")):
        rows = []
        for r in nights:
            n = r["night"]
            if n not in members or n not in station or not r[col]:
                continue
            paths = []
            for rec in members[n]:
                paths += bl.events.from_ens(rec, cfg)
            b = bl.event_baseline(G.event_json(n, fr, r["s_local"]), paths, None, cfg)
            if b["p_base"] is None or b["basis"] != "members":
                continue
            s = station[n]
            init = datetime.strptime(s["init"], "%Y-%m-%dT%HZ").replace(tzinfo=timezone.utc)
            d = date.fromisoformat(n)
            q = wn3_p(init, [int(h) for h in _get(s, "lead_h")], _get(s, "p10"), _get(s, "p50"), _get(s, "p90"),
                      backtest.checkpoint_utc(d, "18:00", TZ), backtest.checkpoint_utc(d, hh, TZ), G.THRESH_K, k)
            if q is None:
                continue
            shares = {c: v["share"] for c, v in b["centres"].items()}
            rows.append({"night": n, "winter": int(r["winter"]), "week": backtest.week_label(r), "a": b["p_base"],
                         "v": vote(shares, q),
                         "y": 1.0 if float(r[col]) < G.THRESH_K else 0.0})
        out[fr] = rows
    return out


def nights27(nights: list[dict], k: dict, ref: str | None) -> list[dict]:
    by = {r["night"]: r for r in nights}
    mem: dict = defaultdict(list)
    for f in sorted((config.ROOT / "data" / "backtest" / "lead").glob("lead_*.csv")):
        with open(f) as fh:
            for r in csv.DictReader(fh):
                if r["product"] == "tmin" and r["value"]:
                    mem[(r["night"], int(r["lead"]))].append(float(r["value"]))
    grid = btwn3lead.load_grid(ref)
    rows = []
    for (n, lead), vals in sorted(mem.items()):
        r = by.get(n)
        if not r or not r["krdu_min_by_2am_k"]:
            continue
        d = date.fromisoformat(n)
        g = grid.get((d - timedelta(days=lead - 1)).isoformat())
        if not g:
            continue
        init = datetime.strptime(g["init"], "%Y-%m-%dT%HZ").replace(tzinfo=timezone.utc)
        first, last = g["hours"]
        q = wn3_p(init, list(range(first, last + 1)), g["p10"], g["p50"], g["p90"],
                  backtest.checkpoint_utc(d, "18:00", TZ), backtest.checkpoint_utc(d, "01:00", TZ), G.THRESH_K, k)
        if q is None:
            continue
        a = sum(1 for v in vals if v < G.THRESH_K) / len(vals)
        rows.append({"winter": int(r["winter"]), "lead": lead, "a": a, "v": vote({"noaa": a}, q),
                     "y": 1.0 if float(r["krdu_min_by_2am_k"]) < G.THRESH_K else 0.0})
    return rows


def _brier(rows, key) -> float:
    return sum((r[key] - r["y"]) ** 2 for r in rows) / len(rows)


def decide(rows: list[dict], min_n: int = 10) -> dict:
    if not rows:
        return {"n": 0, "enters": False, "why": "no common nights"}
    ws = sorted({r["winter"] for r in rows})
    per = {}
    for w in ws:
        sel = [r for r in rows if r["winter"] == w]
        if len(sel) >= min_n:
            per[w] = {"n": len(sel), "a": round(_brier(sel, "a"), 4), "v": round(_brier(sel, "v"), 4)}
    a, v = _brier(rows, "a"), _brier(rows, "v")
    wins = sum(1 for c in per.values() if c["v"] < c["a"])
    need = math.ceil(2 * len(per) / 3)
    ok = len(per) >= 2 and v < a and wins >= need
    return {"n": len(rows), "froze": int(sum(r["y"] for r in rows)), "brier_a": round(a, 4), "brier_v": round(v, 4),
            "bias_a_pts": round(100 * sum(r["a"] - r["y"] for r in rows) / len(rows), 1),
            "bias_v_pts": round(100 * sum(r["v"] - r["y"] for r in rows) / len(rows), 1),
            "per_winter": per, "wins": wins, "need": need, "enters": ok}


def run(ref: str | None = "origin/main") -> dict:
    nights = [r for r in csv.DictReader(open(config.ROOT / "data" / "backtest" / "nights.csv")) if r["usable"] == "True"]
    k = config.load("wn3")["kville"]
    n1 = night1(nights, k, ref)
    n27 = nights27(nights, k, ref)
    d1 = {fr: decide(rows) for fr, rows in n1.items()}
    d27 = decide(n27)
    d27["per_lead"] = {str(L): decide([r for r in n27 if r["lead"] == L], min_n=10**9) | {"per_winter": None}
                       for L in range(2, 8)}
    return {"prereg": "ops/prereg/wn3-generic-vote.md", "caveat": "all WN3 archive runs are reforecasts",
            "night1": d1 | {"enters": all(c["enters"] for c in d1.values())},
            "nights2_7": d27}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.btwn3vote")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    res = run()
    if a.write:
        p = config.ROOT / "reports" / "wn3_generic_vote.json"
        if p.exists():
            print(json.dumps({"ok": False, "error": "already written once (prereg section 4)"}))
            return 1
        p.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
