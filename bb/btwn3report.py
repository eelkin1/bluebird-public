"""The WeatherNext 3 entry test's "reported either way" numbers (ops/prereg/wn3-entry.md section 6).
Side level WN3, after the verdict. Changes no decision and nothing live.

For night 1 (gate cell 16:22, S) and nights 2-7 (S, pooled over leads), on the same common
nights the verdict used:
- Brier of B, C (leave-one-winter-out) and of WN3 alone: its own uncalibrated max_h P_h
  (the logistic of x_wn3, so clipped to 0.01..0.99), scored as a stand-alone issuer;
- calibration-in-the-large (mean p minus observed frequency) and calibration slope
  (btscore.calibration_slope) for each;
- the same Brier per winter (and per lead for nights 2-7).
"""
from __future__ import annotations

import argparse
import json
import sys

import numpy as np

from bb import btfit, btleadfit, btscore, btwn3, btwn3lead, config


def _sig(x: float) -> float:
    return 1 / (1 + float(np.exp(-x)))


def scores(p: list[float], y: list[float]) -> dict:
    p, y = list(map(float, p)), list(map(float, y))
    return {"brier": round(btwn3.brier(p, y), 5),
            "in_the_large": round(float(np.mean(p) - np.mean(y)), 4),
            "slope": round(btscore.calibration_slope(p, y), 3)}


def block(keys: list, y: dict, preds: dict[str, dict], group) -> dict:
    """{issuer: scores} overall plus Brier by group(key)."""
    out = {name: scores([pr[k] for k in keys], [y[k] for k in keys]) for name, pr in preds.items()}
    by: dict = {}
    for g in sorted({group(k) for k in keys}):
        ks = [k for k in keys if group(k) == g]
        by[str(g)] = {"n": len(ks), **{name: round(btwn3.brier([pr[k] for k in ks], [y[k] for k in ks]), 5)
                                        for name, pr in preds.items()}}
    return {"n": len(keys), "issuers": out, "by": by}


def night1(raw: btwn3.WN3Raw, cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    use = btwn3.common(raw.table(cfg=cfg), btwn3.ISS, btwn3.CP)
    c = btwn3.CP
    y = {r["night"]: r[f"y_{c}"] for r in use}
    winter = {r["night"]: r["winter"] for r in use}
    pb = btfit.lowo(use, btfit.inputs("B", btwn3.ISS), c, cfg)
    pc = btfit.lowo(use, btfit.inputs("C", btwn3.ISS), c, cfg)
    pw = {r["night"]: _sig(r[f"x_wn3_{c}"]) for r in use}
    keys = sorted(pb)
    return {"cell": f"{btwn3.ISS}|{c}", **block(keys, y, {"B": pb, "C": pc, "WN3 alone": pw}, winter.get)}


def nights_2_7(table_fn, grid: dict, cfg: dict | None = None) -> dict:
    """`table_fn(lines)` as in btwn3lead.evaluate (None = the K-ville lines)."""
    cfg = cfg or config.load("backtest")
    use = btleadfit.usable(btwn3lead.add_wn3(table_fn(None), grid, "s"), "s", btwn3lead.C_IN)
    key = lambda r: (r["night"], r["lead"])
    y = {key(r): r["y_s"] for r in use}
    winter = {key(r): r["winter"] for r in use}
    pb, _ = btleadfit.lowo(use, "s", cfg, btwn3lead.B_IN)
    pc, _ = btleadfit.lowo(use, "s", cfg, btwn3lead.C_IN)
    pw = {key(r): _sig(r["x_wn3"]) for r in use}
    keys = sorted(pb)
    preds = {"B": pb, "C": pc, "WN3 alone": pw}
    out = {"cell": "s pooled", **block(keys, y, preds, winter.get)}
    out["by_lead"] = block(keys, y, preds, lambda k: k[1])["by"]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.btwn3report")
    ap.add_argument("--write", action="store_true", help="write reports/wn3_section6.json")
    a = ap.parse_args(argv)
    res = {"night_1": night1(btwn3.WN3Raw(btscore.Raw(), btwn3.load_station())),
           "nights_2_7": nights_2_7(lambda lines, r=btleadfit.load_raw(): btleadfit.table(r, lines),
                                    btwn3lead.load_grid()),
           "note": "WN3 alone = its own max_h P_h, uncalibrated; every archive winter is a reforecast."}
    print(json.dumps(res, indent=1, sort_keys=True))
    if a.write:
        p = config.ROOT / "reports" / "wn3_section6.json"
        p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(f"wrote {p.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
