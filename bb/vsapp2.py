"""Bluebird vs a normal app: the full battery (prereg 2.4 amendment 3; level 2.4 segment 11).

The app at lead d is the 16:22 NBM core mean's lowest value at KRDU from 18:00 to S of the
target night (lead 1 hourly, leads 2-7 the native 3-hourly instants), with the rule "32 °F or
lower means yes" (0.95 / 0.05). Bluebird is the committed leave-one-winter-out shipped
probability (lead 1 model A, leads 2-7 the pooled lead model). Truth: E_phys at S on KRDU (252
nights) and, secondarily, the grace label (47 nights, Bluebird through the call model).
Writes `data/backtest/ecall/vsapp2.json`.
"""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import backtest, btecall, btfit, btleadfit, btscore, callmodel, config, grace, vsapp

LEADS = range(1, 8)


def _cfg() -> dict:
    return config.load("backtest")


# ----- inputs ----------------------------------------------------------------------------
def bluebird_probs(cfg: dict) -> dict[tuple[str, int], float]:
    raw = btscore.Raw(cfg)
    p1 = btscore.shipped(raw, btfit.table(cfg), "16:22", "s", "A", cfg)
    out = {(n, 1): p for n, p in p1.items()}
    with open(config.ROOT / cfg["lead"]["fit_dir"] / "predictions.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r["checkpoint"] == "s" and r["p_shipped"]:
                out[(r["night"], int(r["lead"]))] = float(r["p_shipped"])
    return out


def app_lows(cfg: dict) -> dict[tuple[str, int], float]:
    out = {}
    with open(config.ROOT / cfg["out_dir"] / "features_nbm.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r["issuance"] == "16:22" and r["point"] == "krdu" and r["core_minmean_s_k"]:
                out[(r["night"], 1)] = vsapp.k_to_f(float(r["core_minmean_s_k"]))
    tz = config.load("climo")["night"]["tz"]
    by = {}
    for r in btleadfit.load_raw(cfg):
        if r["product"] == "core" and r["field"] == "tmp_mean" and not r["member"] and r["value"] not in ("", None):
            by.setdefault((r["night"], int(r["lead"])), []).append(
                (datetime.strptime(r["valid_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc), float(r["value"])))
    for (night, d), vals in by.items():
        n = date.fromisoformat(night)
        a = backtest.checkpoint_utc(n, "18:00", tz)
        s = backtest.checkpoints(n, cfg)["s"]
        sel = [v for t, v in vals if a <= t <= s]
        if sel:
            out[(night, d)] = vsapp.k_to_f(min(sel))
    return out


def truths(cfg: dict) -> dict[str, dict]:
    with open(config.ROOT / cfg["out_dir"] / "nights.csv", newline="") as f:
        return {r["night"]: {"y": float(r["y_krdu_s"]), "winter": int(r["winter"])}
                for r in csv.DictReader(f) if r["y_krdu_s"] not in ("", None)}


# ----- scoring helpers -------------------------------------------------------------------
def brier_gain_ci(items: list[dict], block_of, sc: dict) -> dict:
    d = lambda xs: float(np.mean([(x["app"] - x["y"]) ** 2 - (x["bb"] - x["y"]) ** 2 for x in xs]))
    if len(items) < 5:
        return {"n": len(items)}
    lo, hi = btecall.spell_boot(d, items, block_of, sc["n_boot"], sc["seed"], sc["level"])
    return {"n": len(items), "brier_bb": round(float(np.mean([(x["bb"] - x["y"]) ** 2 for x in items])), 4),
            "brier_app": round(float(np.mean([(x["app"] - x["y"]) ** 2 for x in items])), 4),
            "acc_bb": round(float(np.mean([(x["bb"] >= 0.5) == (x["y"] >= 0.5) for x in items])), 3),
            "acc_app": round(float(np.mean([(x["app"] >= 0.5) == (x["y"] >= 0.5) for x in items])), 3),
            "gain": round(d(items), 4), "ci90": [round(lo, 4), round(hi, 4)], "bluebird_wins": lo > 0}


def week_key(night: str, cfg: dict) -> str:
    return btecall.week_start(date.fromisoformat(night), cfg).isoformat()


def pick_week(cands: list[dict], key: str, k: int = 2) -> list[dict]:
    return sorted(cands, key=lambda x: (-x[key], x["night"]))[:k]


def shift_picking(rows_by_week: dict[str, list[dict]], k: int = 2) -> dict:
    """Per week: hits for each method's top k, best possible, the week rate; season totals."""
    weeks, tot = [], {}
    for wk, xs in sorted(rows_by_week.items()):
        if len(xs) < 3:
            continue
        hits = {m: sum(x["y"] >= 0.5 for x in pick_week(xs, m, k)) for m in ("bb", "app_cold")}
        best = min(k, sum(x["y"] >= 0.5 for x in xs))
        rate = float(np.mean([x["y"] >= 0.5 for x in xs]))
        weeks.append({"week": wk, "season": xs[0]["season"], "n": len(xs), "rate": rate, "best": best, **hits})
    for w in weeks:
        t = tot.setdefault(w["season"], {"weeks": 0, "picked": 0, "bb_cold": 0, "app_cold": 0, "random_cold": 0.0})
        t["weeks"] += 1
        t["picked"] += k
        t["bb_cold"] += w["bb"]
        t["app_cold"] += w["app_cold"]
        t["random_cold"] = round(t["random_cold"] + k * w["rate"], 2)
    gain = lambda m: float(np.mean([w[m] / k - w["rate"] for w in weeks])) if weeks else None
    regret = lambda m: float(np.mean([w["best"] - w[m] for w in weeks])) if weeks else None
    return {"weeks": len(weeks), "gain_bb": gain("bb"), "gain_app": gain("app_cold"),
            "regret_bb": regret("bb"), "regret_app": regret("app_cold"), "season_totals": tot, "detail": weeks}


def flips(seq: list[bool]) -> int:
    return sum(1 for a, b in zip(seq, seq[1:]) if a != b)


# ----- the battery -----------------------------------------------------------------------
def run(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    sc = cfg["score"]
    bb, low, tr = bluebird_probs(cfg), app_lows(cfg), truths(cfg)
    items = []
    for (night, d), p in bb.items():
        if (night, d) in low and night in tr:
            items.append({"night": night, "lead": d, "bb": p, "low_f": low[(night, d)],
                          "app": vsapp.app1(low[(night, d)]), "app_cold": -low[(night, d)],
                          "y": tr[night]["y"], "winter": tr[night]["winter"], "season": str(tr[night]["winter"])})
    wk = lambda x: (x["winter"], week_key(x["night"], cfg))
    res: dict = {"pairs": len(items)}
    # 1. per lead
    res["t1_per_lead"] = {str(d): brier_gain_ci([x for x in items if x["lead"] == d], wk, sc) for d in LEADS}
    res["t1_all_leads"] = brier_gain_ci(items, wk, sc)
    # 2 and 6. shift picking from the week's first day
    by_week: dict[str, list[dict]] = {}
    idx = {(x["night"], x["lead"]): x for x in items}
    for x in items:
        ws = week_key(x["night"], cfg)
        lead_from_start = (date.fromisoformat(x["night"]) - date.fromisoformat(ws)).days + 1
        if x["lead"] == lead_from_start:
            by_week.setdefault(f"{x['winter']}|{ws}", []).append(x)
    res["t2_shift_picking"] = shift_picking(by_week)
    # 3. coin flips
    mid = [x for x in items if 0.3 <= x["bb"] <= 0.7]
    res["t3_coin_flip"] = {"pairs": len(mid),
                           "app_confidently_wrong": round(float(np.mean([(x["app"] >= 0.5) != (x["y"] >= 0.5) for x in mid])), 3) if mid else None,
                           "bb_mean_p": round(float(np.mean([x["bb"] for x in mid])), 3) if mid else None,
                           "observed_rate": round(float(np.mean([x["y"] >= 0.5 for x in mid])), 3) if mid else None}
    # 4. stability
    st = {"nights": 0, "flips_bb": 0, "flips_app": 0}
    hit = {m: {str(d): [] for d in LEADS} for m in ("bb", "app")}
    for night in sorted({x["night"] for x in items}):
        seq = [idx.get((night, d)) for d in range(7, 0, -1)]
        if any(s is None for s in seq):
            continue
        st["nights"] += 1
        st["flips_bb"] += flips([s["bb"] >= 0.5 for s in seq])
        st["flips_app"] += flips([s["app"] >= 0.5 for s in seq])
        for s in seq:
            hit["bb"][str(s["lead"])].append((s["bb"] >= 0.5) == (s["y"] >= 0.5))
            hit["app"][str(s["lead"])].append((s["app"] >= 0.5) == (s["y"] >= 0.5))
    st["mean_flips_bb"] = round(st["flips_bb"] / st["nights"], 3) if st["nights"] else None
    st["mean_flips_app"] = round(st["flips_app"] / st["nights"], 3) if st["nights"] else None
    st["right_by_lead"] = {m: {d: round(float(np.mean(v)), 3) for d, v in h.items() if v} for m, h in hit.items()}
    res["t4_stability"] = st
    # grace labels (secondary): tests 1, 2 and 5 on the 47 labelled nights
    res["grace"] = grace_set(cfg, bb, low, sc)
    p = config.ROOT / cfg["ecall"]["out_dir"] / "vsapp2.json"
    p.write_text(json.dumps(res, indent=1, sort_keys=True, default=float) + "\n")
    return res


def grace_set(cfg: dict, bb: dict, low: dict, sc: dict) -> dict:
    labs = btecall.observable(btecall.labels(cfg))
    blk = btecall.blocks(labs)
    nontemp = set(btecall.non_temperature_nights(cfg))
    gi = {r["night"]: r for r in csv.DictReader(open(config.ROOT / cfg["ecall"]["out_dir"] / "grace_inputs.csv"))}
    fitrows = [r for r in callmodel.nights(cfg) if not r["decided_1622"]]
    oos = callmodel.cv(fitrows, 0, "spell", use_k=False)
    items = []
    for r in labs:
        n = r["night_ET"]
        if n not in oos:
            continue
        for d in LEADS:
            if (n, d) in bb and (n, d) in low:
                items.append({"night": n, "lead": d, "y": float(r["label_weather_shift"]),
                              "bb": oos[n] if d == 1 else min(max(bb[(n, d)], 0.0), 1.0),
                              "app": vsapp.app1(low[(n, d)]), "app_cold": -low[(n, d)], "season": r["season"]})
    out = {"pairs": len(items),
           "t1_per_lead": {str(d): brier_gain_ci([x for x in items if x["lead"] == d], lambda x: blk[x["night"]], sc) for d in LEADS}}
    by_week: dict[str, list[dict]] = {}
    for x in items:
        ws = week_key(x["night"], cfg)
        if x["lead"] == (date.fromisoformat(x["night"]) - date.fromisoformat(ws)).days + 1:
            by_week.setdefault(f"{x['season']}|{ws}", []).append(x)
    sp = shift_picking(by_week)
    sp.pop("detail")
    out["t2_shift_picking"] = sp
    special = {n for n in nontemp} | {n for n, g in gi.items()
                                      if max(float(g["p_ice_001in"] or 0), float(g["p_snow_2in"] or 0)) >= 0.2}
    l1 = [x for x in items if x["lead"] == 1 and x["night"] in special]
    out["t5_storm_ice"] = {"nights": sorted(x["night"] for x in l1),
                           "acc_bb": round(float(np.mean([(x["bb"] >= 0.5) == (x["y"] >= 0.5) for x in l1])), 3) if l1 else None,
                           "acc_app": round(float(np.mean([(x["app"] >= 0.5) == (x["y"] >= 0.5) for x in l1])), 3) if l1 else None,
                           "note": "cold path only, out of sample (lead 1 leave-one-spell-out); no verdict"}
    return out
