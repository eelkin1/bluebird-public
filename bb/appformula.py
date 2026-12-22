"""The two-number "app as odds" formula (prereg 2.4 amendment 5; level 2.4 segment 17).

p = logistic(a + b·x), x = (32 - app low °F) / 2, fitted once on the backtest's NBM app low at
lead 1 (amendment 3's app) with the call model's priors, then frozen in
`data/backtest/ecall/app_formula.json`. Used to score TWC's forecast low as odds in the live
comparison, so a Bluebird win means it knows more than the app, not just that odds beat yes/no.
"""

from __future__ import annotations

import json
import math

from bb import btecall, callmodel, config, vsapp2

PATH = "app_formula.json"


def x_of(low_f: float) -> float:
    return (32.0 - low_f) / 2.0


def prob(theta: dict, low_f: float) -> float:
    z = theta["a"] + theta["b"] * x_of(low_f)
    return 1 / (1 + math.exp(-z))


def fit_all(cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    low = vsapp2.app_lows(cfg)
    rows = [r for r in callmodel.nights(cfg) if not r["decided_1622"] and (r["night"], 1) in low]
    call = callmodel.fit([x_of(low[(r["night"], 1)]) for r in rows], [r["y"] for r in rows], [0.0] * len(rows))
    tr = vsapp2.truths(cfg)
    ph = [(n, t["y"]) for n, t in sorted(tr.items()) if (n, 1) in low]
    phys = callmodel.fit([x_of(low[(n, 1)]) for n, _ in ph], [y for _, y in ph], [0.0] * len(ph))
    keep = lambda th: {"a": round(float(th["a"]), 4), "b": round(float(th["b"]), 4)}
    return {"x": "(32 - app low F) / 2", "source": "NBM app low at lead 1 (amendment 3)",
            "call": {**keep(call), "nights": len(rows)}, "phys": {**keep(phys), "nights": len(ph)}}


def load(cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    return json.loads((config.ROOT / cfg["ecall"]["out_dir"] / PATH).read_text())


def write(res: dict, cfg: dict | None = None):
    cfg = cfg or config.load("backtest")
    p = config.ROOT / cfg["ecall"]["out_dir"] / PATH
    p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return p
