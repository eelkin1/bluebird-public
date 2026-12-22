"""Number B, F(t), sigma_upd and the 9:45 pm tau from the history (level 2.4 segment 7).

`ops/prereg/2.4-call-model.md` sections 7-10. Nothing here is fitted to grace labels except
F(t), which is the empirical announcement-time distribution itself. Writes
`data/backtest/ecall/grace_extras.json`.
"""

from __future__ import annotations

import csv
import json
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from bb import btecall, btlead, btnbm, climo, config, grace

NO_DECAY = math.inf
TAU_GRID_H = (1, 2, 3, 4, 6, 8, 12, 24, NO_DECAY)


def _tk(t) -> str:
    return "no_decay" if t == NO_DECAY else str(t)
STEP_H = 0.5


# ----- F(t) ------------------------------------------------------------------------------
def hours_after_noon(night: date, stamp: str) -> float:
    """'YYYY-MM-DD HH:MM' local -> hours after 12:00 on the night's date (earlier days < 0)."""
    t = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    return (t - datetime(night.year, night.month, night.day, 12)).total_seconds() / 3600


def f_table(times_h: list[float], end_h: float = 18.0) -> list[tuple[float, float]]:
    """Empirical CDF on half-hour steps from 12:00 (0 h) to 06:00 next day (18 h)"""
    n = len(times_h)
    cap = 1 - 1 / (n + 2)
    out = []
    for i in range(int(end_h / STEP_H) + 1):
        h = i * STEP_H
        out.append((h, round(min(sum(1 for t in times_h if t <= h) / n, cap), 4)))
    return out


def announcement_cdf(labs: list[dict]) -> dict:
    graced = [r for r in btecall.observable(labs) if r["label_weather_shift"] == "1" and r["first_announced_wx_shift"]]
    times = [hours_after_noon(date.fromisoformat(r["night_ET"]), r["first_announced_wx_shift"]) for r in graced]
    tab = f_table(times)
    at = lambda hhmm: grace.f_announced((int(hhmm[:2]) + int(hhmm[3:]) / 60 - 12) % 24, tab)
    return {"nights": len(times), "earlier_day": sum(1 for t in times if t < 0), "table": tab,
            "F_at": {k: round(at(k), 3) for k in ("18:00", "21:30", "23:30", "00:22", "01:52")}}


# ----- sigma_upd -------------------------------------------------------------------------
def _tz() -> str:
    return config.load("climo")["night"]["tz"]


def _krdu_mean(rows, key_fn):
    out = {}
    for r in rows:
        if r["field"] == "tmp_mean" and r.get("point", "krdu") == "krdu" and r["value"] not in ("", None):
            out.setdefault(key_fn(r), {})[r["valid_utc"]] = float(r["value"])
    return out


def sigma_upd(winters: list[int]) -> dict:
    """RMS change of the NBM core minimum (KRDU, common valid times) from 16:22 to 21:34
    (night 1) and from lead d to night-1 16:22 (nights 2-7)."""
    n1, lead = {}, {}
    for w in winters:
        n1.update(_krdu_mean(btnbm.load_winter(w), lambda r: (r["night"], r["issuance"])))
        if btlead.winter_path(w).exists():
            lead.update(_krdu_mean([r for r in btlead.load_winter(w) if r["product"] == "core" and not r["member"]],
                                   lambda r: (r["night"], int(r["lead"]))))
    diffs = {1: []}
    for (night, iss), a in n1.items():
        if iss != "16:22" or (night, "21:34") not in n1:
            continue
        b = n1[(night, "21:34")]
        common = sorted(set(a) & set(b))
        if common:
            diffs[1].append(min(b[t] for t in common) - min(a[t] for t in common))
    for (night, d), a in lead.items():
        b = n1.get((night, "16:22"))
        common = sorted(set(a) & set(b or {}))
        if common:
            diffs.setdefault(d, []).append(min(b[t] for t in common) - min(a[t] for t in common))
    return {str(d): {"nights": len(v), "rms_k": round(float(np.sqrt(np.mean(np.square(v)))), 3)}
            for d, v in sorted(diffs.items()) if v}


# ----- tau -------------------------------------------------------------------------------
def tau_pairs(winters: list[int]) -> list[dict]:
    """Per night: e_now (KRDU near 21:00 local minus the 21:34 run's mean valid 21:00) and
    (hours after 21:00, NBM mean, KRDU) for 22:00-06:00 local at native hours."""
    tz = ZoneInfo(_tz())
    ccfg = config.load("climo")
    out = []
    for w in winters:
        nbm = _krdu_mean(btnbm.load_winter(w), lambda r: (r["night"], r["issuance"]))
        nights = climo.nights(climo.load_winter(w, ccfg), ccfg)
        for (night, iss), mean in nbm.items():
            if iss != "21:34":
                continue
            d = date.fromisoformat(night)
            n = nights.get(d)
            if not n:
                continue
            obs = [(climo._t(r), r["t2m_k"]) for r in n["rows"] if r["t2m_k"] is not None]

            def near(t, tol_min=15):
                c = [(abs((ot - t).total_seconds()), v) for ot, v in obs if abs((ot - t).total_seconds()) <= tol_min * 60]
                return min(c)[1] if c else None
            t0 = datetime(d.year, d.month, d.day, 21, tzinfo=tz).astimezone(timezone.utc)
            k0 = t0.strftime("%Y-%m-%dT%H:%MZ")
            o0 = near(t0)
            if k0 not in mean or o0 is None:
                continue
            pts = []
            for h in range(1, 10):                       # 22:00 .. 06:00
                t = t0 + timedelta(hours=h)
                k, o = t.strftime("%Y-%m-%dT%H:%MZ"), near(t)
                if k in mean and o is not None:
                    pts.append((float(h), mean[k], o))
            if pts:
                out.append({"night": night, "winter": w, "e_now": o0 - mean[k0], "pts": pts})
    return out


def tau_mse(pairs: list[dict], tau: float | None) -> float:
    err = [(m + (p["e_now"] * math.exp(-h / tau) if tau else 0.0) - o) ** 2 for p in pairs for h, m, o in p["pts"]]
    return float(np.mean(err))


def fit_tau(pairs: list[dict]) -> dict:
    best = lambda ps: min(TAU_GRID_H, key=lambda t: tau_mse(ps, t))
    lowo = {}
    for w in sorted({p["winter"] for p in pairs}):
        tr = [p for p in pairs if p["winter"] != w]
        te = [p for p in pairs if p["winter"] == w]
        t = best(tr)
        lowo[str(w)] = {"tau_h": _tk(t), "rmse_k": round(math.sqrt(tau_mse(te, t)), 3),
                        "rmse_tau4_k": round(math.sqrt(tau_mse(te, 4)), 3),
                        "rmse_uncorrected_k": round(math.sqrt(tau_mse(te, None)), 3)}
    return {"nights": len(pairs), "grid_h": [_tk(t) for t in TAU_GRID_H], "tau_h": _tk(best(pairs)),
            "rmse_by_tau_k": {_tk(t): round(math.sqrt(tau_mse(pairs, t)), 3) for t in TAU_GRID_H},
            "rmse_uncorrected_k": round(math.sqrt(tau_mse(pairs, None)), 3), "lowo": lowo}


# ----- Number B on the labelled nights ---------------------------------------------------
def number_b_nights() -> list[dict]:
    d = config.ROOT / config.load("backtest")["ecall"]["out_dir"]
    q = {r["night"]: r for r in csv.DictReader(open(d / "q.csv"))}
    labs = {r["night_ET"]: r for r in btecall.labels()}
    out = []
    for n, r in sorted(q.items()):
        b = grace.number_b(float(r["q_s"]), float(r["q_06"]))
        lab = labs[n]
        out.append({"night": n, "number_b": round(b, 3), "line": grace.frequency_line(b) if b > 0 else "none",
                    "late_release": bool(lab["late_release_wx_post_ET"]), "label_shift": lab["label_weather_shift"]})
    return out


def run() -> dict:
    cfg = config.load("backtest")
    winters = list(range(cfg["nights"]["first_winter"], cfg["nights"]["last_winter"] + 1))
    res = {"announcement_cdf": announcement_cdf(btecall.labels()), "sigma_upd": sigma_upd(winters),
           "tau": fit_tau(tau_pairs(winters)), "number_b": number_b_nights()}
    p = config.ROOT / cfg["ecall"]["out_dir"] / "grace_extras.json"
    p.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return res
