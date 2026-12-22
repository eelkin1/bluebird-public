"""The shoulder-season holdout test, scored once (ops/prereg/holdout-shoulder.md; overfitting
addendum H1; level 3.5 fix segment F8).

Every model is fitted exactly as it ships today, on the backtest frame (slice J: data/backtest and
the WN3 archive), and then only *applied* to the holdout nights (slice H: data/holdout and the
WN3 holdout stores). Nothing is refitted, re-tuned or re-thresholded on the holdout.

Three comparisons, two candidates each (prereg section 3); "worse" = higher pooled Brier on the
common nights, a tie keeps the current model:
  1  night 1 S (ships) vs six-winter B (B6); K-ville event, checkpoint S, 16:22. A reported.
  2  nights 2-7 C (ships) vs pooled B; checkpoint S, leads 2-7 pooled.
  3  generic members + WN3 vote (ships) vs members alone; KRDU < 31.5 F, 2 am and 6 am framings,
     night 1; decided on the sum of the two framings' Briers.

    python -m bb.btholdout            # refuses until the WN3 holdout pulls are complete
    python -m bb.btholdout --write    # writes reports/holdout_shoulder.json (once; refuses a second)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from contextlib import contextmanager
from datetime import date

import numpy as np

from bb import btfit, btleadfit, btstack, btwn3, btwn3lead, btwn3vote, config, wn3archive

ISS, CP = "16:22", "s"
SEED, N_BOOT = 20261208, 2000
REPORT = "reports/holdout_shoulder.json"
CAVEAT = ("Every WeatherNext archive run is a reforecast (WN3 launched 31 Aug 2026); live forecasts "
          "may score differently.")


@contextmanager
def frame(name: str | None):
    """Select the backtest frame (None) or the holdout frame for everything inside the block."""
    old = os.environ.get("BB_BT_FRAME")
    if name is None:
        os.environ.pop("BB_BT_FRAME", None)
    else:
        os.environ["BB_BT_FRAME"] = name
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("BB_BT_FRAME", None)
        else:
            os.environ["BB_BT_FRAME"] = old


def part(night: str) -> str:
    """December-early January vs late February-March (prereg section 4)."""
    return "dec_jan" if date.fromisoformat(night).month in (12, 1) else "feb_mar"


def _brier(p, y) -> float:
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def block_range(rows: list[dict], cur: str, chal: str, seed: int = SEED, n_boot: int = N_BOOT,
                level: float = 0.90) -> list[float] | None:
    """90% range of gain = Brier(challenger) - Brier(current), resampling week blocks
    (winter, week) with replacement. Positive gain: the current model scores better."""
    by: dict = {}
    for r in rows:
        by.setdefault((r["winter"], r["week"]), []).append(r)
    keys = sorted(by)
    if len(keys) < 2:
        return None
    se = {k: (sum((r[cur] - r["y"]) ** 2 for r in v), sum((r[chal] - r["y"]) ** 2 for r in v), len(v))
          for k, v in by.items()}
    arr = np.array([se[k] for k in keys], float)
    rng = np.random.default_rng(seed)
    gains = np.empty(n_boot)
    for i in range(n_boot):
        s = arr[rng.integers(0, len(keys), len(keys))].sum(axis=0)
        gains[i] = (s[1] - s[0]) / s[2]
    lo, hi = np.quantile(gains, [(1 - level) / 2, (1 + level) / 2])
    return [round(float(lo), 5), round(float(hi), 5)]


def summary(rows: list[dict], cur: str, chal: str, extra: tuple = ()) -> dict:
    """Brier, bias and counts for every model key in rows (each row: y, winter, week, night, keys)."""
    if not rows:
        return {"nights": 0}
    y = [r["y"] for r in rows]
    models = (cur, chal, *extra)
    out = {"nights": len({r["night"] for r in rows}), "rows": len(rows),
           "week_blocks": len({(r["winter"], r["week"]) for r in rows}),
           "events": int(sum(y)),
           "per_winter": {}, "per_part": {},
           "brier": {m: round(_brier([r[m] for r in rows], y), 5) for m in models},
           "bias_pts": {m: round(100 * float(np.mean([r[m] - r["y"] for r in rows])), 1) for m in models}}
    for key, fn in (("per_winter", lambda r: str(r["winter"])), ("per_part", lambda r: part(r["night"]))):
        for g in sorted({fn(r) for r in rows}):
            sel = [r for r in rows if fn(r) == g]
            out[key][g] = {"rows": len(sel), "events": int(sum(r["y"] for r in sel)),
                           **{m: round(_brier([r[m] for r in sel], [r["y"] for r in sel]), 5) for m in (cur, chal)}}
    out["gain_current_over_challenger"] = round(out["brier"][chal] - out["brier"][cur], 5)
    out["gain_90pct_week_block_range"] = block_range(rows, cur, chal)
    return out


# ----- comparison 1: night 1 -----------------------------------------------------------------
def night1_rows(ref: str | None) -> list[dict]:
    with frame(None):
        train = btwn3.add_wn3([r for r in btfit.table() if r["issuance"] == ISS], btwn3.load_station(ref))
        models = {v: btstack.fit(v, train, ISS, CP) for v in ("S", "B", "A")}
    with frame("holdout"):
        test = btwn3.add_wn3([r for r in btfit.table() if r["issuance"] == ISS], btwn3.load_station(ref))
    use = btfit.usable(test, btfit.inputs("S", ISS), CP)       # S needs every B input plus x_wn3
    if not use:
        return []
    p = {v: m.predict(btfit.matrix(use, btfit.inputs(v, ISS), CP)) for v, m in models.items()}
    return [{"night": r["night"], "winter": r["winter"], "week": r["week"], "y": r[f"y_{CP}"],
             "S": float(p["S"][i]), "B6": float(p["B"][i]), "A": float(p["A"][i]), "wn3_alone": r[f"raw_wn3_{CP}"]}
            for i, r in enumerate(use)]


# ----- comparison 2: nights 2-7 --------------------------------------------------------------
def nights27_rows(ref: str | None) -> list[dict]:
    with frame(None):
        lt = btleadfit.table(btleadfit.load_raw())
        mb = btleadfit.Pooled().fit(btleadfit.usable(lt, CP), CP)
        mc = btleadfit.Pooled(inputs=btwn3lead.C_IN).fit(
            btleadfit.usable(btwn3lead.add_wn3(lt, btwn3lead.load_grid(ref), CP), CP, btwn3lead.C_IN), CP)
    with frame("holdout"):
        ht = btwn3lead.add_wn3(btleadfit.table(btleadfit.load_raw()), btwn3lead.load_grid(ref), CP)
    use = btleadfit.usable(ht, CP, btwn3lead.C_IN)
    if not use:
        return []
    pb, pc = mb.predict(use), mc.predict(use)
    return [{"night": r["night"], "lead": r["lead"], "winter": r["winter"], "week": r["week"], "y": r[f"y_{CP}"],
             "C": float(pc[i]), "B": float(pb[i])} for i, r in enumerate(use)]


# ----- comparison 3: generic WN3 vote --------------------------------------------------------
def vote_rows(ref: str | None) -> dict[str, list[dict]]:
    with frame("holdout"):
        root = config.ROOT / config.load("backtest")["out_dir"]
        with open(root / "nights.csv", newline="") as f:
            nights = [r for r in csv.DictReader(f) if r["usable"] == "True"]
        rows = btwn3vote.night1(nights, config.load("wn3")["kville"], ref, root=root)
    return {fr: [dict(r, vote=r["v"], members=r["a"]) for r in rs] for fr, rs in rows.items()}


# ----- the rule --------------------------------------------------------------------------------
def complete(ref: str | None) -> dict:
    """Holdout WN3 coverage from statuses only (never a forecast value)."""
    with frame("holdout"):
        cov = wn3archive.coverage(ref=ref)
        cfg = wn3archive._cfg()
        done = wn3archive.done_nights(None, ref, wn3archive.GRID_SCHEMA, cfg["archive"]["grid_dir"])
        grid_left = sum(1 for w in cfg["archive"]["winters"] for n in wn3archive.grid_days(w, cfg)
                        if n.isoformat() not in done)
    return {"night1": cov, "grid_not_pulled": grid_left, "complete": bool(cov["complete"] and grid_left == 0)}


def evaluate(ref: str | None = "origin/main") -> dict:
    n1, n27, v = night1_rows(ref), nights27_rows(ref), vote_rows(ref)
    c1 = summary(n1, "S", "B6", ("A", "wn3_alone"))
    c2 = summary(n27, "C", "B")
    if n27:
        c2["per_lead"] = {str(d): {m: round(_brier([r[m] for r in n27 if r["lead"] == d],
                                                     [r["y"] for r in n27 if r["lead"] == d]), 5) for m in ("C", "B")}
                          | {"rows": sum(1 for r in n27 if r["lead"] == d)} for d in range(2, 8)
                          if any(r["lead"] == d for r in n27)}
    c3 = {fr: summary(rs, "vote", "members") for fr, rs in v.items()}
    sum_v = sum(c["brier"]["vote"] for c in c3.values() if c.get("nights"))
    sum_m = sum(c["brier"]["members"] for c in c3.values() if c.get("nights"))
    have3 = all(c.get("nights") for c in c3.values()) and len(c3) == 2

    def rule(c, cur, chal):
        if not c.get("nights"):
            return {"runnable": False, "switch": False, "why": "no common nights"}
        return {"runnable": True, "switch": bool(c["brier"][cur] > c["brier"][chal])}

    return {
        "prereg": "ops/prereg/holdout-shoulder.md",
        "slice": "H (fresh until this run)",
        "caveat_wn3": CAVEAT,
        "bootstrap": {"seed": SEED, "resamples": N_BOOT, "blocks": "winter x week", "level": 0.90},
        "night1": c1 | {"current": "S", "challenger": "B6", "reported_only": ["A", "wn3_alone"],
                        "decision": rule(c1, "S", "B6") | {"if_switch": "night 1 ships B6 (fallback A)"}},
        "nights2_7": c2 | {"current": "C", "challenger": "B",
                           "decision": rule(c2, "C", "B") | {"if_switch": "nights 2-7 ship B"}},
        "generic_vote": {"framings": c3, "current": "vote", "challenger": "members",
                         "sum_brier_vote": round(sum_v, 5), "sum_brier_members": round(sum_m, 5),
                         "decision": ({"runnable": True, "switch": bool(sum_v > sum_m)} if have3 else
                                      {"runnable": False, "switch": False, "why": "a framing has no common nights"})
                         | {"if_switch": "config/events.yaml wn3_vote.enabled: false"}},
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.btholdout")
    ap.add_argument("--write", action="store_true", help=f"write {REPORT} (once)")
    ap.add_argument("--ref", default="origin/main")
    a = ap.parse_args(argv)
    out = config.ROOT / REPORT
    if a.write and out.exists():
        print(f"{REPORT} already exists: the holdout is scored once (prereg section 5)", file=sys.stderr)
        return 1
    cov = complete(a.ref)
    with frame("holdout"):
        print(wn3archive.coverage_md(cov["night1"]), end="")
    print(f"grid issuance days not pulled yet: {cov['grid_not_pulled']}")
    if not cov["complete"]:
        print("WN3 holdout pulls not complete: no score (the test runs once, on the full holdout)")
        return 1
    res = evaluate(a.ref) | {"coverage": cov}
    print(json.dumps({k: res[k]["decision"] for k in ("night1", "nights2_7", "generic_vote")}, indent=1))
    if a.write:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(f"wrote {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
