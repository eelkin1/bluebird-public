"""    python -m bb.btwn3owed [--write]       # writes reports/wn3_owed.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from bb import backtest, btfit, btleadfit, btscore, btstack, btwn3, btwn3lead, config

ISS, C = btwn3.ISS, btwn3.CP


def _b(p: dict, y: dict, keys) -> float:
    keys = list(keys)
    return round(btwn3.brier([p[k] for k in keys], [y[k] for k in keys]), 5)


def _table(preds: dict[str, dict], y: dict, winter: dict) -> dict:
    keys = sorted(set.intersection(*[set(p) for p in preds.values()]))
    out = {"n": len(keys), "all": {n: _b(p, y, keys) for n, p in preds.items()}, "by_winter": {}}
    for w in sorted({winter[k] for k in keys}):
        ks = [k for k in keys if winter[k] == w]
        out["by_winter"][str(w)] = {"n": len(ks), **{n: _b(p, y, ks) for n, p in preds.items()}}
    return out


def night1_preds(rows: list[dict], drop: set[int] = frozenset()) -> tuple[dict, dict, dict]:
    """({model: {night: p}}, y, winter) for B6, B3, C3 and S on the common WN3 nights."""
    cfg = config.load("backtest")
    rows = [r for r in rows if r["issuance"] == ISS and r["winter"] not in drop]
    common = btwn3.common(rows, ISS, C)
    keep = {r["night"] for r in common}
    b_names = btfit.inputs("B", ISS)
    b6_rows = btfit.usable(rows, b_names, C)
    b6 = {n: p for n, p in btfit.lowo(b6_rows, b_names, C, cfg).items() if n in keep}
    b3 = btfit.lowo(common, b_names, C, cfg)
    c3 = btfit.lowo(common, btfit.inputs("C", ISS), C, cfg)
    s, _, _ = btstack._lowo_pair(rows, keep, ISS, C, cfg)
    y = {r["night"]: r[f"y_{C}"] for r in common}
    winter = {r["night"]: r["winter"] for r in common}
    return {"B6": b6, "B3": b3, "C3": c3, "S": s}, y, winter


def leads_preds(lead_rows: list[dict], grid: dict, drop: set[int] = frozenset()) -> tuple[dict, dict, dict]:
    cfg = config.load("backtest")
    rows = [r for r in btwn3lead.add_wn3(lead_rows, grid, "s") if r["winter"] not in drop]
    common = btleadfit.usable(rows, "s", btwn3lead.C_IN)
    key = lambda r: (r["night"], r["lead"])
    keep = {key(r) for r in common}
    b6, _ = btleadfit.lowo(btleadfit.usable(rows, "s", btwn3lead.B_IN), "s", cfg, btwn3lead.B_IN)
    b3, _ = btleadfit.lowo(common, "s", cfg, btwn3lead.B_IN)
    c3, _ = btleadfit.lowo(common, "s", cfg, btwn3lead.C_IN)
    y = {key(r): r["y_s"] for r in common}
    winter = {key(r): r["winter"] for r in common}
    return {"B6": {k: v for k, v in b6.items() if k in keep}, "B3": b3, "C3": c3}, y, winter


def grid_vs_station(rows: list[dict], grid: dict) -> dict:
    """Night-1 C with the grid feature vs the station feature, on nights that have both."""
    cfg = config.load("backtest")
    lines = backtest.lines_k()
    w32 = float(config.load("kville")["threshold"]["w32"])
    clip = tuple(cfg["fit"]["logit_clip"])
    rows = [r for r in rows if r["issuance"] == ISS]
    g = []
    for r in rows:
        rec = grid.get(r["night"])          # lead 1: the issuance day is the night's own date
        r2 = dict(r)
        r2[f"x_wn3_{C}"] = btwn3lead.grid_x(rec, date.fromisoformat(r["night"]), C, lines, w32, clip) if rec else None
        g.append(r2)
    st = {r["night"]: r for r in btwn3.common(rows, ISS, C)}
    gr = {r["night"]: r for r in btwn3.common(g, ISS, C)}
    both = sorted(set(st) & set(gr))
    names_b, names_c = btfit.inputs("B", ISS), btfit.inputs("C", ISS)
    pb = btfit.lowo([st[n] for n in both], names_b, C, cfg)
    pst = btfit.lowo([st[n] for n in both], names_c, C, cfg)
    pgr = btfit.lowo([gr[n] for n in both], names_c, C, cfg)
    y = {n: st[n][f"y_{C}"] for n in both}
    winter = {n: st[n]["winter"] for n in both}
    import numpy as np
    xs = [st[n][f"x_wn3_{C}"] for n in both]
    xg = [gr[n][f"x_wn3_{C}"] for n in both]
    sig = lambda x: 1 / (1 + float(np.exp(-x)))
    out = _table({"B3": pb, "C station": pst, "C grid": pgr}, y, winter)
    out["feature_correlation"] = round(float(np.corrcoef(xs, xg)[0, 1]), 3)
    out["alone"] = {"station": _b({n: sig(st[n][f"x_wn3_{C}"]) for n in both}, y, both),
                    "grid": _b({n: sig(gr[n][f"x_wn3_{C}"]) for n in both}, y, both)}
    return out


def piecewise_linear(base_rows: list[dict], station: dict) -> dict:
    cfg = config.load("backtest")
    lines = backtest.lines_k()
    nrm = {r["night"]: r for r in btwn3.common(
        [r for r in btwn3.add_wn3(base_rows, station, lines) if r["issuance"] == ISS], ISS, C)}
    pwl = {r["night"]: r for r in btwn3.common(
        [r for r in btwn3.add_wn3(base_rows, station, lines, cdf="pwl") if r["issuance"] == ISS], ISS, C)}
    both = sorted(set(nrm) & set(pwl))
    names_b, names_c = btfit.inputs("B", ISS), btfit.inputs("C", ISS)
    preds = {"B3": btfit.lowo([nrm[n] for n in both], names_b, C, cfg),
             "C normal": btfit.lowo([nrm[n] for n in both], names_c, C, cfg),
             "C piecewise-linear": btfit.lowo([pwl[n] for n in both], names_c, C, cfg)}
    y = {n: nrm[n][f"y_{C}"] for n in both}
    winter = {n: nrm[n]["winter"] for n in both}
    out = _table(preds, y, winter)
    out["note"] = ("Piecewise-linear quantile curve through p10, p50, p90 with flat tails "
                   "(P = 0 below p10, 1 above p90), clipped like the normal feature.")
    return out


def run() -> dict:
    station = btwn3.load_station()
    grid = btwn3lead.load_grid()
    base = btscore.Raw().table()
    rows = btwn3.add_wn3(base, station)
    lead_rows = btleadfit.table(btleadfit.load_raw())
    n1 = _table(*night1_preds(rows))
    l27 = _table(*leads_preds(lead_rows, grid))
    n1_x = _table(*night1_preds(rows, {2026}))
    l27_x = _table(*leads_preds(lead_rows, grid, {2026}))
    return {"six_winter_context": {"night_1": n1, "nights_2_7": l27},
            "night1_grid_vs_station": grid_vs_station(rows, grid),
            "piecewise_linear": piecewise_linear(base, station),
            "no_2026": {"night_1": n1_x, "nights_2_7": l27_x},
            "note": ("Leave-one-winter-out Brier, lower is better. Every archive winter is a reforecast. "
                     "S is post hoc (prereg A2). Reported only; no decision changes.")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.btwn3owed")
    ap.add_argument("--write", action="store_true", help="write reports/wn3_owed.json")
    a = ap.parse_args(argv)
    res = run()
    print(json.dumps(res, indent=1, sort_keys=True))
    if a.write:
        p = config.ROOT / "reports" / "wn3_owed.json"
        p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(f"wrote {p.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
