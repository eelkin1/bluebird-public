"""Call model v2: fit a, b and choose Delta on the labelled nights (level 2.4 segment 6).

Implements `ops/prereg/2.4-call-model.md` section 4:

    p_wx(S) = 1 - (1 - p_cold)(1 - K),  p_cold = logistic(a + b * L(q_{S+Delta})),
    K = 1 - (1 - p_ice)(1 - p_snow)(1 - p_other)   (config paths, held fixed)

MAP with a ~ N(0, 1.5²), b ~ N(1, 0.5²) on the Bernoulli likelihood of p_wx (Newton with a
backtracking step); posterior intervals by the Laplace approximation. Delta by leave-one-
spell-out (LOSpO) mean log score with the one-SE rule. Variants (reported, never chosen):
Firth logistic on p_cold alone, doubled prior widths, p_cold alone, the fit with the nights
decided before 16:22. Leave-one-season-out as a stress test. Writes
`data/backtest/ecall/callmodel.json`.
"""

from __future__ import annotations

import csv
import json
import math
import re

import numpy as np

from bb import btecall, config, grace, history_check

DELTAS = {0: "q_s", 2: "q_s2", 4: "q_s4"}
PRIOR = {"mean": np.array([0.0, 1.0]), "sd": np.array([1.5, 0.5])}
EPS = 1e-12


# ----- the estimator ---------------------------------------------------------------------
def _p(theta: np.ndarray, x: np.ndarray, k: np.ndarray) -> np.ndarray:
    s = 1 / (1 + np.exp(-(theta[0] + theta[1] * x)))
    return k + (1 - k) * s


def log_post(theta, x, y, k, prior=PRIOR) -> float:
    p = np.clip(_p(theta, x, k), EPS, 1 - EPS)
    ll = float(np.sum(y * np.log(p) + (1 - y) * np.log(1 - p)))
    return ll - float(np.sum((theta - prior["mean"]) ** 2 / (2 * prior["sd"] ** 2)))


def _grad_hess(theta, x, y, k, prior):
    s = 1 / (1 + np.exp(-(theta[0] + theta[1] * x)))
    p = np.clip(k + (1 - k) * s, EPS, 1 - EPS)
    dp = (1 - k) * s * (1 - s)                       # dp/dz
    d2p = dp * (1 - 2 * s)                            # d2p/dz2
    dl = y / p - (1 - y) / (1 - p)                    # dl/dp
    d2l = -y / p ** 2 - (1 - y) / (1 - p) ** 2        # d2l/dp2
    gz = dl * dp
    hz = d2l * dp ** 2 + dl * d2p
    X = np.column_stack([np.ones_like(x), x])
    g = X.T @ gz - (theta - prior["mean"]) / prior["sd"] ** 2
    H = X.T @ (X * hz[:, None]) - np.diag(1 / prior["sd"] ** 2)
    return g, H


def fit(x, y, k, prior=PRIOR, max_iter: int = 100, tol: float = 1e-10) -> dict:
    x, y, k = map(lambda v: np.asarray(v, float), (x, y, k))
    theta = prior["mean"].astype(float).copy()
    lp = log_post(theta, x, y, k, prior)
    for _ in range(max_iter):
        g, H = _grad_hess(theta, x, y, k, prior)
        try:
            step = -np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            step = g * 0.1
        if g @ step < 0:                                  # not an ascent direction
            step = g * 0.1
        t = 1.0
        while t > 1e-8:
            new = theta + t * step
            lp_new = log_post(new, x, y, k, prior)
            if lp_new >= lp - 1e-12:
                break
            t /= 2
        theta, done = new, np.max(np.abs(t * step)) < tol
        lp = lp_new
        if done:
            break
    _, H = _grad_hess(theta, x, y, k, prior)
    cov = np.linalg.inv(-H)
    se = np.sqrt(np.diag(cov))
    z90 = 1.6448536
    return {"a": float(theta[0]), "b": float(theta[1]), "se": se.tolist(),
            "a_90": [float(theta[0] - z90 * se[0]), float(theta[0] + z90 * se[0])],
            "b_90": [float(theta[1] - z90 * se[1]), float(theta[1] + z90 * se[1])],
            "log_post": lp}


def firth(x, y, max_iter: int = 100, tol: float = 1e-10) -> dict:
    """Firth-penalised logistic regression on p_cold alone (y in {0, 1})."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    X = np.column_stack([np.ones_like(x), x])
    beta = np.zeros(2)
    for _ in range(max_iter):
        p = 1 / (1 + np.exp(-(X @ beta)))
        W = p * (1 - p)
        info = X.T @ (X * W[:, None])
        inv = np.linalg.inv(info)
        h = np.einsum("ij,jk,ik->i", X * np.sqrt(W)[:, None], inv, X * np.sqrt(W)[:, None])
        u = X.T @ (y - p + h * (0.5 - p))
        step = inv @ u
        step *= min(1.0, 5.0 / max(1e-12, np.max(np.abs(step))))
        beta += step
        if np.max(np.abs(step)) < tol:
            break
    return {"a": float(beta[0]), "b": float(beta[1])}


def predict(theta: dict, x, k) -> np.ndarray:
    return _p(np.array([theta["a"], theta["b"]]), np.asarray(x, float), np.asarray(k, float))


def log_score(p, y) -> np.ndarray:
    p = np.clip(np.asarray(p, float), EPS, 1 - EPS)
    y = np.asarray(y, float)
    return y * np.log(p) + (1 - y) * np.log(1 - p)


# ----- the data --------------------------------------------------------------------------
def storm_reason(reasons: str, pats: list[str]) -> bool:
    return any(re.search(p, reasons or "", re.I) for p in pats)


def nights(cfg: dict | None = None) -> list[dict]:
    """One row per observable labelled night: label, spell, season, decided flag, q at each
    Delta, the fixed other-path probability K and its parts."""
    cfg = cfg or config.load("backtest")
    gp = grace.paths_cfg()
    d = config.ROOT / cfg["ecall"]["out_dir"]
    labs = btecall.labels(cfg)
    by_night = {r["night_ET"]: r for r in labs}
    q = {r["night"]: r for r in csv.DictReader(open(d / "q.csv"))}
    gi = {r["night"]: r for r in csv.DictReader(open(d / "grace_inputs.csv"))}
    storm_pats = [p for p in cfg["ecall"]["non_temperature_patterns"] if "game" not in p and "temperatures" not in p]
    out = []
    for r in btecall.observable(labs):
        n = r["night_ET"]
        g = gi[n]
        prev = by_night.get(_prev(n))
        storm_prev = bool(prev and prev["label_weather_shift"] == "1" and storm_reason(prev["wx_reasons"], storm_pats))
        f = lambda v: None if v in ("", None) else float(v)
        pi = grace.p_ice(f(g["p_ice_001in"]), gp)
        ps = grace.p_snow(f(g["p_snow_2in"]), g["storm_warnings"].split(), storm_prev, None, gp)
        po = grace.p_other(None, None, gp)
        pn = grace.p_nws(g.get("nws_products", "").split(), gp)
        out.append({"night": n, "season": r["season"], "y": int(r["label_weather_shift"]),
                    "spell": f"spell{r['spell_id']}" if r["spell_id"] else n,
                    "decided_1622": r["decided_by_1622"] == "1",
                    **{f"x{dl}": grace.logit(float(q[n][col])) for dl, col in DELTAS.items()},
                    "q_06": float(q[n]["q_06"]), "q_s": float(q[n]["q_s"]),
                    "p_ice": pi, "p_snow": ps, "p_nws": pn, "p_other": po, "storm_prev": storm_prev,
                    "k": 1 - (1 - pi) * (1 - ps) * (1 - pn) * (1 - po)})
    return out


def _prev(night: str) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(night) - timedelta(days=1)).isoformat()


# ----- cross-validation ------------------------------------------------------------------
def cv(rows: list[dict], dl: int, group: str, prior=PRIOR, use_k: bool = True) -> dict[str, float]:
    """Out-of-fold p_wx for each night, folds by `group` (spell or season)."""
    out = {}
    for gval in sorted({r[group] for r in rows}):
        tr = [r for r in rows if r[group] != gval]
        te = [r for r in rows if r[group] == gval]
        k_tr = [r["k"] if use_k else 0.0 for r in tr]
        th = fit([r[f"x{dl}"] for r in tr], [r["y"] for r in tr], k_tr, prior)
        for r, p in zip(te, predict(th, [r[f"x{dl}"] for r in te], [r["k"] if use_k else 0.0 for r in te])):
            out[r["night"]] = float(p)
    return out


def choose_delta(rows: list[dict]) -> dict:
    """LOSpO mean log score per Delta; the best wins unless a smaller Delta is within 1 SE."""
    ys = {r["night"]: r["y"] for r in rows}
    per = {}
    for dl in DELTAS:
        p = cv(rows, dl, "spell")
        per[dl] = {n: float(log_score([p[n]], [ys[n]])[0]) for n in ys}
    mean = {dl: float(np.mean(list(v.values()))) for dl, v in per.items()}
    best = max(mean, key=lambda dl: mean[dl])
    chosen, se = best, {}
    for dl in sorted(DELTAS):
        diff = np.array([per[best][n] - per[dl][n] for n in ys])
        se[dl] = float(diff.std(ddof=1) / math.sqrt(len(diff))) if dl != best else 0.0
        if dl < chosen and mean[best] - mean[dl] <= se[dl]:
            chosen = dl
    briers = {}
    for dl in DELTAS:
        p = cv(rows, dl, "spell")
        briers[dl] = float(np.mean([(p[n] - ys[n]) ** 2 for n in ys]))
    return {"mean_log_score": mean, "se_vs_best": se, "best": best, "chosen": chosen, "brier": briers}


def effective_threshold() -> dict:
    """[warmest graced, coldest tented] lowest reading 18:00-S, KRDU and RTMA 27708 (K, °F)."""
    labs = {r["night_ET"]: r for r in btecall.labels()}
    out = {}
    for src in ("krdu", "rtma"):
        g = [f[f"{src}_min_to_s_k"] for f in history_check.build()["facts"]
             if f["label"] == 1 and f[f"{src}_min_to_s_k"] is not None]
        t = [f[f"{src}_min_to_s_k"] for f in history_check.build()["facts"]
             if f["label"] == 0 and f[f"{src}_min_to_s_k"] is not None and int(labs[f["night"]]["n_checks_18_08"] or 0) > 0]
        lo, hi = max(g), min(t)
        out[src] = {"warmest_graced_f": round((lo - 273.15) * 1.8 + 32, 1),
                    "coldest_tented_checked_f": round((hi - 273.15) * 1.8 + 32, 1),
                    "overlap": bool(lo > hi), "graced": len(g), "tented_checked": len(t)}
    return out


def run(cfg: dict | None = None) -> dict:
    allrows = nights(cfg)
    fitrows = [r for r in allrows if not r["decided_1622"]]
    ys = np.array([r["y"] for r in fitrows], float)
    const = float(ys.mean())
    res = {"nights_observable": len(allrows), "nights_fit": len(fitrows),
           "graced_fit": int(ys.sum()), "decided_1622_left_out": [r["night"] for r in allrows if r["decided_1622"]],
           "constant_log_score": float(np.mean(log_score([const] * len(ys), ys)))}
    dsel = choose_delta(fitrows)
    res["delta"] = dsel
    dl = dsel["chosen"]
    X = lambda rows: [r[f"x{dl}"] for r in rows]
    Y = lambda rows: [r["y"] for r in rows]
    full = fit(X(fitrows), Y(fitrows), [r["k"] for r in fitrows])
    res["fit"] = full
    loso = cv(fitrows, dl, "season")
    res["loso"] = {s: {"nights": sum(1 for r in fitrows if r["season"] == s),
                       "log_score": float(np.mean([log_score([loso[r['night']]], [r['y']])[0] for r in fitrows if r["season"] == s])),
                       "constant_log_score": float(np.mean(log_score(
                           [np.mean([x["y"] for x in fitrows if x["season"] != s])] * sum(1 for r in fitrows if r["season"] == s),
                           [r["y"] for r in fitrows if r["season"] == s])))}
                   for s in sorted({r["season"] for r in fitrows})}
    doubled = {"mean": PRIOR["mean"], "sd": PRIOR["sd"] * 2}
    with_decided = fit(X(allrows), Y(allrows), [r["k"] for r in allrows])
    res["variants"] = {
        "doubled_priors": fit(X(fitrows), Y(fitrows), [r["k"] for r in fitrows], doubled),
        "p_cold_only": fit(X(fitrows), Y(fitrows), [0.0] * len(fitrows)),
        "firth_p_cold_only": firth(X(fitrows), Y(fitrows)),
        "with_decided_1622": with_decided,
    }
    lo_all = cv(allrows, dl, "spell")
    res["variants"]["with_decided_1622"]["lospo_log_score_on_fit_nights"] = float(np.mean(
        [log_score([lo_all[r["night"]]], [r["y"]])[0] for r in fitrows]))
    res["lospo_log_score_chosen"] = dsel["mean_log_score"][dl]
    res["effective_threshold"] = effective_threshold()
    res["wrong_if"] = {
        "lospo_worse_than_constant": dsel["mean_log_score"][dl] < res["constant_log_score"],
        "loso_worse_than_constant": any(v["log_score"] < v["constant_log_score"] for v in res["loso"].values()),
        "b_interval_includes_0": full["b_90"][0] <= 0 <= full["b_90"][1],
    }
    p_in = predict(full, [r[f"x{dl}"] for r in allrows], [r["k"] for r in allrows])
    res["nights"] = [{"night": r["night"], "y": r["y"], "decided_1622": r["decided_1622"],
                      "q": round(1 / (1 + math.exp(-r[f"x{dl}"])), 4), "k": round(r["k"], 4),
                      "p_wx_in_sample": round(float(p), 4)} for r, p in zip(allrows, p_in)]
    return res


def write(res: dict, cfg: dict | None = None):
    cfg = cfg or config.load("backtest")
    p = config.ROOT / cfg["ecall"]["out_dir"] / "callmodel.json"
    clean = json.loads(json.dumps(res, default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o)))
    rnd = lambda v: round(v, 4) if isinstance(v, float) else ({k: rnd(x) for k, x in v.items()} if isinstance(v, dict) else ([rnd(x) for x in v] if isinstance(v, list) else v))
    p.write_text(json.dumps(rnd(clean), indent=1, sort_keys=True) + "\n")
    return p
