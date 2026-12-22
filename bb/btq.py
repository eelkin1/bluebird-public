"""The call model's cold input q at S + Delta for the labelled nights (level 2.4 segment 5).

Writes `data/backtest/ecall/q.csv` (q_s, q_s2, q_s4, q_06 per labelled night) and
`data/backtest/ecall/q_fit.json` (coefficients and leave-one-winter-out calibration per
checkpoint over the 252 backtest nights).
"""

from __future__ import annotations

import copy
import csv
import io
import json
import math

import numpy as np

from bb import backtest, btecall, btens, btfit, btnbm, btscore, config

SPECS = {"s": "shift_start", "s2": "shift_start+2h", "s4": "shift_start+4h", "06": "06:00"}
ISSUANCE = "16:22"


def cfg_at(spec: str, cfg: dict | None = None) -> dict:
    """The backtest config with checkpoint `s` moved to `spec` (other checkpoints unchanged)."""
    c = copy.deepcopy(cfg or config.load("backtest"))
    c["checkpoints"] = dict(c["checkpoints"], s=spec)
    return c


def spread_sd_k() -> float:
    off = config.load("climo")["proxy"]["baseline_offset"]["sd_k"]
    jit = config.load("kville")["app_jitter_k"]
    return math.sqrt(off ** 2 + jit ** 2)


def nodes(cfg: dict) -> list[tuple[float, float]]:
    mean = config.load("climo")["proxy"]["baseline_offset"]["mean_k"]
    return [(mean + d, w) for d, w in btscore.gh_nodes(spread_sd_k(), cfg["score"]["gh_points"])]


def nights_at(cfg: dict, base: dict[str, dict]) -> dict[str, dict]:
    """The nights table with truth recomputed at cfg's checkpoints; extra nights kept (no truth)."""
    out = {k: dict(v) for k, v in base.items()}
    for r in backtest.build(cfg):
        out[r["night"]] = {k: ("" if v is None else v) for k, v in r.items()}
    return out


def cal_large(p: dict[str, float], rows: list[dict]) -> dict:
    ys = {r["night"]: r["y_s"] for r in rows}
    common = [n for n in p if ys.get(n) is not None]
    mp = float(np.mean([p[n] for n in common]))
    my = float(np.mean([ys[n] for n in common]))
    return {"nights": len(common), "mean_p": round(mp, 3), "mean_y": round(my, 3), "cal_large": round(mp - my, 3)}


def q_at(spec: str, want: set[str], inp: btecall.Inputs | None = None) -> tuple[dict[str, float], dict]:
    """The shipped night-1 q (config fit.shipped, e.g."""
    inp = inp or btecall.Inputs()
    variants = btfit.shipped_variants()
    q, info, used = {}, {}, {}
    for v in variants:
        qv, iv = _q_variant(spec, want - set(q), inp, v)
        for n, p in qv.items():
            q[n] = p
            used[n] = v
        info[v] = iv
    out = dict(info[variants[0]])
    out["variants"] = {v: info[v] for v in variants[1:]}
    out["fallback_nights"] = sorted(n for n, v in used.items() if v != variants[0])
    out["variant"] = variants[0]
    return q, out


def _q_variant(spec: str, want: set[str], inp: btecall.Inputs, variant: str) -> tuple[dict[str, float], dict]:
    cfg = cfg_at(spec)
    nights = nights_at(cfg, inp.nights)
    names = btfit.inputs(variant, ISSUANCE)
    table = [r for r in btfit.table(cfg, nbm_rows=btnbm.features(inp.raw.nbm, cfg),
                                    ens_rows=btens.features(inp.raw.ens, cfg), obs=inp.raw.obs, nights=nights)
             if r["issuance"] == ISSUANCE]
    station = None
    if "wn3" in names:          # C or S (JC-90, prereg A2): x_wn3 from the night-1 archive pull
        from bb import btwn3
        station = btwn3.load_station(None)
        table = btwn3.add_wn3(table, station, bcfg=cfg)
    from bb import btstack
    train = btfit.usable(table, names, "s")
    models = btstack.lowo_variant_models(variant, table, ISSUANCE, "s", cfg)
    full = btstack.fit(variant, table, ISSUANCE, "s", cfg)
    base = backtest.lines_k()
    out, hits = {}, {}
    nd = nodes(cfg)
    for delta, wt in nd:
        lines = btscore.moved(base, -delta)
        rows = [r for r in btfit.table(cfg, nbm_rows=btnbm.features(inp.raw.nbm, cfg, lines=lines),
                                       ens_rows=btens.features(inp.raw.ens, cfg, lines=lines), obs=inp.raw.obs,
                                       line_k=lines["h32"], nights=nights)
                if r["issuance"] == ISSUANCE and r["night"] in want]
        if station is not None:
            from bb import btwn3
            rows = btwn3.add_wn3(rows, station, lines, bcfg=cfg)
        rows = [r for r in rows if all(r.get(k) is not None for k in btfit.columns(names, "s"))]
        for w, m in models.items():
            te = [r for r in rows if r["winter"] == w]
            if te:
                for r, p in zip(te, m.predict(btfit.matrix(te, names, "s"))):
                    out[r["night"]] = out.get(r["night"], 0.0) + wt * float(p)
                    hits[r["night"]] = hits.get(r["night"], 0) + 1
    q = {n: p for n, p in out.items() if hits[n] == len(nd)}
    lowo = {}
    for w, m in models.items():
        te = [r for r in train if r["winter"] == w]
        lowo |= {r["night"]: float(p) for r, p in zip(te, m.predict(btfit.matrix(te, names, "s")))} if te else {}
    coef = full.as_dict() if variant == "S" else full.as_dict(names)
    info = {"spec": spec, "coefficients": coef | {"nights": len(train)},
            "lowo_unspread": cal_large(lowo, train)}
    return q, info


def run() -> dict:
    labs = btecall.observable(btecall.labels())
    want = {r["night_ET"] for r in labs}
    inp = btecall.Inputs()
    qs, fits = {}, {}
    for key, spec in SPECS.items():
        qs[key], fits[key] = q_at(spec, want, inp)
    d = config.ROOT / config.load("backtest")["ecall"]["out_dir"]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["night", "q_s", "q_s2", "q_s4", "q_06"])
    for n in sorted(want):
        w.writerow([n] + [("" if n not in qs[k] else round(qs[k][n], 4)) for k in SPECS])
    (d / "q.csv").write_text(buf.getvalue())
    res = {"issuance": ISSUANCE, "spread_sd_k": round(spread_sd_k(), 4), "fits": fits,
           "missing": {k: sorted(want - set(v)) for k, v in qs.items()}}
    (d / "q_fit.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return res
