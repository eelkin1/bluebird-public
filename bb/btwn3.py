"""The pre-registered WeatherNext 3 entry test, night 1 (ops/prereg/wn3-entry.md sections 3-4;
JC-90). Side level WN3, segment 8.

- x_wn3 per night and checkpoint c: for every valid hour from 18:00 local to c (native hourly
  axis, no interpolation), mu = p50, sigma = max((p90 - p10) / (2 x 1.2816), 0.5 K),
  P_h = w32 Phi((H32 - mu)/sigma) + (1 - w32) Phi((H31 - mu)/sigma); x_wn3 = L(max_h P_h). A night
  is scored only if every hour is in the run. Station head from the Zarr archive pull.
- Models B (shipping, JC-75) and C = B + x_wn3, refitted on exactly the common nights, scored
  leave-one-winter-out over the covered winters only; Brier and threshold-integrated Brier with
  x_wn3 recomputed at each line.
- Entry rule on the gate cell (16:22, S): C's pooled Brier and TIB both lower, and lower Brier
  in at least ceil(2/3 x winters) winters; fewer than 2 covered winters -> zero weight.

    python -m bb.btwn3 [--write]      (needs the archive pull complete; reports which nights)

Nights 2-7 (section 5, amendment A1: 0.1 deg grid temperature from BigQuery): bb/btwn3lead.py,
run by the same command.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import backtest, btfit, config, wn3archive

ISS, CP = "16:22", "s"           # the gate cell (btscore.GATE)


def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def load_station(ref: str | None = "origin/main") -> dict[str, dict]:
    """Night -> ok record of the night-1 station-head pull (statuses missing/error dropped)."""
    return {n: r for n, r in wn3archive.done_nights(None, ref).items() if r.get("status") == "ok"}


def pwl_cdf(x: float, p10: float, p50: float, p90: float) -> float:
    """P(T < x) from a piecewise-linear quantile curve through (0.1, p10), (0.5, p50), (0.9, p90)
    with flat tails beyond (prereg section 3, "reported only"): 0 below p10, 1 above p90."""
    if x <= p10:
        return 0.0 if x < p10 else 0.1
    if x >= p90:
        return 1.0 if x > p90 else 0.9
    if x <= p50:
        return 0.1 + 0.4 * (x - p10) / max(p50 - p10, 1e-9)
    return 0.5 + 0.4 * (x - p50) / max(p90 - p50, 1e-9)


def wn3_x(rec: dict, night: date, c: str, lines: dict, w32: float, cfg: dict | None = None,
          clip=(0.01, 0.99), bcfg: dict | None = None, cdf: str = "normal") -> float | None:
    """x_wn3 at checkpoint c (None unless every hour 18:00..c is in the record). cdf "pwl" is the
    prereg's reported-only piecewise-linear variant; "normal" is the scored feature."""
    cfg = cfg or config.load("wn3")
    k = cfg["kville"]
    tz = config.load("places")["places"][k["point"]]["tz"]
    init = datetime.strptime(rec["init"], "%Y-%m-%dT%HZ").replace(tzinfo=timezone.utc)
    start = backtest.checkpoint_utc(night, "18:00", tz)
    end = backtest.checkpoints(night, bcfg or config.load("backtest"))[c]   # handles shift_start+Nh
    pos = {int(h): i for i, h in enumerate(rec["lead_h"])}
    probs = []
    t = start
    while t <= end:
        h = int((t - init).total_seconds() // 3600)
        if h not in pos:
            return None
        i = pos[h]
        p10, p50, p90 = rec["p10"][i], rec["p50"][i], rec["p90"][i]
        if cdf == "pwl":
            probs.append(w32 * pwl_cdf(lines["h32"], p10, p50, p90) + (1 - w32) * pwl_cdf(lines["h31"], p10, p50, p90))
        else:
            sigma = max((p90 - p10) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
            probs.append(w32 * _phi((lines["h32"] - p50) / sigma) + (1 - w32) * _phi((lines["h31"] - p50) / sigma))
        t += timedelta(hours=1)
    if not probs:
        return None
    return btfit.L(max(probs), clip)


def _clock(night: date, c: str, bcfg: dict | None = None) -> str:
    """Checkpoint c's local clock time; `bcfg` may move it (btq.cfg_at, e.g. S -> 06:00)."""
    hhmm = (bcfg or config.load("backtest"))["checkpoints"][c]
    return backtest.shift_start(night) if hhmm == "shift_start" else hhmm


def add_wn3(rows: list[dict], station: dict[str, dict], lines: dict | None = None,
            w32: float | None = None, bcfg: dict | None = None, cdf: str = "normal") -> list[dict]:
    """Rows from btfit.table / Raw.table with x_wn3_<c> and raw_wn3_<c> added (None if absent)."""
    lines = lines or backtest.lines_k()
    w32 = float(config.load("kville")["threshold"]["w32"]) if w32 is None else w32
    clip = tuple(config.load("backtest")["fit"]["logit_clip"])
    out = []
    for r in rows:
        r = dict(r)
        rec = station.get(r["night"])
        night = date.fromisoformat(r["night"])
        for c in backtest.CPS:
            x = wn3_x(rec, night, c, lines, w32, clip=clip, bcfg=bcfg, cdf=cdf) if rec else None
            r[f"x_wn3_{c}"] = x
            r[f"raw_wn3_{c}"] = None if x is None else 1 / (1 + math.exp(-x))
        out.append(r)
    return out


class WN3Raw:
    """btscore.Raw with x_wn3 recomputed at whatever lines the caller asks for."""

    def __init__(self, raw, station: dict[str, dict]):
        self.raw, self.station = raw, station

    def table(self, lines: dict | None = None, w32: float | None = None, cfg: dict | None = None) -> list[dict]:
        return add_wn3(self.raw.table(lines, w32, cfg), self.station, lines or backtest.lines_k(), w32)


def need_winters(n: int) -> int:
    return math.ceil(2 * n / 3)


def common(rows: list[dict], iss: str, c: str) -> list[dict]:
    names_c = btfit.inputs("C", iss)
    return btfit.usable([r for r in rows if r["issuance"] == iss], names_c, c)


def brier(p, y) -> float:
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def tib(raw: WN3Raw, variant: str, keep: set[str], cfg: dict) -> dict:
    """Threshold-integrated Brier on the gate cell: single lines 28..36 F, each refitted LOWO on
    the common nights with every input (x_wn3 included) recomputed at the line."""
    names = btfit.inputs(variant, ISS)
    per_night: dict[str, list[float]] = {}
    lines_f = cfg["score"]["tib_lines_f"]
    for f in lines_f:
        line = (f - 32) * 5 / 9 + 273.15
        rows = [r for r in raw.table({"h32": line, "h31": line}, w32=1.0, cfg=cfg)
                if r["issuance"] == ISS and r["night"] in keep]
        for r in rows:
            m = r[f"krdu_min_{CP}_k"]
            r[f"y_{CP}"] = None if m is None else float(m < line - 1e-9)
        use = btfit.usable(rows, btfit.inputs("C", ISS), CP)     # same nights for B and C
        p = btfit.lowo(use, names, CP, cfg)
        y = {r["night"]: r[f"y_{CP}"] for r in use}
        for n in p:
            per_night.setdefault(n, []).append((p[n] - y[n]) ** 2)
    full = {n: v for n, v in per_night.items() if len(v) == len(lines_f)}
    return {"nights": len(full), "tib": round(float(np.mean([np.mean(v) for v in full.values()])), 5) if full else None}


def evaluate(raw: WN3Raw, cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    rows = raw.table(cfg=cfg)
    out: dict = {"cells": {}}
    for iss in btfit.ISSUANCES:
        for c in backtest.CPS:
            use = common(rows, iss, c)
            if not use:
                continue
            winters = sorted({r["winter"] for r in use})
            if len(winters) < 2:      # leave-one-winter-out needs two winters
                out["cells"][f"{iss}|{c}"] = {"nights": len(use), "winters": winters}
                continue
            y = {r["night"]: r[f"y_{c}"] for r in use}
            pb = btfit.lowo(use, btfit.inputs("B", iss), c, cfg)
            pc = btfit.lowo(use, btfit.inputs("C", iss), c, cfg)
            ns = sorted(pb)
            cell = {"nights": len(ns), "winters": sorted({r["winter"] for r in use}),
                    "brier_b": round(brier([pb[n] for n in ns], [y[n] for n in ns]), 5),
                    "brier_c": round(brier([pc[n] for n in ns], [y[n] for n in ns]), 5)}
            wins = {}
            for w in cell["winters"]:
                wn = [r["night"] for r in use if r["winter"] == w]
                wins[str(w)] = brier([pc[n] for n in wn], [y[n] for n in wn]) < brier([pb[n] for n in wn], [y[n] for n in wn])
            cell["c_wins"] = wins
            out["cells"][f"{iss}|{c}"] = cell
    gate = out["cells"].get(f"{ISS}|{CP}")
    if not gate or len(gate["winters"]) < 2 or "brier_b" not in gate:
        out["rule"] = {"runnable": False, "c_enters": False,
                       "why": "fewer than 2 covered winters: WN3 stays at zero weight this season"}
        return out
    keep = {r["night"] for r in common(rows, ISS, CP)}
    tb, tc = tib(raw, "B", keep, cfg), tib(raw, "C", keep, cfg)
    need = need_winters(len(gate["winters"]))
    nwin = sum(gate["c_wins"].values())
    enters = gate["brier_c"] < gate["brier_b"] and tc["tib"] < tb["tib"] and nwin >= need
    late = out["cells"].get(f"21:34|{CP}")
    out["rule"] = {"runnable": True, "nights": gate["nights"], "brier_b": gate["brier_b"], "brier_c": gate["brier_c"],
                   "tib_b": tb["tib"], "tib_c": tc["tib"], "tib_nights": tb["nights"], "c_wins": nwin,
                   "need_wins": need, "c_enters": bool(enters),
                   "c_at_2134": bool(enters and late and late["brier_c"] < late["brier_b"])}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.btwn3")
    ap.add_argument("--write", action="store_true", help="write reports/wn3_entry.json")
    ap.add_argument("--allow-incomplete", action="store_true", help="for code checks only; never a verdict")
    a = ap.parse_args(argv)
    cov = wn3archive.coverage(ref="origin/main")
    print(wn3archive.coverage_md(cov), end="")
    cfg = config.load("wn3")
    grid_left = sum(1 for w in cfg["archive"]["winters"] for n in wn3archive.grid_days(w, cfg)
                    if n.isoformat() not in wn3archive.done_nights(None, "origin/main", wn3archive.GRID_SCHEMA,
                                                                   cfg["archive"]["grid_dir"]))
    print(f"grid issuance days not pulled yet: {grid_left}")
    if (not cov["complete"] or grid_left) and not a.allow_incomplete:
        print("archive pull not complete: no verdict (the test runs once, on the full archive)")
        return 1
    from bb import btscore
    res = evaluate(WN3Raw(btscore.Raw(), load_station()))
    res["coverage"] = cov
    from bb import btleadfit, btwn3lead
    lraw = btleadfit.load_raw()
    res["nights_2_7"] = btwn3lead.evaluate(lambda lines: btleadfit.table(lraw, lines), btwn3lead.load_grid())
    print("night 1:", json.dumps(res["rule"], indent=1))
    print("nights 2-7:", json.dumps(res["nights_2_7"]["rule"], indent=1))
    if a.write:
        p = config.ROOT / "reports" / "wn3_entry.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(f"wrote {p.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
