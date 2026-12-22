"""Nights 2-7 fit and scores (level 2.3 segment 10; ops/prereg/2.3-calibration.md section 11).

One pooled logistic on the soft label over every (night, lead) pair, d = 2..7, with inputs
x_core, x_qmd, x_gefs standardised on the training fold and every coefficient linear in
(d - 2): b_k(d) = b_k0 + b_k1·(d - 2). Priors: intercept N(0, 1.5²), slopes N(0, 1²), lead-trend
terms N(0, 0.5²). Leave-one-winter-out, so a night never trains its own other leads.
Checkpoints S and 02:00. Scores per lead and pooled, against the R13 climatology, with the
section 6 bootstrap; plus a lead-2-only fit at lead 2, and the shipped version with the offset
spread (section 8).
"""

from __future__ import annotations

import csv
import json
from datetime import date

import numpy as np

from bb import backtest, btfit, btlead, btscore, config

CPS = ("s", "by_2am")
INPUTS = ("core", "qmd", "gefs")


def _cfg() -> dict:
    return config.load("backtest")


def load_raw(cfg: dict | None = None) -> list[dict]:
    n = (cfg or _cfg())["nights"]
    return [r for w in range(n["first_winter"], n["last_winter"] + 1)
            if btlead.winter_path(w).exists() for r in btlead.load_winter(w)]


def table(raw: list[dict], lines: dict | None = None, cfg: dict | None = None,
          nights: dict[str, dict] | None = None) -> list[dict]:
    """(night, lead) rows with x_ inputs and the night's labels; None where missing."""
    cfg = cfg or _cfg()
    clip = tuple(cfg["fit"]["logit_clip"])
    d = config.ROOT / cfg["out_dir"]
    if nights is None:
        nights = {r["night"]: r for r in csv.DictReader(open(d / "nights.csv"))}
    f = lambda v: None if v in (None, "") else float(v)
    out = []
    for x in btlead.features(raw, lines=lines, cfg=cfg):
        if x["night"] not in nights:
            continue
        nr = nights[x["night"]]
        row = {"night": x["night"], "lead": x["lead"], "winter": int(nr["winter"]), "week": backtest.week_label(nr)}
        for k, src in (("core", "core_pmax"), ("qmd", "qmd_prob"), ("gefs", "gefs_frac")):
            row[f"x_{k}"] = None if x[src] is None else btfit.L(x[src], clip)
        for c in CPS:
            row[f"y_{c}"] = f(nr[f"y_krdu_{c}"])
            row[f"krdu_min_{c}_k"] = f(nr[f"krdu_min_{c}_k"])
        out.append(row)
    return out


def usable(rows: list[dict], c: str, inputs: tuple = INPUTS) -> list[dict]:
    return [r for r in rows if r[f"y_{c}"] is not None and all(r.get(f"x_{k}") is not None for k in inputs)]


class Pooled:
    """Standardise the inputs, then MAP logistic on [1, z, t, t·z] with t = d - 2."""

    def __init__(self, cfg: dict | None = None, inputs: tuple = INPUTS):
        cfg = cfg or _cfg()
        self.inputs = tuple(inputs)   # WN3 entry test adds "wn3" (bb/btwn3lead.py)
        f = cfg["fit"]
        self.sd_i, self.sd_s = f["prior_sd"]["intercept"], f["prior_sd"]["slope"]
        self.sd_t = cfg["lead"]["trend_prior_sd"]
        self.max_iter, self.tol = f["max_iter"], f["tol"]

    def _design(self, rows: list[dict]) -> np.ndarray:
        X = np.array([[r[f"x_{k}"] for k in self.inputs] for r in rows], float)
        Z = (X - self.mu) / self.sd
        t = np.array([r["lead"] - 2 for r in rows], float)[:, None]
        return np.column_stack([np.ones(len(rows)), Z, t, t * Z])

    def fit(self, rows: list[dict], c: str) -> "Pooled":
        X = np.array([[r[f"x_{k}"] for k in self.inputs] for r in rows], float)
        self.mu, self.sd = X.mean(axis=0), X.std(axis=0)
        self.sd[self.sd == 0] = 1.0
        k = len(self.inputs)
        prior = np.array([self.sd_i] + [self.sd_s] * k + [self.sd_t] * (k + 1))
        self.beta = btfit.fit_map(self._design(rows), np.array([r[f"y_{c}"] for r in rows]), prior,
                                  self.max_iter, self.tol)
        return self

    def predict(self, rows: list[dict]) -> np.ndarray:
        return 1 / (1 + np.exp(-(self._design(rows) @ self.beta)))

    def as_dict(self) -> dict:
        names = ["intercept", *self.inputs, "lead", *[f"lead_x_{k}" for k in self.inputs]]
        return {"inputs": list(self.inputs), "mean": self.mu.round(6).tolist(), "sd": self.sd.round(6).tolist(),
                "beta": {n: round(float(b), 6) for n, b in zip(names, self.beta)}}


def lowo(rows: list[dict], c: str, cfg: dict | None = None, inputs: tuple = INPUTS) -> tuple[dict, dict]:
    """({(night, lead): p}, {winter: model}) with each winter predicted by the others."""
    preds, models = {}, {}
    for w in sorted({r["winter"] for r in rows}):
        m = Pooled(cfg, inputs).fit([r for r in rows if r["winter"] != w], c)
        models[w] = m
        te = [r for r in rows if r["winter"] == w]
        for r, p in zip(te, m.predict(te)):
            preds[(r["night"], r["lead"])] = float(p)
    return preds, models


def lead2_only(rows: list[dict], c: str, cfg: dict | None = None) -> dict:
    """The section 4 model (standard priors) fitted on lead 2 alone, leave-one-winter-out."""
    sub = [r for r in rows if r["lead"] == 2]
    out = {}
    for w in sorted({r["winter"] for r in sub}):
        tr, te = [r for r in sub if r["winter"] != w], [r for r in sub if r["winter"] == w]
        m = btfit.Model(cfg).fit(np.array([[r[f"x_{k}"] for k in INPUTS] for r in tr], float),
                                 np.array([r[f"y_{c}"] for r in tr]))
        for r, p in zip(te, m.predict(np.array([[r[f"x_{k}"] for k in INPUTS] for r in te], float))):
            out[(r["night"], 2)] = float(p)
    return out


def shipped(raw: list[dict], rows: list[dict], models: dict, c: str, cfg: dict | None = None) -> dict:
    """Section 8 offset spread: each fold's model on inputs recomputed at the moved line."""
    cfg = cfg or _cfg()
    off = config.load("climo")["proxy"]["baseline_offset"]
    keep = {(r["night"], r["lead"]) for r in rows}
    nodes = btscore.gh_nodes(off["sd_k"], cfg["score"]["gh_points"])
    out, hits = {}, {}
    base = backtest.lines_k()
    for delta, wt in nodes:
        moved = [r for r in usable(table(raw, btscore.moved(base, -(off["mean_k"] + delta)), cfg), c)
                 if (r["night"], r["lead"]) in keep]
        for w, m in models.items():
            te = [r for r in moved if r["winter"] == w]
            for r, p in (zip(te, m.predict(te)) if te else ()):
                k = (r["night"], r["lead"])
                out[k] = out.get(k, 0.0) + wt * float(p)
                hits[k] = hits.get(k, 0) + 1
    return {k: p for k, p in out.items() if hits[k] == len(nodes)}


def run(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    w32 = float(config.load("kville")["threshold"]["w32"])
    base = backtest.lines_k()
    hist = btscore.climo_nights(cfg)
    raw = load_raw(cfg)
    rows = table(raw, cfg=cfg)
    sc = cfg["score"]
    res: dict = {"leads": btlead.leads(cfg), "checkpoints": list(CPS), "pairs": len(rows), "cells": {}}

    def scored(pp: dict, use: list[dict], c: str) -> dict | None:
        by = {(r["night"], r["lead"]): r for r in use}
        keep = []
        for k, p in sorted(pp.items()):
            r = by[k]
            cl = btscore.clim_ref(hist, r["winter"], r["week"], btscore.clock_of(date.fromisoformat(r["night"]), c, cfg), base, w32)
            if cl is not None:
                keep.append((p, r[f"y_{c}"], cl, (r["winter"], r["week"])))
        if not keep:
            return None
        p, y, cl, b = zip(*keep)
        s = btscore.score(p, y, cl, list(b), cfg)
        return s | {"interval_excludes_0": s["bss_lo"] > 0, "cal_ok": abs(s["cal_large"]) <= sc["cal_large_max"]}

    for c in CPS:
        use = usable(rows, c)
        pp, models = lowo(use, c, cfg)
        ship = shipped(raw, use, models, c, cfg)
        cell = {"nights": len(use), "dropped": sorted(f"{r['night']} d{r['lead']}" for r in rows if r not in use),
                "coefficients": Pooled(cfg).fit(use, c).as_dict(), "pooled": scored(pp, use, c),
                "shipped_pooled": scored(ship, use, c), "per_lead": {}, "shipped_per_lead": {}}
        for d in btlead.leads(cfg):
            cell["per_lead"][d] = scored({k: v for k, v in pp.items() if k[1] == d}, use, c)
            cell["shipped_per_lead"][d] = scored({k: v for k, v in ship.items() if k[1] == d}, use, c)
        l2 = lead2_only(use, c, cfg)
        both = set(l2) & {k for k in pp if k[1] == 2}
        cell["lead2"] = {"lead2_only": scored({k: l2[k] for k in both}, use, c),
                         "pooled_slice": scored({k: pp[k] for k in both}, use, c)}
        pl = cell["per_lead"]
        cell["shown_wrong"] = {
            "cal_off_at_a_lead": [d for d, s in pl.items() if not s["cal_ok"]],
            "pooled_worse_than_lead2_only": cell["lead2"]["pooled_slice"]["brier"] > cell["lead2"]["lead2_only"]["brier"],
            "no_lead_beyond_2_clears_0": not any(pl[d]["interval_excludes_0"] for d in pl if d > 2)}
        cell["actionable_leads"] = [d for d, s in cell["shipped_per_lead"].items() if s and s["interval_excludes_0"]]
        res["cells"][c] = cell
        res.setdefault("predictions", []).extend(
            {"night": k[0], "lead": k[1], "checkpoint": c, "p": round(v, 5), "p_shipped": round(ship[k], 5) if k in ship else ""}
            for k, v in sorted(pp.items()))
    return res


def report_md(r: dict) -> str:
    L = ["# Level 2.3 nights 2-7 scores (written by `bb backtest leadfit`)", "",
         "Pooled lead-aware model (prereg section 11), 16:22 issuance, KRDU truth at offset 0,",
         "leave-one-winter-out. Climatology: R13 (that week and checkpoint, other winters).", ""]
    for c, cell in r["cells"].items():
        name = "shift start (S)" if c == "s" else "02:00"
        L += [f"## Checkpoint {name}: {cell['nights']} night x lead pairs", "",
              "| lead | pairs | Brier (clim) | BSS [90%] | bias | slope | shipped BSS [90%] | shipped bias | swaps allowed |",
              "|---|---|---|---|---|---|---|---|---|"]
        for d, s in cell["per_lead"].items():
            sh = cell["shipped_per_lead"][d]
            L.append(f"| {d} | {s['nights']} | {s['brier']} ({s['brier_clim']}) | {s['bss']} [{s['bss_lo']}, {s['bss_hi']}] | "
                     f"{s['cal_large']:+} | {s['cal_slope']} | {sh['bss']} [{sh['bss_lo']}, {sh['bss_hi']}] | {sh['cal_large']:+} | "
                     f"{'yes' if sh['interval_excludes_0'] else 'no'} |")
        p, sp = cell["pooled"], cell["shipped_pooled"]
        L.append(f"| all | {p['nights']} | {p['brier']} ({p['brier_clim']}) | {p['bss']} [{p['bss_lo']}, {p['bss_hi']}] | "
                 f"{p['cal_large']:+} | {p['cal_slope']} | {sp['bss']} [{sp['bss_lo']}, {sp['bss_hi']}] | {sp['cal_large']:+} | |")
        l2 = cell["lead2"]
        sw = cell["shown_wrong"]
        L += ["", f"Lead 2: pooled slice Brier {l2['pooled_slice']['brier']} against a lead-2-only fit "
                  f"{l2['lead2_only']['brier']} on the same {l2['pooled_slice']['nights']} nights.", "",
              "Shown wrong if (section 11): calibration off by more than 0.12 at any lead: "
              f"{', '.join(map(str, sw['cal_off_at_a_lead'])) or 'no'}; pooled worse than lead-2-only at lead 2: "
              f"{'yes' if sw['pooled_worse_than_lead2_only'] else 'no'}; no lead beyond 2 clears zero: "
              f"{'yes' if sw['no_lead_beyond_2_clears_0'] else 'no'}.", "",
              f"Coefficients (all winters): {json.dumps(cell['coefficients']['beta'])}", "",
              f"Pairs not scored: {len(cell['dropped'])} ({', '.join(cell['dropped'][:12])}{' ...' if len(cell['dropped']) > 12 else ''}).", ""]
    return "\n".join(L)


def write(r: dict, cfg: dict | None = None):
    cfg = cfg or _cfg()
    d = config.ROOT / cfg["lead"]["fit_dir"]
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "predictions.csv", "w", newline="") as f:
        w = csv.DictWriter(f, ["night", "lead", "checkpoint", "p", "p_shipped"], lineterminator="\n")
        w.writeheader()
        w.writerows(r["predictions"])
    body = {k: v for k, v in r.items() if k != "predictions"}
    (d / "scores.json").write_text(json.dumps(body, indent=1, sort_keys=True, default=str) + "\n")
    (d / "report.md").write_text(report_md(r))
    return d
