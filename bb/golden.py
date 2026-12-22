"""Golden nights for `bb grace` (K-ville addendum 6, level 2.4; rigor addendum R10).

Each golden night is scored with the call model refitted without the night's whole spell (a
night outside any spell: without that night), at the chosen Delta, with q from the fold that
leaves out its winter; the all-night fit is reported beside it, labelled in-sample. Number A
and B come from `bb/grace.py`. Bands come from what happened; a miss is investigated and
recorded, never tuned away (prereg 2.4 section 11). Writes `data/backtest/ecall/golden.json`.
"""

from __future__ import annotations

import json

import numpy as np

from bb import callmodel, config, grace

BANDS = {
    "2025-01-19": {"what": "late-evening cold call", "a_min": 0.6},
    "2026-01-23": {"what": "storm, announced in the afternoon", "a_min": 0.8},
    "2026-01-24": {"what": "night after the storm grace (continuation)", "a_min": 0.8},
    "2026-02-04": {"what": "ice pre-call, temperatures above the line until about 04:00",
                   "a_min": 0.5, "dominant": "ice"},
    "2025-01-13": {"what": "tented at the shift's start, released during it", "a_max": 0.5, "b_min": 0.2},
    "2026-02-18": {"what": "mild White night, tented", "a_max": 0.3},
}


def score_night(r: dict, theta: dict, dl: int) -> dict:
    pc = float(callmodel.predict(theta, [r[f"x{dl}"]], [0.0])[0])
    paths = {"cold": pc, "ice": r["p_ice"], "snow": r["p_snow"], "nws": r.get("p_nws", 0.0), "other": r["p_other"]}
    a = grace.number_a(paths, programmed=False)
    b = min(grace.number_b(r["q_s"], max(r["q_06"], r["q_s"])), 1.0 - a["number_a"])
    return {"number_a": round(a["number_a"], 3), "number_b": round(b, 3), "dominant": a["dominant"],
            "paths": {k: round(v, 3) for k, v in paths.items()}}


def check(band: dict, s: dict) -> list[str]:
    miss = []
    if "a_min" in band and s["number_a"] < band["a_min"]:
        miss.append(f"A {s['number_a']} < {band['a_min']}")
    if "a_max" in band and s["number_a"] > band["a_max"]:
        miss.append(f"A {s['number_a']} > {band['a_max']}")
    if "b_min" in band and s["number_b"] < band["b_min"]:
        miss.append(f"B {s['number_b']} < {band['b_min']}")
    if "dominant" in band and s["dominant"] != band["dominant"]:
        miss.append(f"dominant {s['dominant']} != {band['dominant']}")
    return miss


def run(cfg: dict | None = None) -> dict:
    cm = json.loads((config.ROOT / config.load("backtest")["ecall"]["out_dir"] / "callmodel.json").read_text())
    dl = int(cm["delta"]["chosen"])
    rows = callmodel.nights(cfg)
    fitrows = [r for r in rows if not r["decided_1622"]]
    by = {r["night"]: r for r in rows}
    full = callmodel.fit([r[f"x{dl}"] for r in fitrows], [r["y"] for r in fitrows], [r["k"] for r in fitrows])
    out = {"delta_h": dl, "nights": {}}
    for night, band in BANDS.items():
        r = by[night]
        tr = [x for x in fitrows if x["spell"] != r["spell"] and x["night"] != night]
        th = callmodel.fit([x[f"x{dl}"] for x in tr], [x["y"] for x in tr], [x["k"] for x in tr])
        oos, ins = score_night(r, th, dl), score_night(r, full, dl)
        out["nights"][night] = {
            **band, "graced": bool(r["y"]), "decided_1622": r["decided_1622"], "spell": r["spell"],
            "left_out_nights": len(fitrows) - len(tr), "q_s": round(r["q_s"], 3),
            "storm_warning_or_continuation": r["storm_prev"], "fold": {"a": round(th["a"], 3), "b": round(th["b"], 3)},
            "out_of_sample": oos, "in_sample": ins, "misses": check(band, oos), "misses_in_sample": check(band, ins)}
    out["passed"] = sum(1 for v in out["nights"].values() if not v["misses"])
    out["of"] = len(BANDS)
    return out


def write(res: dict) -> None:
    p = config.ROOT / config.load("backtest")["ecall"]["out_dir"] / "golden.json"
    p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
