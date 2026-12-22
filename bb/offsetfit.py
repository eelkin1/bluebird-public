"""The app (TWC) offset fit for the freeze switch (level 4.2; pre-registration ops/prereg/4.2-offset.md).

gap = app reading - KRDU (nearest report within 10 min, from bb.readctx), per reading.
Model (Product Document section 19, prereg section 3), hierarchical over nights:

    gap = mu + gamma * (hour - 22) + u_night + e,   u ~ N(0, tau^2),  e ~ N(0, sigma^2)
    mu ~ N(0, 1.5^2) F,  gamma ~ N(0, 0.3^2) F/h,  tau ~ HalfNormal(1.5) F,  sigma ~ HalfNormal(1.0) F

Fitted exactly on a grid: for each (tau, sigma) the Gaussian part (mu, gamma, night effects) is
integrated in closed form, giving the marginal likelihood and the conditional posterior of
(mu, gamma); the grid weights mix them. numpy only, no sampler, deterministic. Code works in
kelvin differences (1 F = 1/1.8 K); priors are converted from the section's F values.

Selection (prereg section 2): location 27708, in the 21:00-02:00 window, prompted (primary) or
also spontaneous (sensitivity), a KRDU gap present, night from `first_night` up to the freeze.
Switch rule (prereg section 4): at least 7 counted nights -> offset = posterior of mu (mean, SD),
new-night spread sqrt(SD(mu)^2 + tau_hat^2); otherwise zero, SD 2 F. "Provisional" while SD(mu) > 0.5 F.

    python -m bb.offsetfit report [--until YYYY-MM-DD] [--json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from bb import config, readctx, readings

F = 1 / 1.8                       # one °F as a kelvin difference
PRIOR = {"mu_sd": 1.5 * F, "gamma_sd": 0.3 * F, "tau_scale": 1.5 * F, "sigma_scale": 1.0 * F}
RULE = {"min_nights": 7, "trust_sd": 0.5 * F, "fallback_sd": 2.0 * F, "first_night": date(2026, 12, 20),
        "freeze": date(2027, 1, 10), "location": "27708"}


def gaps(recs: list[dict], ctx: dict[str, dict], include_spontaneous: bool = False,
         rule: dict | None = None) -> list[dict]:
    """The readings that count, each with its gap (K), hour offset and night."""
    rule = rule or RULE
    tz = ZoneInfo(config.load("kville")["tz"])
    out = []
    for r in recs:
        if r.get("location") != rule["location"] or not r.get("in_window"):
            continue
        api = r.get("source") == "api"
        if api != bool(rule.get("api")):              # the freeze rule counts hand readings; the season rule logger ones
            continue
        if not api and r.get("tag") != "prompted" and not include_spontaneous:
            continue
        night = date.fromisoformat(r["night"])
        if not rule["first_night"] <= night < rule["freeze"]:
            continue
        krdu = ((ctx.get(r["tap_id"]) or {}).get("context") or {}).get("krdu_k")
        if krdu is None:
            continue
        loc = datetime.fromisoformat(r["read_utc"].replace("Z", "+00:00")).astimezone(tz)
        hour = loc.hour + loc.minute / 60
        hour = hour + 24 if hour < 12 else hour            # 00:30 is 24.5, after 22:00
        out.append({"tap_id": r["tap_id"], "night": r["night"], "gap_k": r["temp_k"] - krdu, "h": hour - 22.0,
                    "tag": r.get("tag")})
    if rule.get("api"):                                # thin the logger to one reading per hour per night
        best: dict = {}
        for g in out:
            k = (g["night"], math.floor(g["h"] + 0.5))
            if k not in best or abs(g["h"] - k[1]) < abs(best[k]["h"] - k[1]):
                best[k] = g
        out = [best[k] for k in sorted(best)]
    return out


def season_rule() -> dict:
    """"""
    kv = config.load("kville")
    end = max(datetime.fromisoformat(p["end"]).date() for p in kv["periods"].values()) + timedelta(days=1)
    return {**RULE, "api": True, "first_night": date.fromisoformat(str(kv["first_tenting_night"])), "freeze": end}


def _halfnormal_logpdf(x: np.ndarray, scale: float) -> np.ndarray:
    return -0.5 * (x / scale) ** 2 - np.log(scale)


def fit(rows: list[dict], prior: dict | None = None, n_grid: int = 60) -> dict:
    """Exact posterior summary on a (tau, sigma) grid. Kelvin differences in, kelvin out."""
    prior = prior or PRIOR
    if not rows:
        return {"n_readings": 0, "n_nights": 0}
    y = np.array([r["gap_k"] for r in rows], float)
    X = np.column_stack([np.ones(len(rows)), [r["h"] for r in rows]])
    nights = sorted({r["night"] for r in rows})
    Z = np.array([[1.0 if r["night"] == n else 0.0 for n in nights] for r in rows])
    S_b = np.diag([prior["mu_sd"] ** 2, prior["gamma_sd"] ** 2])
    taus = np.linspace(0.02, 4 * prior["tau_scale"], n_grid)
    sigmas = np.linspace(0.02, 4 * prior["sigma_scale"], n_grid)
    logw, means, covs, grid = [], [], [], []
    ZZ, I = Z @ Z.T, np.eye(len(y))
    for t in taus:
        for s in sigmas:
            V = t * t * ZZ + s * s * I                      # noise + night effects, given tau and sigma
            M = X @ S_b @ X.T + V                           # marginal covariance of y
            L = np.linalg.cholesky(M)
            a = np.linalg.solve(L, y)
            ll = -0.5 * a @ a - np.log(np.diag(L)).sum()
            Vi = np.linalg.inv(V)
            C = np.linalg.inv(np.linalg.inv(S_b) + X.T @ Vi @ X)
            m = C @ X.T @ Vi @ y
            lp = _halfnormal_logpdf(np.array([t]), prior["tau_scale"])[0] + \
                _halfnormal_logpdf(np.array([s]), prior["sigma_scale"])[0]
            logw.append(ll + lp)
            means.append(m)
            covs.append(C)
            grid.append((t, s))
    w = np.exp(np.array(logw) - max(logw))
    w /= w.sum()
    means, covs, grid = np.array(means), np.array(covs), np.array(grid)
    mean = (w[:, None] * means).sum(0)
    second = (w[:, None, None] * (covs + means[:, :, None] * means[:, None, :])).sum(0)
    cov = second - np.outer(mean, mean)
    mu_sd = math.sqrt(max(cov[0, 0], 0.0))
    # 90% interval of mu from the grid mixture of normals
    xs = np.linspace(mean[0] - 6 * mu_sd - 1e-9, mean[0] + 6 * mu_sd + 1e-9, 2001)
    sd_k = np.sqrt(covs[:, 0, 0])
    cdf = (w[:, None] * 0.5 * (1 + _erf((xs[None, :] - means[:, 0:1]) / (sd_k[:, None] * math.sqrt(2))))).sum(0)
    lo, hi = float(np.interp(0.05, cdf, xs)), float(np.interp(0.95, cdf, xs))
    return {"n_readings": len(y), "n_nights": len(nights),
            "mu_k": float(mean[0]), "mu_sd_k": mu_sd, "mu_90_k": [lo, hi],
            "gamma_k_per_h": float(mean[1]), "gamma_sd_k_per_h": math.sqrt(max(cov[1, 1], 0.0)),
            "tau_k": float((w * grid[:, 0]).sum()), "sigma_k": float((w * grid[:, 1]).sum())}


def _erf(x: np.ndarray) -> np.ndarray:
    return np.vectorize(math.erf)(x)


def switch(primary: dict, rule: dict | None = None) -> dict:
    """Prereg section 4: what the baseline offset becomes at the freeze."""
    rule = rule or RULE
    if primary.get("n_nights", 0) >= rule["min_nights"]:
        sd = math.sqrt(primary["mu_sd_k"] ** 2 + primary["tau_k"] ** 2)
        out = {"switch": True, "mean_k": primary["mu_k"], "sd_k": sd, "mu_sd_k": primary["mu_sd_k"]}
    else:
        out = {"switch": False, "mean_k": 0.0, "sd_k": rule["fallback_sd"], "mu_sd_k": primary.get("mu_sd_k")}
    out["provisional"] = not (primary.get("mu_sd_k") is not None and primary["mu_sd_k"] <= rule["trust_sd"])
    lo_hi = primary.get("mu_90_k")
    out["mu_interval_excludes_zero"] = bool(lo_hi and (lo_hi[0] > 0 or lo_hi[1] < 0))   # section 5: class A call
    return out


def report(recs: list[dict], ctx: dict[str, dict], rule: dict | None = None) -> dict:
    rule = rule or RULE
    p = fit(gaps(recs, ctx, False, rule))
    s = fit(gaps(recs, ctx, True, rule))
    return {"primary": p, "sensitivity_with_spontaneous": s, "switch": switch(p, rule),
            "rule": {k: (v.isoformat() if isinstance(v, date) else v) for k, v in rule.items()}}


def to_f(x: float | None) -> float | None:
    """Render only: a kelvin difference as °F."""
    return None if x is None else round(x * 1.8, 2)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.offsetfit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="the offset fit and the freeze switch, from the stored readings")
    r.add_argument("--json", action="store_true")
    r.add_argument("--season", action="store_true", help="the in-season fit on app readings")
    a = ap.parse_args(argv)
    rep = report(readings.read_all(config.ROOT / readings.ROOT), readctx.merged(config.ROOT / readctx.ROOT),
                 season_rule() if a.season else None)
    if a.json:
        print(json.dumps(rep, indent=1))
        return 0
    p, sw = rep["primary"], rep["switch"]
    print(f"primary: {p.get('n_readings', 0)} readings on {p.get('n_nights', 0)} nights")
    if p.get("n_readings"):
        print(f"  mu {to_f(p['mu_k'])} F (SD {to_f(p['mu_sd_k'])}, 90% {to_f(p['mu_90_k'][0])} to {to_f(p['mu_90_k'][1])}); "
              f"gamma {to_f(p['gamma_k_per_h'])} F/h; tau {to_f(p['tau_k'])} F; sigma {to_f(p['sigma_k'])} F")
    print(f"switch: {'YES' if sw['switch'] else 'no (fewer than 7 nights)'}; offset {to_f(sw['mean_k'])} F, SD {to_f(sw['sd_k'])} F; "
          f"{'provisional' if sw['provisional'] else 'trusted'}" + ("; 90% interval excludes zero (ask Owner)"
                                                                     if sw["mu_interval_excludes_zero"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
