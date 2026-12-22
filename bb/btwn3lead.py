"""The pre-registered WeatherNext 3 entry test, nights 2-7 (ops/prereg/wn3-entry.md section 5 with
amendment A1, section 9; JC-90, JC-91). Side level WN3, segment 9.

- x_wn3 for (night N, lead d): from the 0.1 deg grid temperature_2m p10/p50/p90 of the 12Z run of
  the issuance day N - (d - 1) (06Z fallback), every valid hour 18:00 to c on night N, built
  exactly as section 3 (sigma floor 0.5 K, w32 mixture, L(max_h P_h)).
- Models: the pooled lead-aware model of 2.3 section 11 (core, qmd, gefs; every coefficient
  linear in d - 2) versus the same plus wn3 with its own b0 and lead-trend b1 (prior N(0, 0.5^2)).
  Both refitted on the common (night, lead) pairs; leave-one-winter-out over covered winters.
- Checkpoints S and 02:00; the decision is on S, pooled over leads 2-7: pooled Brier and
  threshold-integrated Brier both lower, and lower Brier in ceil(2/3 x winters) winters. Per
  lead is reported and never changes the decision.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import backtest, btfit, btleadfit, btwn3, config, wn3archive

CPS = btleadfit.CPS
B_IN = btleadfit.INPUTS
C_IN = B_IN + ("wn3",)


def load_grid(ref: str | None = "origin/main") -> dict[str, dict]:
    cfg = wn3archive._cfg()          # the holdout frame redirects grid_dir (BB_BT_FRAME=holdout)
    rel = cfg["archive"]["grid_dir"]
    return {n: r for n, r in wn3archive.done_nights(config.ROOT / rel, ref, wn3archive.GRID_SCHEMA,
                                                    rel).items() if r.get("status") == "ok"}


def grid_x(rec: dict, night: date, c: str, lines: dict, w32: float, clip=(0.01, 0.99)) -> float | None:
    """x_wn3 on night N at checkpoint c from an issuance-day grid record (None unless every hour
    18:00..c is inside the record's hours)."""
    k = config.load("wn3")["kville"]
    tz = config.load("places")["places"][k["point"]]["tz"]
    init = datetime.strptime(rec["init"], "%Y-%m-%dT%HZ").replace(tzinfo=timezone.utc)
    first, last = rec["hours"]
    start = backtest.checkpoint_utc(night, "18:00", tz)
    end = backtest.checkpoint_utc(night, btwn3._clock(night, c), tz)
    probs, t = [], start
    while t <= end:
        h = int((t - init).total_seconds() // 3600)
        if not first <= h <= last:
            return None
        i = h - first
        p10, p50, p90 = rec["p10"][i], rec["p50"][i], rec["p90"][i]
        sigma = max((p90 - p10) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
        probs.append(w32 * btwn3._phi((lines["h32"] - p50) / sigma)
                     + (1 - w32) * btwn3._phi((lines["h31"] - p50) / sigma))
        t += timedelta(hours=1)
    return btfit.L(max(probs), clip) if probs else None


def add_wn3(rows: list[dict], grid: dict[str, dict], c: str, lines: dict | None = None,
            w32: float | None = None) -> list[dict]:
    """(night, lead) rows with x_wn3 for checkpoint c (the pooled model reads x_<input>)."""
    lines = lines or backtest.lines_k()
    w32 = float(config.load("kville")["threshold"]["w32"]) if w32 is None else w32
    clip = tuple(config.load("backtest")["fit"]["logit_clip"])
    out = []
    for r in rows:
        r = dict(r)
        night = date.fromisoformat(r["night"])
        rec = grid.get((night - timedelta(days=r["lead"] - 1)).isoformat())
        r["x_wn3"] = grid_x(rec, night, c, lines, w32, clip) if rec else None
        out.append(r)
    return out


def _brier(p, y) -> float:
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def evaluate(table_fn, grid: dict[str, dict], cfg: dict | None = None) -> dict:
    """`table_fn(lines)` returns the nights 2-7 (night, lead) rows with inputs at `lines`
    (btleadfit.table on the stored raw); lines=None means the K-ville lines."""
    cfg = cfg or config.load("backtest")
    out: dict = {"cells": {}}
    base = table_fn(None)
    for c in CPS:
        use = btleadfit.usable(add_wn3(base, grid, c), c, C_IN)
        winters = sorted({r["winter"] for r in use})
        cell = {"pairs": len(use), "winters": winters}
        out["cells"][c] = cell
        if len(winters) < 2:
            continue
        pb, _ = btleadfit.lowo(use, c, cfg, B_IN)
        pc, _ = btleadfit.lowo(use, c, cfg, C_IN)
        y = {(r["night"], r["lead"]): r[f"y_{c}"] for r in use}
        keys = sorted(y)
        cell["brier_b"] = round(_brier([pb[k] for k in keys], [y[k] for k in keys]), 5)
        cell["brier_c"] = round(_brier([pc[k] for k in keys], [y[k] for k in keys]), 5)
        cell["per_lead"] = {}
        for d in range(2, 8):
            ks = [k for k in keys if k[1] == d]
            if ks:
                cell["per_lead"][str(d)] = {"b": round(_brier([pb[k] for k in ks], [y[k] for k in ks]), 5),
                                            "c": round(_brier([pc[k] for k in ks], [y[k] for k in ks]), 5)}
        wins = {}
        for w in winters:
            ks = [(r["night"], r["lead"]) for r in use if r["winter"] == w]
            wins[str(w)] = _brier([pc[k] for k in ks], [y[k] for k in ks]) < _brier([pb[k] for k in ks], [y[k] for k in ks])
        cell["c_wins"] = wins
    gate = out["cells"].get("s", {})
    if len(gate.get("winters", [])) < 2:
        out["rule"] = {"runnable": False, "c_enters": False,
                       "why": "fewer than 2 covered winters: WN3 stays at zero weight for nights 2-7"}
        return out
    keep = {(r["night"], r["lead"]) for r in btleadfit.usable(add_wn3(base, grid, "s"), "s", C_IN)}
    tb, tc = _tib(table_fn, grid, keep, B_IN, cfg), _tib(table_fn, grid, keep, C_IN, cfg)
    need = btwn3.need_winters(len(gate["winters"]))
    nwin = sum(gate["c_wins"].values())
    enters = gate["brier_c"] < gate["brier_b"] and tc < tb and nwin >= need
    out["rule"] = {"runnable": True, "pairs": gate["pairs"], "brier_b": gate["brier_b"], "brier_c": gate["brier_c"],
                   "tib_b": tb, "tib_c": tc, "c_wins": nwin, "need_wins": need, "c_enters": bool(enters)}
    return out


def _tib(table_fn, grid, keep, inputs, cfg) -> float:
    per: dict = {}
    lines_f = cfg["score"]["tib_lines_f"]
    for f in lines_f:
        line = (f - 32) * 5 / 9 + 273.15
        lines = {"h32": line, "h31": line}
        rows = [r for r in add_wn3(table_fn(lines), grid, "s", lines, 1.0) if (r["night"], r["lead"]) in keep]
        for r in rows:
            m = r["krdu_min_s_k"]
            r["y_s"] = None if m is None else float(m < line - 1e-9)
        use = btleadfit.usable(rows, "s", C_IN)               # same pairs for B and C
        p, _ = btleadfit.lowo(use, "s", cfg, inputs)
        for r in use:
            k = (r["night"], r["lead"])
            per.setdefault(k, []).append((p[k] - r["y_s"]) ** 2)
    full = [np.mean(v) for v in per.values() if len(v) == len(lines_f)]
    return round(float(np.mean(full)), 5) if full else math.inf
