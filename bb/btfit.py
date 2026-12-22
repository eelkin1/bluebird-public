"""Calibration fit for the K-ville backtest (level 2.3 segment 7).

Implements `ops/prereg/2.3-calibration.md` sections 3-5 exactly: logistic regression on the soft
E_phys label, MAP with Gaussian priors (intercept N(0, 1.5²), slopes N(0, 1²) on inputs
standardised with the training fold's mean and SD), one fit per issuance x checkpoint,
leave-one-winter-out predictions, and the full-data coefficients for live use.

Variants (section 4): model A (x_core, x_qmd, x_gefs, + x_obs at 21:34), model B (A + x_ecmwf;
only when ECMWF covers every winter), and the reference variants (raw blend, each input alone).
"""

from __future__ import annotations

import csv
import json
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import backtest, climo, config

ISSUANCES = ("16:22", "21:34")


def _cfg() -> dict:
    return config.load("backtest")


def L(x: float, clip=(0.01, 0.99)) -> float:
    x = min(max(x, clip[0]), clip[1])
    return math.log(x / (1 - x))


# ----- the estimator ---------------------------------------------------------------------
def fit_map(X: np.ndarray, y: np.ndarray, prior_sd: np.ndarray, max_iter: int = 50, tol: float = 1e-9,
            offset: np.ndarray | None = None) -> np.ndarray:
    """MAP logistic regression with soft labels y in [0, 1] and independent N(0, sd²) priors.
    X carries the intercept column. Newton-Raphson on the penalised log-likelihood. `offset` is a
    fixed per-row term added to the linear predictor (the stacked night-1 model, prereg A2)."""
    beta = np.zeros(X.shape[1])
    prec = 1.0 / prior_sd ** 2
    off = np.zeros(len(X)) if offset is None else np.asarray(offset, float)
    for _ in range(max_iter):
        p = 1 / (1 + np.exp(-(off + X @ beta)))
        grad = X.T @ (y - p) - prec * beta
        H = X.T @ (X * (p * (1 - p))[:, None]) + np.diag(prec)
        step = np.linalg.solve(H, grad)
        beta += step
        if np.max(np.abs(step)) < tol:
            break
    return beta


class Model:
    """Standardise -> MAP logistic. Fitted on a training set; predicts probabilities."""

    def __init__(self, cfg: dict | None = None):
        f = (cfg or _cfg())["fit"]
        self.sd_i, self.sd_s = f["prior_sd"]["intercept"], f["prior_sd"]["slope"]
        self.max_iter, self.tol = f["max_iter"], f["tol"]

    def fit(self, X: np.ndarray, y: np.ndarray) -> "Model":
        self.mu = X.mean(axis=0)
        self.sd = X.std(axis=0)
        self.sd[self.sd == 0] = 1.0
        Z = np.column_stack([np.ones(len(X)), (X - self.mu) / self.sd])
        prior = np.array([self.sd_i] + [self.sd_s] * X.shape[1])
        self.beta = fit_map(Z, y, prior, self.max_iter, self.tol)
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        return 1 / (1 + np.exp(-self.logit(X)))

    def logit(self, X: np.ndarray) -> np.ndarray:
        Z = np.column_stack([np.ones(len(X)), (X - self.mu) / self.sd])
        return Z @ self.beta

    def as_dict(self, names: list[str]) -> dict:
        return {"inputs": names, "mean": self.mu.round(6).tolist(), "sd": self.sd.round(6).tolist(),
                "beta": {"intercept": round(float(self.beta[0]), 6),
                         **{n: round(float(b), 6) for n, b in zip(names, self.beta[1:])}}}


# ----- the table of inputs ---------------------------------------------------------------
def obs_so_far(cfg: dict | None = None, dates: list[date] | None = None) -> dict[str, float]:
    """KRDU lowest report (K) from 18:00 local to the 21:34 issuance, per night."""
    cfg = cfg or _cfg()
    ccfg = config.load("climo")
    tz = ccfg["night"]["tz"]
    out = {}
    want = dates or backtest.night_dates(cfg)
    for w in sorted({backtest.winter_of(d) for d in want}):
        ns = climo.nights(climo.load_winter(w, ccfg), ccfg)
        for d in (x for x in want if backtest.winter_of(x) == w):
            n = ns.get(d)
            if not n:
                continue
            a = backtest.checkpoint_utc(d, "18:00", tz)
            b = backtest.checkpoint_utc(d, cfg["fit"]["obs_until_local"], tz)
            vals = [r["t2m_k"] for r in n["rows"] if r["t2m_k"] is not None and a <= climo._t(r) <= b]
            if vals:
                out[d.isoformat()] = min(vals)
    return out


def table(cfg: dict | None = None, nbm_rows: list[dict] | None = None, ens_rows: list[dict] | None = None,
          obs: dict[str, float] | None = None, line_k: float | None = None,
          nights: dict[str, dict] | None = None) -> list[dict]:
    """One row per night x issuance with every input (None where missing) and the labels.
    Feature rows default to the stored files (the line at offset 0); the scoring step passes
    rows recomputed at a moved line, with `line_k` the moved H32 line for x_obs."""
    cfg = cfg or _cfg()
    d = config.ROOT / cfg["out_dir"]
    clip = tuple(cfg["fit"]["logit_clip"])
    if nights is None:
        nights = {r["night"]: r for r in csv.DictReader(open(d / "nights.csv"))}
    if nbm_rows is None:
        nbm_rows = list(csv.DictReader(open(d / "features_nbm.csv")))
    if ens_rows is None:
        ens_rows = list(csv.DictReader(open(d / "features_ens.csv")))
    nbm = {(r["night"], r["issuance"]): r for r in nbm_rows if r["point"] == "krdu"}
    ens = {}
    for r in ens_rows:
        ens.setdefault(r["night"], {})[r["source"]] = r
    obs = obs_so_far(cfg) if obs is None else obs
    line = backtest.lines_k()["h32"] if line_k is None else line_k
    f = lambda v: None if v in (None, "") else float(v)
    rows = []
    for night, nr in nights.items():
        for iss in ISSUANCES:
            nb = nbm.get((night, iss), {})
            g = ens.get(night, {}).get("gefs", {})
            e = ens.get(night, {}).get("ecmwf", {})
            row = {"night": night, "winter": int(nr["winter"]), "week": backtest.week_label(nr), "issuance": iss}
            for c in backtest.CPS:
                row[f"y_{c}"] = f(nr[f"y_krdu_{c}"])
                row[f"y_rtma_{c}"] = f(nr[f"y_rtma_{c}"])
                row[f"krdu_min_{c}_k"] = f(nr[f"krdu_min_{c}_k"])
                for name, v in (("core", f(nb.get(f"core_pmax_{c}"))), ("gefs", f(g.get(f"gefs_frac_{c}"))),
                                ("ecmwf", f(e.get(f"ecmwf_frac_{c}")))):
                    row[f"raw_{name}_{c}"] = v
                    row[f"x_{name}_{c}"] = None if v is None else L(v, clip)
            q = f(nb.get("qmd_tmin_prob_lt273"))
            row["raw_qmd"], row["x_qmd"] = q, (None if q is None else L(q, clip))
            o = obs.get(night)
            row["x_obs"] = (None if o is None else round(o - line, 3)) if iss == "21:34" else 0.0
            rows.append(row)
    return rows


PER_CP = ("core", "gefs", "ecmwf", "wn3")   # inputs that differ by checkpoint

VARIANTS = {
    "A": ["core", "qmd", "gefs", "obs"],
    "B": ["core", "qmd", "gefs", "obs", "ecmwf"],
    "C": ["core", "qmd", "gefs", "obs", "ecmwf", "wn3"],   # WN3 entry test only (bb/btwn3.py, JC-90)
    # S: six-winter B plus a WN3 term on top (prereg A2, post hoc; bb/btstack.py). Same inputs as C,
    # fitted differently: never through Model directly.
    "S": ["core", "qmd", "gefs", "obs", "ecmwf", "wn3"],
    "core_only": ["core"],
    "qmd_only": ["qmd"],
    "gefs_only": ["gefs"],
}


def wn3_purged() -> bool:
    """True once `bb wn3 purge` ran (config wn3 purged): WN3 models are skipped everywhere."""
    return bool(config.load("wn3").get("purged"))


def shipped_variants(cfg: dict | None = None) -> list[str]:
    """[shipped, fallback...] for the live night-1 model (config backtest fit.shipped/fallback;
    fallback may be one variant or a list, e.g. C with [B, A] if WN3 enters, JC-90). After a WN3
    purge, variants that need WN3 are dropped (the fallback then ships)."""
    f = (cfg or _cfg())["fit"]
    out = [f.get("shipped", "A")]
    fb = f.get("fallback")
    for v in ([fb] if isinstance(fb, str) else list(fb or [])):
        if v not in out:
            out.append(v)
    if wn3_purged():
        out = [v for v in out if "wn3" not in VARIANTS.get(v, [])] or ["A"]
    return out


def columns(names: list[str], c: str) -> list[str]:
    return [(f"x_{n}_{c}" if n in PER_CP else f"x_{n}") for n in names]


def inputs(variant: str, iss: str) -> list[str]:
    names = list(VARIANTS[variant])
    if iss != "21:34" and "obs" in names:
        names.remove("obs")
    return names


def matrix(rows: list[dict], names: list[str], c: str) -> np.ndarray:
    cols = [(f"x_{n}_{c}" if n in PER_CP else f"x_{n}") for n in names]
    return np.array([[r[k] for k in cols] for r in rows], dtype=float)


def usable(rows: list[dict], names: list[str], c: str) -> list[dict]:
    cols = [(f"x_{n}_{c}" if n in PER_CP else f"x_{n}") for n in names]
    return [r for r in rows if r[f"y_{c}"] is not None and all(r[k] is not None for k in cols)]


def raw_blend(r: dict, c: str) -> float | None:
    """Product Document §19 item 5: 0.5 x mean(core_pmax, gefs_frac) + 0.5 x NBM-proxy (qmd prob)."""
    a, g, q = r[f"raw_core_{c}"], r[f"raw_gefs_{c}"], r["raw_qmd"]
    if None in (a, g, q):
        return None
    return 0.5 * (a + g) / 2 + 0.5 * q


def lowo_models(rows: list[dict], names: list[str], c: str, cfg: dict | None = None,
                ykey: str | None = None) -> dict[int, Model]:
    """One model per held-out winter, fitted on the other winters."""
    ykey = ykey or f"y_{c}"
    out = {}
    for w in sorted({r["winter"] for r in rows}):
        tr = [r for r in rows if r["winter"] != w]
        out[w] = Model(cfg).fit(matrix(tr, names, c), np.array([r[ykey] for r in tr]))
    return out


def lowo(rows: list[dict], names: list[str], c: str, cfg: dict | None = None,
         ykey: str | None = None) -> dict[str, float]:
    """Leave-one-winter-out predictions {night: p}."""
    out = {}
    for w, m in lowo_models(rows, names, c, cfg, ykey).items():
        te = [r for r in rows if r["winter"] == w]
        for r, p in zip(te, m.predict(matrix(te, names, c))):
            out[r["night"]] = float(p)
    return out


def run(cfg: dict | None = None, variants: list[str] | None = None) -> dict:
    cfg = cfg or _cfg()
    rows = table(cfg)
    ecmwf_winters = {r["winter"] for r in rows if r["x_ecmwf_s"] is not None}
    all_winters = {r["winter"] for r in rows}
    variants = variants or [v for v in VARIANTS if v not in ("C", "S") and (v != "B" or ecmwf_winters == all_winters)]
    preds, coefs, counts = [], {}, {}
    for iss in ISSUANCES:
        sub = [r for r in rows if r["issuance"] == iss]
        for c in backtest.CPS:
            for v in variants:
                names = inputs(v, iss)
                use = usable(sub, names, c)
                p = lowo(use, names, c, cfg)
                full = Model(cfg).fit(matrix(use, names, c), np.array([r[f"y_{c}"] for r in use]))
                coefs[f"{iss}|{c}|{v}"] = full.as_dict(names) | {"nights": len(use)}
                counts[f"{iss}|{c}|{v}"] = len(use)
                preds += [{"night": n, "issuance": iss, "checkpoint": c, "variant": v, "p": round(x, 5)} for n, x in p.items()]
            for r in sub:
                b = raw_blend(r, c)
                if b is not None:
                    preds.append({"night": r["night"], "issuance": iss, "checkpoint": c, "variant": "raw_blend", "p": round(b, 5)})
    return {"predictions": preds, "coefficients": coefs, "counts": counts,
            "variants": variants + ["raw_blend"], "model_b_evaluated": "B" in variants}


def write(res: dict, cfg: dict | None = None):
    cfg = cfg or _cfg()
    d = config.ROOT / cfg["fit"]["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "predictions.csv", "w", newline="") as f:
        w = csv.DictWriter(f, ["night", "issuance", "checkpoint", "variant", "p"], lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(res["predictions"], key=lambda r: (r["issuance"], r["checkpoint"], r["variant"], r["night"])))
    (d / "coefficients.json").write_text(json.dumps(
        {"variants": res["variants"], "model_b_evaluated": res["model_b_evaluated"], "fits": res["coefficients"]},
        indent=1, sort_keys=True) + "\n")
    return d
