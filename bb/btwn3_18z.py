"""The pre-registered WeatherNext 18Z ladder test (ops/prereg/wn3-18z-ladder.md; JC-104; level 4.1
segment 9).

Decision cell 21:34 x S. S12 = the live 21:34 stacked model (z from the 12Z run, 06Z fallback);
S18 = the same model with z from the 18Z run, (a, b) and z's standardisation refitted, B6
unchanged. Both fitted and scored on exactly the same nights (every B6 input, x_obs, a 12Z/06Z
record and an 18Z record), leave-one-winter-out over the WN3 winters with B6 also leaving the test
winter out. S18 is adopted only if pooled Brier and threshold-integrated Brier (28..36 F, every input
recomputed at the line) are both lower and Brier is lower in ceil(2/3 x winters) winters; fewer than
2 winters: not runnable, 18Z stays uncounted.

Reported only (never decide): the 21:34 x 02:00 cell; S12's coefficients applied to the 18Z z (no
refit); WN3 alone from 18Z vs 12Z; the piecewise-linear CDF feature.

    python -m bb.btwn3_18z coverage    (statuses only: never reads a forecast value)
    python -m bb.btwn3_18z [--write]   (refuses until the 18Z pull is complete; --write once)
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

from bb import backtest, btfit, btscore, btstack, btwn3, config, wn3archive

ISS, CP = "21:34", "s"
REPORT = "reports/wn3_18z_ladder.json"
COVERAGE = "reports/wn3_18z_coverage.md"


def load_18z(ref: str | None = "origin/main", out_dir: Path | None = None) -> dict[str, dict]:
    """Night -> ok record of the 18Z pull (its own folder; statuses missing/error dropped)."""
    cfg = config.load("wn3")
    d = out_dir or config.ROOT / cfg["archive"]["dir_18z"]
    recs = wn3archive.done_nights(d, ref, rel=cfg["archive"]["dir_18z"])
    return {n: r for n, r in recs.items() if r.get("status") == "ok"}


class Pair:
    """The backtest rows twice: x_wn3 from the 12Z (06Z) records and from the 18Z records."""

    def __init__(self, raw, st12: dict, st18: dict, cdf: str = "normal"):
        self.raw, self.st12, self.st18, self.cdf = raw, st12, st18, cdf

    def tables(self, lines: dict | None = None, w32: float | None = None, cfg: dict | None = None):
        lines = lines or backtest.lines_k()
        base = [r for r in self.raw.table(lines, w32, cfg) if r["issuance"] == ISS]
        return (btwn3.add_wn3(base, self.st12, lines, w32, cdf=self.cdf),
                btwn3.add_wn3(base, self.st18, lines, w32, cdf=self.cdf))


def common(r12: list[dict], r18: list[dict], c: str) -> set[str]:
    _, s_names = btstack.names(ISS)
    return ({r["night"] for r in btfit.usable(r12, s_names, c)} & {r["night"] for r in btfit.usable(r18, s_names, c)})


def _mask(rows: list[dict], keep: set[str], c: str) -> list[dict]:
    """x_wn3 only on the common nights, so both models fit their WN3 term on the same nights."""
    return [r if r["night"] in keep else dict(r, **{f"x_wn3_{c}": None}) for r in rows]


def lowo(r12: list[dict], r18: list[dict], keep: set[str], c: str, cfg) -> dict:
    """{night: (p_s12, p_s18, p_swap, y)} on `keep`, each test winter left out of every fit."""
    _, s_names = btstack.names(ISS)
    m12, m18 = _mask(r12, keep, c), _mask(r18, keep, c)
    by18 = {r["night"]: r for r in m18}
    out = {}
    for w in sorted({r["winter"] for r in m12 if r["night"] in keep}):
        s12 = btstack.Stacked(cfg).fit([r for r in m12 if r["winter"] != w], ISS, c)
        s18 = btstack.Stacked(cfg).fit([r for r in m18 if r["winter"] != w], ISS, c)
        te12 = [r for r in m12 if r["winter"] == w and r["night"] in keep]
        te18 = [by18[r["night"]] for r in te12]
        X12, X18 = btfit.matrix(te12, s_names, c), btfit.matrix(te18, s_names, c)
        for r, a, b, s in zip(te12, s12.predict(X12), s18.predict(X18), s12.predict(X18)):
            out[r["night"]] = (float(a), float(b), float(s), r[f"y_{c}"])
    return out


def _brier(v) -> float:
    return float(np.mean([(p - y) ** 2 for p, y in v]))


def cell(pair: Pair, c: str, cfg) -> dict:
    r12, r18 = pair.tables(cfg=cfg)
    keep = common(r12, r18, c)
    if len({r["winter"] for r in r12 if r["night"] in keep}) < 2:      # LOWO needs two winters
        return {"nights": len(keep), "winters": sorted({r["winter"] for r in r12 if r["night"] in keep}),
                "keep": keep, "by_winter": {}}
    pr = lowo(r12, r18, keep, c, cfg)
    winters = sorted({r["winter"] for r in r12 if r["night"] in pr})
    ns = sorted(pr)
    win = {r["night"]: r["winter"] for r in r12}
    out = {"nights": len(ns), "winters": winters, "keep": keep, "by_winter": {}}
    if not ns:
        return out
    for k, i in (("s12", 0), ("s18", 1), ("swap_no_refit", 2)):
        out[f"brier_{k}"] = round(_brier([(pr[n][i], pr[n][3]) for n in ns]), 5)
    y = [pr[n][3] for n in ns]
    for k, i in (("s12", 0), ("s18", 1)):
        p = [pr[n][i] for n in ns]
        out[f"cal_large_{k}"] = round(float(np.mean(p) - np.mean(y)), 4)
        out[f"cal_slope_{k}"] = round(btscore.calibration_slope(p, y), 3)
    wins = 0
    for w in winters:
        wn = [n for n in ns if win[n] == w]
        b12, b18 = _brier([(pr[n][0], pr[n][3]) for n in wn]), _brier([(pr[n][1], pr[n][3]) for n in wn])
        out["by_winter"][str(w)] = {"n": len(wn), "s12": round(b12, 5), "s18": round(b18, 5)}
        wins += b18 < b12
    out["s18_wins"] = int(wins)
    # WN3 alone (uncalibrated max_h P_h) from each run, same nights
    a12 = {r["night"]: r[f"raw_wn3_{c}"] for r in r12}
    a18 = {r["night"]: r[f"raw_wn3_{c}"] for r in r18}
    out["brier_wn3_alone_12z"] = round(_brier([(a12[n], pr[n][3]) for n in ns]), 5)
    out["brier_wn3_alone_18z"] = round(_brier([(a18[n], pr[n][3]) for n in ns]), 5)
    return out


def tib(pair: Pair, keep: set[str], cfg) -> dict:
    """Threshold-integrated Brier on the decision cell: lines 28..36 F, every input (both x_wn3)
    recomputed at the line, refitted leave-one-winter-out on the decision cell's nights."""
    per: dict[str, list] = {}
    lines_f = cfg["score"]["tib_lines_f"]
    for f in lines_f:
        line = (f - 32) * 5 / 9 + 273.15
        r12, r18 = pair.tables({"h32": line, "h31": line}, w32=1.0, cfg=cfg)
        for rows in (r12, r18):
            for r in rows:
                m = r[f"krdu_min_{CP}_k"]
                r[f"y_{CP}"] = None if m is None else float(m < line - 1e-9)
        k = keep & common(r12, r18, CP)
        for n, (a, b, _, y) in lowo(r12, r18, k, CP, cfg).items():
            v = per.setdefault(n, [0.0, 0.0, 0])
            v[0] += (a - y) ** 2
            v[1] += (b - y) ** 2
            v[2] += 1
    full = [v for v in per.values() if v[2] == len(lines_f)]
    if not full:
        return {"nights": 0, "tib_s12": None, "tib_s18": None}
    return {"nights": len(full), "tib_s12": round(float(np.mean([v[0] / v[2] for v in full])), 5),
            "tib_s18": round(float(np.mean([v[1] / v[2] for v in full])), 5)}


def evaluate(raw, st12: dict, st18: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    pair = Pair(raw, st12, st18)
    dec = cell(pair, CP, cfg)
    keep = dec.pop("keep")
    out = {"prereg": "ops/prereg/wn3-18z-ladder.md", "cell": f"{ISS}|{CP}", "decision": dec}
    if len(dec["winters"]) < 2:
        out["rule"] = {"runnable": False, "s18_adopted": False,
                       "why": "fewer than 2 winters with both runs: 18Z stays uncounted this season"}
        return out
    t = tib(pair, keep, cfg)
    need = math.ceil(2 * len(dec["winters"]) / 3)
    ok = (dec["brier_s18"] < dec["brier_s12"] and t["tib_s18"] is not None and t["tib_s18"] < t["tib_s12"]
          and dec["s18_wins"] >= need)
    out["rule"] = {"runnable": True, "nights": dec["nights"], "brier_s12": dec["brier_s12"],
                   "brier_s18": dec["brier_s18"], **t, "s18_wins": dec["s18_wins"], "need_wins": need,
                   "s18_adopted": bool(ok)}
    # reported only
    c2 = cell(pair, "by_2am", cfg) if "by_2am" in backtest.CPS else None
    if c2:
        c2.pop("keep")
    pwl = cell(Pair(raw, st12, st18, cdf="pwl"), CP, cfg)
    pwl.pop("keep")
    out["reported_only"] = {"cell_2134_0200": c2,
                            "pwl_feature": {k: pwl.get(k) for k in ("nights", "brier_s12", "brier_s18", "s18_wins")}}
    return out


def coverage(ref: str | None = "origin/main") -> str:
    """Statuses of the 18Z pull and the 12Z/06Z pull per winter; never reads a forecast value."""
    cfg = config.load("wn3")
    a = cfg["archive"]
    d18 = wn3archive.done_nights(config.ROOT / a["dir_18z"], ref, rel=a["dir_18z"])
    d12 = wn3archive.done_nights(config.ROOT / a["dir"], ref, rel=a["dir"])
    out = ["| Winter | Nights | 18Z ok | 18Z missing | 18Z not pulled | 12Z/06Z ok | Both ok |",
           "|---|---|---|---|---|---|---|"]
    complete = True
    for w in a["winters"]:
        ns = [n.isoformat() for n in wn3archive.nights(w, cfg)]
        ok18 = {n for n in ns if d18.get(n, {}).get("status") == "ok"}
        miss = sum(1 for n in ns if d18.get(n, {}).get("status") == "missing")
        notp = sum(1 for n in ns if n not in d18)
        ok12 = {n for n in ns if d12.get(n, {}).get("status") == "ok"}
        complete &= notp == 0
        out.append(f"| {w} | {len(ns)} | {len(ok18)} | {miss} | {notp} | {len(ok12)} | {len(ok18 & ok12)} |")
    out.append("")
    out.append("Pull complete." if complete else "Pull NOT complete.")
    return "\n".join(out) + "\n"


def complete(ref: str | None = "origin/main") -> bool:
    return coverage(ref).rstrip().endswith("Pull complete.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.btwn3_18z")
    ap.add_argument("what", nargs="?", choices=["coverage", "score"], default="score")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--done-from", default="origin/main")
    a = ap.parse_args(argv)
    ref = a.done_from or None
    if a.what == "coverage":
        txt = coverage(ref)
        print(txt, end="")
        if a.write:
            (config.ROOT / COVERAGE).write_text("# WN3 18Z ladder test: coverage (statuses only)\n\n" + txt)
        return 0
    if not complete(ref):
        print("the 18Z pull is not complete (python -m bb.btwn3_18z coverage)", file=sys.stderr)
        return 1
    if a.write and (config.ROOT / REPORT).exists():
        print(f"{REPORT} exists: the test is scored once (prereg section 5)", file=sys.stderr)
        return 1
    res = evaluate(btscore.Raw(), btwn3.load_station(ref), load_18z(ref))
    print(json.dumps(res, indent=1, sort_keys=True))
    if a.write:
        (config.ROOT / REPORT).write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(f"wrote {REPORT}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
