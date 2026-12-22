"""Bluebird vs "just check the app" (prereg 2.4 amendment 2; level 2.4 segment 9).

The app stand-in is the 16:22 NBM core hourly mean at the 27708 point, its lowest value from
18:00 to S, in °F. App-1: 0.95 if <= 32 °F else 0.05. App-2: 0.95 if <= 32, 0.5 if <= 35,
else 0.05. Bluebird: p_wx at the chosen Delta from the leave-one-spell-out folds. Scored on the
38 fit nights; the 9 decided-before-16:22 nights are reported separately. Writes
`data/backtest/ecall/vsapp.json`.
"""

from __future__ import annotations

import json
from datetime import date

import numpy as np

from bb import btecall, btnbm, callmodel, config

BORDER_F = (33.0, 38.0)


def app1(low_f: float) -> float:
    return 0.95 if low_f <= 32.0 else 0.05


def app2(low_f: float) -> float:
    return 0.95 if low_f <= 32.0 else (0.5 if low_f <= 35.0 else 0.05)


def k_to_f(k: float) -> float:
    return (k - 273.15) * 1.8 + 32


def app_lows(want: set[str], inp: btecall.Inputs | None = None) -> dict[str, float]:
    inp = inp or btecall.Inputs()
    rows = btnbm.features([r for r in inp.raw.nbm if r["night"] in want])
    return {r["night"]: k_to_f(r["core_minmean_s_k"]) for r in rows
            if r["issuance"] == "16:22" and r["point"] == "zip27708" and r["core_minmean_s_k"] is not None}


def scores(p, y) -> dict:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return {"n": int(len(y)), "brier": round(float(np.mean((p - y) ** 2)), 4),
            "log": round(float(np.mean(callmodel.log_score(p, y))), 4),
            "accuracy": round(float(np.mean((p >= 0.5) == (y == 1))), 3)}


def ranking(items: list[dict], key: str, cfg: dict) -> dict:
    """Mean over weeks of (graced rate of the top 2 by `key` - week's graced rate)."""
    weeks: dict[str, list[dict]] = {}
    for it in items:
        weeks.setdefault(btecall.week_start(date.fromisoformat(it["night"]), cfg).isoformat(), []).append(it)
    diffs = []
    for wk, xs in sorted(weeks.items()):
        if len(xs) < 3:
            continue
        top = sorted(xs, key=lambda x: (-x[key], x["night"]))[:2]
        diffs.append(np.mean([t["y"] for t in top]) - np.mean([x["y"] for x in xs]))
    return {"weeks": len(diffs), "mean_gain": round(float(np.mean(diffs)), 3) if diffs else None}


def run(cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    sc = cfg["score"]
    cm = json.loads((config.ROOT / cfg["ecall"]["out_dir"] / "callmodel.json").read_text())
    dl = int(cm["delta"]["chosen"])
    rows = callmodel.nights(cfg)
    fitrows = [r for r in rows if not r["decided_1622"]]
    bb = callmodel.cv(fitrows, dl, "spell")
    lows = app_lows({r["night"] for r in rows})
    blk = {r["night"]: r["spell"] for r in rows}
    items = [{"night": r["night"], "y": r["y"], "bb": bb[r["night"]], "low_f": round(lows[r["night"]], 1),
              "app1": app1(lows[r["night"]]), "app2": app2(lows[r["night"]]),
              "app_cold": -lows[r["night"]]} for r in fitrows if r["night"] in lows]

    def block(subset):
        return {name: scores([x[name] for x in subset], [x["y"] for x in subset]) for name in ("bb", "app1", "app2")}

    def diff_ci(subset, app):
        d = lambda xs: float(np.mean([(x[app] - x["y"]) ** 2 - (x["bb"] - x["y"]) ** 2 for x in xs]))
        lo, hi = btecall.spell_boot(d, subset, lambda x: blk[x["night"]], sc["n_boot"], sc["seed"], sc["level"])
        return {"brier_gain": round(d(subset), 4), "ci90": [round(lo, 4), round(hi, 4)], "clear": lo > 0}

    border = [x for x in items if BORDER_F[0] <= x["low_f"] <= BORDER_F[1]]
    res = {"delta_h": dl, "nights": len(items), "missing_app_low": sorted({r["night"] for r in fitrows} - set(lows)),
           "all": block(items), "vs_app1": diff_ci(items, "app1"), "vs_app2": diff_ci(items, "app2"),
           "borderline": {"range_f": list(BORDER_F), **({"scores": block(border)} if border else {}),
                          "nights": len(border)},
           "ranking": {"bluebird": ranking(items, "bb", cfg), "app": ranking(items, "app_cold", cfg)},
           "items": items}
    if len(border) >= 3:
        res["borderline"]["vs_app2"] = diff_ci(border, "app2")
    decided = [r for r in rows if r["decided_1622"] and r["night"] in lows]
    full = callmodel.fit([r[f"x{dl}"] for r in rows], [r["y"] for r in rows], [r["k"] for r in rows])
    pd = callmodel.predict(full, [r[f"x{dl}"] for r in decided], [r["k"] for r in decided])
    res["decided_1622"] = {"nights": len(decided),
                           "bb_in_sample": scores(pd, [r["y"] for r in decided]),
                           "app1": scores([app1(lows[r["night"]]) for r in decided], [r["y"] for r in decided])}
    (config.ROOT / cfg["ecall"]["out_dir"] / "vsapp.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return res
