"""Scoring the K-ville calibration (level 2.3 segment 8).

Implements `ops/prereg/2.3-calibration.md` sections 6-8 on the out-of-sample predictions of
`bb.btfit`: the Stage 2 bar on the gate cell (16:22, S), the R13 leave-one-winter-out
climatology reference, the week-block bootstrap interval on BSS, calibration slope, CORP
reliability, the 60%/30% track-record lines, every variant on common nights, the shipped
version with the app offset's spread (5-point Gauss-Hermite after calibration), the R7 offset
sensitivity table and the threshold-integrated Brier.
"""

from __future__ import annotations

import csv
import json
import math
from datetime import date

import numpy as np

from bb import backtest, baserate, btens, btfit, btnbm, climo, config, units

GATE = ("16:22", "s")


def _cfg() -> dict:
    return config.load("backtest")


# ----- climatology reference (R13) -------------------------------------------------------
CLOCKS = ("01:00", "02:30", "02:00", "06:00")


def clock_of(night: date, c: str, cfg: dict | None = None) -> str:
    hhmm = (cfg or _cfg())["checkpoints"][c]
    return backtest.shift_start(night) if hhmm == "shift_start" else hhmm


def climo_nights(cfg: dict | None = None) -> list[dict]:
    """"""
    cfg = cfg or _cfg()
    ccfg = config.load("climo")
    h = ccfg["krdu_history"]
    tz = ccfg["night"]["tz"]
    out = []
    for w in range(h["first_winter"], h["last_winter"] + 1):
        for d, n in sorted(climo.nights(climo.load_winter(w, ccfg), ccfg).items()):
            wk = baserate.week_of(d, ccfg)
            if wk is None or not n["coverage"]["ok"]:
                continue
            ser = [(climo._t(r), r["t2m_k"]) for r in n["rows"] if r["t2m_k"] is not None]
            start = backtest.checkpoint_utc(d, cfg["window_start"], tz)
            row = {"night": d.isoformat(), "winter": d.year + (1 if d.month >= 7 else 0), "week": wk}
            for k in CLOCKS:
                row[k] = backtest.min_to(ser, start, backtest.checkpoint_utc(d, k, tz))
            out.append(row)
    return out


def clim_ref(hist: list[dict], winter: int, week: int, clock: str, lines: dict, w32: float) -> float | None:
    ys = [backtest.label(r[clock], w32, lines) for r in hist
          if r["winter"] != winter and r["week"] == week and r[clock] is not None]
    return sum(ys) / len(ys) if ys else None


# ----- scores ----------------------------------------------------------------------------
def brier(p, y) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2))


def bss_interval(p, y, c, blocks, n_boot: int, seed: int, level: float = 0.90) -> tuple[float, float, float]:
    """BSS = 1 - Brier/Brier_clim and a percentile interval from resampling whole blocks."""
    p, y, c = (np.asarray(a, float) for a in (p, y, c))
    keys = sorted(set(blocks))
    idx = {k: np.array([i for i, b in enumerate(blocks) if b == k]) for k in keys}
    se, sc = (p - y) ** 2, (c - y) ** 2
    bss = 1 - se.sum() / sc.sum()
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n_boot):
        pick = np.concatenate([idx[keys[j]] for j in rng.integers(0, len(keys), len(keys))])
        vals.append(1 - se[pick].sum() / sc[pick].sum())
    a = (1 - level) / 2
    return float(bss), float(np.quantile(vals, a)), float(np.quantile(vals, 1 - a))


def calibration_slope(p, y) -> float:
    """Slope of the logistic recalibration y ~ a + b·logit(p) (unpenalised in effect)."""
    x = np.array([btfit.L(v) for v in p])
    X = np.column_stack([np.ones(len(x)), x])
    return float(btfit.fit_map(X, np.asarray(y, float), np.array([1e3, 1e3]))[1])


def pav(p, y) -> np.ndarray:
    """Isotonic (non-decreasing in p) least-squares fit of y: pool adjacent violators."""
    order = np.argsort(p, kind="mergesort")
    ys = np.asarray(y, float)[order]
    vals, wts, ends = [], [], []
    for i, v in enumerate(ys):
        vals.append(v); wts.append(1.0); ends.append(i)
        while len(vals) > 1 and vals[-2] > vals[-1]:
            w = wts[-2] + wts[-1]
            vals[-2] = (vals[-2] * wts[-2] + vals[-1] * wts[-1]) / w
            wts[-2] = w; ends[-2] = ends[-1]
            vals.pop(); wts.pop(); ends.pop()
    fit = np.empty(len(ys))
    start = 0
    for v, e in zip(vals, ends):
        fit[start:e + 1] = v
        start = e + 1
    out = np.empty(len(ys))
    out[order] = fit
    return out


def corp(p, y) -> dict:
    """CORP decomposition of the Brier score: Brier = MCB - DSC + UNC."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    r = pav(p, y)
    s, s_r, s_u = brier(p, y), brier(r, y), brier(np.full(len(y), y.mean()), y)
    return {"mcb": round(s - s_r, 5), "dsc": round(s_u - s_r, 5), "unc": round(s_u, 5)}


def track_record(p, y, hi: float = 0.6, lo: float = 0.3) -> dict:
    p, y = np.asarray(p, float), np.asarray(y, float)
    h, l = p >= hi, p <= lo
    return {"hi": {"said": int(h.sum()), "froze": round(float(y[h].sum()), 1)},
            "lo": {"said": int(l.sum()), "froze": round(float(y[l].sum()), 1)}}


def score(p, y, c, blocks, cfg: dict | None = None) -> dict:
    b = (cfg or _cfg())["score"]
    bss, lo, hi = bss_interval(p, y, c, blocks, b["n_boot"], b["seed"], b["level"])
    return {"nights": len(p), "brier": round(brier(p, y), 5), "brier_clim": round(brier(c, y), 5),
            "bss": round(bss, 4), "bss_lo": round(lo, 4), "bss_hi": round(hi, 4),
            "mean_p": round(float(np.mean(p)), 4), "mean_y": round(float(np.mean(y)), 4),
            "cal_large": round(float(np.mean(p) - np.mean(y)), 4),
            "cal_slope": round(calibration_slope(p, y), 3), "corp": corp(p, y), "track": track_record(p, y)}


def passes(s: dict, cfg: dict | None = None) -> dict:
    b = (cfg or _cfg())["score"]
    cal = abs(s["cal_large"]) <= b["cal_large_max"]
    skill = s["bss_lo"] > 0
    return {"calibration": cal, "skill_interval": skill, "bar": cal and skill, "target_bss": s["bss"] > b["target_bss"]}


# ----- features at a moved line ----------------------------------------------------------
class Raw:
    """Raw backtest rows held once, so features can be recomputed at any line."""

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or _cfg()
        n = cfg["nights"]
        winters = range(n["first_winter"], n["last_winter"] + 1)
        self.nbm = [r for w in winters if btnbm.winter_path(w).exists() for r in btnbm.load_winter(w)]
        self.ens = [r for s in cfg["ens"]["sources"] for w in winters
                    if btens.winter_path(s, w).exists() for r in btens.load_winter(s, w)]
        self.obs = btfit.obs_so_far(cfg)

    def table(self, lines: dict | None = None, w32: float | None = None, cfg: dict | None = None) -> list[dict]:
        lines = lines or backtest.lines_k()
        return btfit.table(cfg, nbm_rows=btnbm.features(self.nbm, lines=lines, w32=w32),
                           ens_rows=btens.features(self.ens, lines=lines, w32=w32), obs=self.obs,
                           line_k=lines["h32"])


def moved(lines: dict, shift_k: float) -> dict:
    return {k: v + shift_k for k, v in lines.items()}


def gh_nodes(sd_k: float, n: int) -> list[tuple[float, float]]:
    """(delta, weight) for E[f(delta)], delta ~ N(0, sd²), by n-point Gauss-Hermite."""
    x, w = np.polynomial.hermite.hermgauss(n)
    return [(float(math.sqrt(2) * sd_k * xi), float(wi / math.sqrt(math.pi))) for xi, wi in zip(x, w)]


def shipped(raw: Raw, base_rows: list[dict], iss: str, c: str, variant: str = "A",
            cfg: dict | None = None) -> dict[str, float]:
    """Section 8: the calibrated model (each fold's coefficients) evaluated with every input
    recomputed at the line moved by -delta (app = KRDU + delta), averaged over delta."""
    cfg = cfg or _cfg()
    off = config.load("climo")["proxy"]["baseline_offset"]
    names = btfit.inputs(variant, iss)
    base_rows = [r for r in base_rows if r["issuance"] == iss]
    if "wn3" in names:          # C or S (JC-90, prereg A2): x_wn3 at every moved line
        from bb import btwn3
        st = btwn3.load_station(None)
        raw = btwn3.WN3Raw(raw, st)
        base_rows = btwn3.add_wn3(base_rows, st)
    from bb import btstack
    use = btfit.usable(base_rows, names, c)
    models = btstack.lowo_variant_models(variant, base_rows, iss, c, cfg)
    keep = {r["night"] for r in use}
    out: dict[str, float] = {}
    hits: dict[str, int] = {}
    base = backtest.lines_k()
    nodes = gh_nodes(off["sd_k"], cfg["score"]["gh_points"])
    for delta, wt in nodes:
        rows = [r for r in raw.table(moved(base, -(off["mean_k"] + delta)), cfg=cfg)
                if r["issuance"] == iss and r["night"] in keep]
        for w, m in models.items():
            te = btfit.usable([r for r in rows if r["winter"] == w], names, c)
            for r, p in zip(te, m.predict(btfit.matrix(te, names, c))):
                out[r["night"]] = out.get(r["night"], 0.0) + wt * float(p)
                hits[r["night"]] = hits.get(r["night"], 0) + 1
    # a night whose moved inputs went missing at any node is dropped, not partly averaged
    return {n: p for n, p in out.items() if hits[n] == len(nodes)}


# ----- the report ------------------------------------------------------------------------
def _f_to_k(f: float) -> float:
    return units.to_si(f, "degF", "temperature")


def run(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    sc = cfg["score"]
    w32 = float(config.load("kville")["threshold"]["w32"])
    base = backtest.lines_k()
    hist = climo_nights(cfg)
    fit = btfit.run(cfg)
    preds: dict[tuple, dict[str, float]] = {}
    for p in fit["predictions"]:
        preds.setdefault((p["issuance"], p["checkpoint"], p["variant"]), {})[p["night"]] = p["p"]
    rows = btfit.table(cfg)
    by = {(r["night"], r["issuance"]): r for r in rows}
    nights_meta = {r["night"]: r for r in rows}

    def clim_for(night: str, c: str, lines: dict) -> float | None:
        r = nights_meta[night]
        return clim_ref(hist, r["winter"], r["week"], clock_of(date.fromisoformat(night), c, cfg), lines, w32)

    def scored(pp: dict[str, float], iss: str, c: str, ykey: str = "y", lines: dict | None = None) -> dict | None:
        lines = lines or base
        keep = []
        for n, p in sorted(pp.items()):
            r = by[(n, iss)]
            y = r[f"{ykey}_{c}"] if ykey != "krdu_moved" else backtest.label(r[f"krdu_min_{c}_k"], w32, lines)
            cl = clim_for(n, c, lines)
            if y is not None and cl is not None:
                keep.append((p, y, cl, (r["winter"], r["week"])))
        if not keep:
            return None
        p, y, cl, b = zip(*keep)
        return score(p, y, cl, list(b), cfg)

    out: dict = {"gate": "16:22|s", "variants": fit["variants"], "model_b_evaluated": fit["model_b_evaluated"]}

    # every cell, model A (all its nights) and the climatology reference itself
    cells = {}
    for iss in btfit.ISSUANCES:
        for c in backtest.CPS:
            s = scored(preds[(iss, c, "A")], iss, c)
            cells[f"{iss}|{c}"] = s | {"pass": passes(s, cfg)}
    out["cells"] = cells
    gate_nights = set(preds[(*GATE, "A")])
    out["gate_dropped"] = sorted(r["night"] for r in rows if r["issuance"] == GATE[0] and r["night"] not in gate_nights)

    # variants on the nights every variant can score (gate cell)
    common = set.intersection(*(set(preds[(*GATE, v)]) for v in fit["variants"]))
    out["variants_common"] = {"nights": len(common), "scores": {
        v: scored({n: preds[(*GATE, v)][n] for n in common}, *GATE) for v in fit["variants"]}}
    out["variants_common"]["scores"]["climatology"] = scored(
        {n: clim_for(n, GATE[1], base) for n in common}, *GATE)

    # shipped version (offset spread after calibration) for every cell
    raw = Raw(cfg)
    ship = {}
    for iss in btfit.ISSUANCES:
        for c in backtest.CPS:
            pp = shipped(raw, rows, iss, c, "A", cfg)
            s = scored(pp, iss, c)
            ship[f"{iss}|{c}"] = s | {"pass": passes(s, cfg)}
            if (iss, c) == GATE:
                gate_ship = pp
    out["shipped"] = ship
    variants = btfit.shipped_variants(cfg)
    live: dict[str, float] = {}
    used: dict[str, str] = {}
    for v in variants:
        for n, p in shipped(raw, rows, *GATE, v, cfg).items():
            if n not in live:
                live[n], used[n] = p, v
    sl = scored(live, *GATE)
    out["shipped_live"] = sl | {"pass": passes(sl, cfg), "variant": variants[0],
                                "fallback_nights": sorted(n for n, v in used.items() if v != variants[0])}

    # R7: the gate cell under other truths, unspread and shipped
    r7 = {}
    for name, kw in [("KRDU, offset 0 (primary)", {}), ("RTMA at 27708", {"ykey": "y_rtma"})] + [
            (f"KRDU, offset {o:+.1f} °F", {"ykey": "krdu_moved", "lines": moved(base, -(_f_to_k(o) - _f_to_k(0)))})
            for o in sc["r7_offsets_f"] + sc.get("r8_offsets_f", [])]:
        row = {}
        both = set(preds[(*GATE, "A")]) & set(gate_ship)       # compared on the same nights
        for label, pp in (("model", preds[(*GATE, "A")]), ("shipped", gate_ship)):
            pp = {n: p for n, p in pp.items() if n in both}
            s = scored(pp, *GATE, **kw)
            row[label] = {k: s[k] for k in ("nights", "brier", "bss", "bss_lo", "bss_hi", "cal_large")} | {"pass": passes(s, cfg)["bar"]}
        r7[name] = row
    out["r7"] = r7

    # threshold-integrated Brier (section 6), model A, gate cell
    out["tib"] = threshold_brier(raw, "A", cfg)
    if fit["model_b_evaluated"]:
        out["ecmwf_rule"] = ecmwf_rule(preds, by, raw, cfg)
    return out


def ecmwf_rule(preds: dict, by: dict, raw: "Raw", cfg: dict) -> dict:
    """Section 7 / JC-2: B ships only if, on the gate cell and the nights both score, its LOWO
    Brier and threshold-integrated Brier are both lower than A's, and B has the lower Brier in
    at least 4 of 6 winters. Otherwise A ships and ECMWF shows live at zero weight."""
    iss, c = GATE
    a, b = preds[(iss, c, "A")], preds[(iss, c, "B")]
    both = sorted(set(a) & set(b))
    y = {n: by[(n, iss)][f"y_{c}"] for n in both}
    ba = brier([a[n] for n in both], [y[n] for n in both])
    bb_ = brier([b[n] for n in both], [y[n] for n in both])
    wins = {}
    for w in sorted({by[(n, iss)]["winter"] for n in both}):
        ns = [n for n in both if by[(n, iss)]["winter"] == w]
        wins[w] = brier([b[n] for n in ns], [y[n] for n in ns]) < brier([a[n] for n in ns], [y[n] for n in ns])
    ta, tb = threshold_brier(raw, "A", cfg, both), threshold_brier(raw, "B", cfg, both)
    need = cfg["score"]["ecmwf_min_winters"]
    ships = bb_ < ba and tb["tib"] < ta["tib"] and sum(wins.values()) >= need
    return {"nights": len(both), "brier_a": round(ba, 5), "brier_b": round(bb_, 5),
            "tib_a": ta["tib"], "tib_b": tb["tib"], "tib_nights": ta["nights"],
            "b_wins_winters": {str(k): v for k, v in wins.items()}, "b_wins": sum(wins.values()),
            "min_winters": need, "b_ships": ships}


def threshold_brier(raw: Raw, variant: str, cfg: dict | None = None, nights: list[str] | None = None) -> dict:
    """Mean LOWO Brier over single lines (no mixture), each line refitted with inputs at it."""
    cfg = cfg or _cfg()
    iss, c = GATE
    names = btfit.inputs(variant, iss)
    per_line, per_night = {}, {}
    for f in cfg["score"]["tib_lines_f"]:
        line = _f_to_k(f)
        lines = {"h32": line, "h31": line}
        rows = [dict(r) for r in raw.table(lines, w32=1.0, cfg=cfg) if r["issuance"] == iss]
        for r in rows:
            m = r[f"krdu_min_{c}_k"]
            r[f"y_{c}"] = None if m is None else float(m < line - 1e-9)
        use = btfit.usable(rows, names, c)
        p = btfit.lowo(use, names, c, cfg)
        y = {r["night"]: r[f"y_{c}"] for r in use}
        per_line[f] = round(brier([p[n] for n in p], [y[n] for n in p]), 5)
        for n in p:
            per_night.setdefault(n, []).append((p[n] - y[n]) ** 2)
    k = len(cfg["score"]["tib_lines_f"])
    full = {n: v for n, v in per_night.items() if len(v) == k and (nights is None or n in nights)}
    return {"variant": variant, "lines_f": cfg["score"]["tib_lines_f"], "per_line": per_line,
            "nights": len(full), "tib": round(float(np.mean([np.mean(v) for v in full.values()])), 5)}


DEVIATIONS = [
    "NBM qmd publishes P(min < 273 K) only. At a moved line (offset spread, threshold sweep) its "
    "input is the stored probability moved by the change in the CDF interpolated from the qmd "
    "percentiles (linear in the normal quantile). Section 8 says every input is recomputed at "
    "the moved line; this is the nearest the archive allows.",
    "Threshold-integrated Brier lines are read literally: single line T < f for f = 28..36 °F.",
    "The RTMA row of the R7 table uses the KRDU climatology reference (no 30-winter RTMA record).",
    "The R7 table adds the offsets the R8 cross-check found (-2.4, -3.1 and -4.6 °F; "
    "independent review F1) to the three registered ones.",
    "Climatology at checkpoint S uses the scored night's clock time (01:00 or 02:30) on every "
    "historical night of that week.",
]


def _pct(x: float) -> str:
    return f"{round(100 * x)}%"


def report_md(r: dict) -> str:
    g, s = r["cells"]["16:22|s"], r["shipped"]["16:22|s"]
    t = g["track"]
    L = ["# Level 2.3 backtest scores (written by `bb backtest score`)", "",
         "Out-of-sample (leave-one-winter-out) predictions, 8 Jan-18 Feb 2021-2026. Primary truth: KRDU,",
         "offset 0. The backtest scores forecasts of the airport reading; the app offset is measured only",
         "by the dry run and the season's logger.", "",
         "## Stage 2 bar, gate cell (16:22 issuance, checkpoint S), model A", "",
         "| | calibrated model | shipped (offset spread) |", "|---|---|---|",
         f"| nights | {g['nights']} | {s['nights']} |",
         f"| Brier (climatology) | {g['brier']} ({g['brier_clim']}) | {s['brier']} ({s['brier_clim']}) |",
         f"| BSS [90% interval] | {g['bss']} [{g['bss_lo']}, {g['bss_hi']}] | {s['bss']} [{s['bss_lo']}, {s['bss_hi']}] |",
         f"| mean forecast - mean label | {g['cal_large']:+} | {s['cal_large']:+} |",
         f"| calibration slope | {g['cal_slope']} | {s['cal_slope']} |",
         f"| CORP MCB / DSC / UNC | {g['corp']['mcb']} / {g['corp']['dsc']} / {g['corp']['unc']} | {s['corp']['mcb']} / {s['corp']['dsc']} / {s['corp']['unc']} |",
         f"| bar met | {'yes' if g['pass']['bar'] else 'NO'} | {'yes' if s['pass']['bar'] else 'NO'} |", "",
         f"Track record (calibrated model): nights we said 60% or more: {t['hi']['froze']:g} of {t['hi']['said']} froze; "
         f"nights we said 30% or less: {t['lo']['froze']:g} of {t['lo']['said']} froze (soft labels).", "",
         f"Nights not scored (an input missing): {', '.join(r['gate_dropped']) or 'none'}.", "",
         "## Offset sensitivity (R7), gate cell", "",
         "| truth | model Brier | model BSS [90%] | model bias | shipped Brier | shipped BSS [90%] | shipped bias | bar (model / shipped) |",
         "|---|---|---|---|---|---|---|---|"]
    for name, row in r["r7"].items():
        m, sh = row["model"], row["shipped"]
        L.append(f"| {name} | {m['brier']} | {m['bss']} [{m['bss_lo']}, {m['bss_hi']}] | {m['cal_large']:+} | "
                 f"{sh['brier']} | {sh['bss']} [{sh['bss_lo']}, {sh['bss_hi']}] | {sh['cal_large']:+} | "
                 f"{'yes' if m['pass'] else 'NO'} / {'yes' if sh['pass'] else 'NO'} |")
    vc = r["variants_common"]
    L += ["", f"## Every variant, gate cell, on the {vc['nights']} nights all can score", "",
          "| variant | Brier | BSS [90%] | bias |", "|---|---|---|---|"]
    for v, x in vc["scores"].items():
        L.append(f"| {v} | {x['brier']} | {x['bss']} [{x['bss_lo']}, {x['bss_hi']}] | {x['cal_large']:+} |")
    b_ok = (r.get("ecmwf_rule") or {}).get("b_ships")
    L += ["", ("Model A is the base model (section 4); under the section 7 ECMWF rule model B passes "
               "(below). Switching the live model to B is Owner's call." if b_ok else
               "Model A ships as pre-registered (sections 4 and 7); the variants are reported, not chosen among."),
          f"Model B (ECMWF) evaluated: {'yes' if r['model_b_evaluated'] else 'no, ECMWF 2025-26 not yet pulled'}.", "",
          "## Every cell, model A", "",
          "| cell | Brier | BSS [90%] | bias | slope | shipped Brier | shipped bias |", "|---|---|---|---|---|---|---|"]
    for k, x in r["cells"].items():
        sh = r["shipped"][k]
        L.append(f"| {k.replace('|', ' ')} | {x['brier']} | {x['bss']} [{x['bss_lo']}, {x['bss_hi']}] | {x['cal_large']:+} | "
                 f"{x['cal_slope']} | {sh['brier']} | {sh['cal_large']:+} |")
    er = r.get("ecmwf_rule")
    if er:
        L += ["", "## ECMWF entry rule (section 7, JC-2), gate cell", "",
              f"On {er['nights']} nights both score: Brier A {er['brier_a']}, B {er['brier_b']}; threshold-integrated "
              f"A {er['tib_a']}, B {er['tib_b']} ({er['tib_nights']} nights); B lower in {er['b_wins']} of "
              f"{len(er['b_wins_winters'])} winters (needs {er['min_winters']}). "
              + ("**Model B ships.**" if er["b_ships"] else "**Model A ships; ECMWF shows live at zero weight.**")]
    tib = r["tib"]
    L += ["", "## Threshold-integrated Brier (model A, gate cell)", "",
          f"{tib['tib']} over lines {tib['lines_f'][0]}-{tib['lines_f'][-1]} °F on {tib['nights']} nights; per line: "
          + ", ".join(f"{k} °F {v}" for k, v in tib["per_line"].items()) + ".", "",
          "## Deviations from the pre-registration", ""] + [f"- {d}" for d in DEVIATIONS]
    return "\n".join(L) + "\n"


def write(r: dict, cfg: dict | None = None):
    cfg = cfg or _cfg()
    d = config.ROOT / cfg["score"]["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "score.json").write_text(json.dumps(r, indent=1, sort_keys=True, default=str) + "\n")
    (d / "report.md").write_text(report_md(r))
    return d
