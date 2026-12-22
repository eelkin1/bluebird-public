"""Scoring the year-round tests (level 4.4a; ops/prereg/4.4a-yearround.md, JC-136, JC-137).

`frame()` turns the pulled archive (data/yearround) into one row per station, issue day, lead and
kind: truth, the two climate lines, members' event chances by centre, NBM percentiles and the
WeatherNext day quantiles. `t1()` scores G against GW (section 3) and writes
reports/yearround_t1.json once. T2 (the fitted blend) reads the same frame.

Event day = the local standard-time calendar day (the NWS climate day: midnight to midnight EST,
05Z to 05Z), as the prereg says. Everything stays in kelvin; °F only where the source is °F
(CLI and ASOS), converted on read.
"""

from __future__ import annotations

import gzip
import csv
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist

import numpy as np

from bb import baseline, config, events, units, yrframe

LST = timedelta(hours=5)          # EST, both stations (America/New_York standard time)
EV_CFG = None


def _yr() -> dict:
    return config.load("yearround")


def _ev_cfg() -> dict:
    global EV_CFG
    EV_CFG = EV_CFG or config.load("events")
    return EV_CFG


def _f2k(f) -> float | None:
    try:
        return None if f in (None, "None", "") else units.f_to_k(float(f))
    except ValueError:
        return None


# ---- observations: truth and lines ---------------------------------------------------------------

def asos(station: str, root: Path) -> dict[date, tuple[float | None, float | None]]:
    out = {}
    with gzip.open(root / f"asos_daily_{station}.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            out[date.fromisoformat(r["day"])] = (_f2k(r["max_temp_f"]), _f2k(r["min_temp_f"]))
    return out


def cli(station: str, root: Path) -> dict[date, tuple[float | None, float | None]]:
    p = root / f"cli_{station}.json"
    if not p.exists():
        return {}
    return {date.fromisoformat(r["valid"]): (_f2k(r.get("high")), _f2k(r.get("low")))
            for r in json.loads(p.read_text())}


def truth(cli_d: dict, asos_d: dict, d: date, kind: str) -> tuple[float | None, str | None]:
    i = 0 if kind == "temp_max" else 1
    v = (cli_d.get(d) or (None, None))[i]
    if v is not None:
        return v, "cli"
    v = (asos_d.get(d) or (None, None))[i]
    return (v, "asos") if v is not None else (None, None)


def lines(asos_d: dict, d: date, kind: str, c: dict) -> tuple[float, float] | None:
    """20th and 80th percentiles of the kind over climo years, days within ±window of the date."""
    lc = c["lines"]
    y0, y1 = lc["climo_years"]
    w = int(lc["window_days"])
    i = 0 if kind == "temp_max" else 1
    vals = []
    for y in range(y0, y1 + 1):
        try:
            mid = d.replace(year=y)
        except ValueError:
            mid = date(y, 2, 28)
        for k in range(-w, w + 1):
            v = (asos_d.get(mid + timedelta(days=k)) or (None, None))[i]
            if v is not None:
                vals.append(v)
    if len(vals) < 50:
        return None
    lo, hi = np.percentile(vals, [float(p) for p in lc["percentiles"]])
    return float(lo), float(hi)


# ---- forecasts ---------------------------------------------------------------------------------

def _load(d: Path, schema: str) -> list[dict]:
    out = []
    for p in sorted(d.glob("*.jsonl")) if d.exists() else []:
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("schema") == schema and r.get("status") == "ok":
                out.append(r)
    return out


def day_window(D: date) -> tuple[datetime, datetime]:
    s = datetime(D.year, D.month, D.day, tzinfo=timezone.utc) + LST
    return s, s + timedelta(days=1)


def member_paths(rec: dict, station: str) -> list[events.MemberPath]:
    b = rec["by_station"][station]
    raw = {"source": rec["source"], "init_utc": rec["init"], "native_step_h": rec["native_step_h"],
           "inst": b["inst"], "period_min_end": b.get("period_min_end") or {}}
    return events.from_ens(raw, _ev_cfg())


def nbm_entry(rec: dict | None, station: str, D: date, kind: str) -> dict | None:
    """NBM's own window for the day (MaxT 12Z-06Z, MinT 00Z-18Z), used as it is (prereg 2)."""
    if not rec:
        return None
    start = f"{D.isoformat()}T{'12' if kind == 'temp_max' else '00'}:00:00Z"
    return next((r for r in rec["by_station"].get(station, []) if r["kind"] == kind and r["start_utc"] == start), None)


def wn3_hours(rec: dict | None, D: date) -> list[tuple[float, float, float]] | None:
    """(p10, p50, p90) for each native hour inside the event day (inclusive ends, like members)."""
    if not rec:
        return None
    init = datetime.strptime(rec["init"], "%Y-%m-%dT%HZ").replace(tzinfo=timezone.utc)
    h0, h1 = rec["hours"]
    s, e = day_window(D)
    out = []
    for i, h in enumerate(range(h0, h1 + 1)):
        t = init + timedelta(hours=h)
        if s <= t <= e and i < len(rec["p50"]):
            out.append((rec["p10"][i], rec["p50"][i], rec["p90"][i]))
    return out if len(out) >= 20 else None


def wn3_day(hours: list[tuple], kind: str) -> dict[str, float]:
    f = max if kind == "temp_max" else min
    return {"10": f(h[0] for h in hours), "50": f(h[1] for h in hours), "90": f(h[2] for h in hours)}


def wn3_vote(hours: list[tuple], kind: str, op: str, thr: float) -> float:
    """JC-82's hourly chance (sigma from p10-p90, floored) applied to the day's hours: the day's
    max/min over hours of the hourly chance, in the direction the event needs (prereg 2)."""
    k = config.load("wn3")["kville"]
    below = []
    for a, b, c in hours:
        sig = max((c - a) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
        below.append(NormalDist().cdf((thr - b) / sig))
    if op in ("<", "<="):
        return max(below) if kind == "temp_min" else min(below)       # any hour below / every hour below
    above = [1 - x for x in below]
    return max(above) if kind == "temp_max" else min(above)


def p_nbm(entry: dict | None, op: str, thr: float) -> float | None:
    if not entry:
        return None
    F = baseline.cdf_from_percentiles(entry["pcts"], thr)
    if F is None:
        return None
    return min(max(F if op in ("<", "<=") else 1 - F, 0.0), 1.0)


def brier(p: float, o: bool) -> float:
    return (p - (1.0 if o else 0.0)) ** 2


def pinball(qs: dict[str, float], y: float) -> float:
    """Mean quantile score over the levels, x2 (the CRPS estimate restricted to those levels)."""
    s = 0.0
    for k, q in qs.items():
        tau = int(k) / 100
        s += (tau - (1.0 if y < q else 0.0)) * (y - q)
    return 2 * s / len(qs)


# ---- the frame ---------------------------------------------------------------------------------

def frame(root: Path | None = None, c: dict | None = None) -> list[dict]:
    c = c or _yr()
    root = root or config.ROOT
    obs = root / c["obs"]["dir"]
    mem = {(r["source"], r["issue_day"]): r for r in _load(root / c["members"]["dir"], "yrpull_members.v1")}
    nbm = {r["issue_day"]: r for r in _load(root / c["nbm_dir"], "yrpull_nbm.v1")}
    wn3 = {(r["station"], r["issue_day"]): r for r in _load(root / c["pull"]["wn3_dir"], "yrpull_wn3.v1")}
    rows = []
    for st in c["stations"]:
        a, cl = asos(st, obs), cli(st, obs)
        line_cache: dict = {}
        for d in yrframe.days(thin=c["pull"]["thin"], cfg=c):
            di = d.isoformat()
            for lead in c["leads_days"]:
                D = d + timedelta(days=int(lead))
                s, e = day_window(D)
                paths = []
                for src in c["members"]["sources"]:
                    if (src, di) in mem:
                        paths += member_paths(mem[(src, di)], st)
                hrs = wn3_hours(wn3.get((st, di)), D)
                for kind in c["kinds"]:
                    y, ysrc = truth(cl, a, D, kind)
                    key = (kind, D.month, D.day)
                    if key not in line_cache:
                        line_cache[key] = lines(a, D, kind, c)
                    ln = line_cache[key]
                    ne = nbm_entry(nbm.get(di), st, D, kind)
                    vals = {}
                    for p in paths:
                        ev = events.Event("x", kind, "<", 0.0, s, e, 0, 0, st)
                        v = events.member_value(p, ev)
                        if v is not None:
                            vals.setdefault(p.source, {})[p.member] = round(v, 3)
                    rows.append({"station": st, "issue_day": di, "lead": int(lead), "day": D.isoformat(), "kind": kind,
                                 "season": yrframe.season(D, c), "not_independent": yrframe.not_independent(st, D, c),
                                 "truth": y, "truth_src": ysrc, "lines": ln,
                                 "members": vals, "ecmwf_init": (mem.get(("ecmwf", di)) or {}).get("init"),
                                 "nbm": ne["pcts"] if ne else None, "nbm_window": [ne["start_utc"], ne["end_utc"]] if ne else None,
                                 "wn3_hours": hrs})
    return rows


def member_chance(vals: dict[str, dict[str, float]], op: str, thr: float, wn3: float | None = None) -> float | None:
    """p_raw exactly as live: one vote per centre, ECMWF family (with WN3) capped at half."""
    cfg = _ev_cfg()
    rs = []
    for src, mv in vals.items():
        ev = events.Event("x", "temp_max", op, thr, datetime.min, datetime.min, 0, 0, "")
        rs += [{"centre": cfg["centres"][src], "hit": ev.hit(v)} for v in mv.values()]
    r = baseline.p_raw(rs, cfg, {"wn3": wn3} if wn3 is not None else None)
    return None if r is None else r["p"]


def events_of(row: dict) -> list[tuple[str, str, float]]:
    lo, hi = row["lines"]
    return [("cold", "<", lo), ("warm", ">", hi)]


def t1_items(rows: list[dict]) -> list[dict]:
    """One item per row and line with G, GW, NBM and WN3 CRPS, on common days only."""
    out = []
    for r in rows:
        if r["truth"] is None or not r["lines"] or not r["members"] or not r["nbm"] or not r["wn3_hours"]:
            continue
        y = r["truth"]
        wq = wn3_day(r["wn3_hours"], r["kind"])
        nq = {k: r["nbm"][k] for k in ("10", "50", "90")}
        for name, op, thr in events_of(r):
            pn = p_nbm({"pcts": r["nbm"]}, op, thr)
            m = member_chance(r["members"], op, thr)
            v = wn3_vote(r["wn3_hours"], r["kind"], op, thr)
            mw = member_chance(r["members"], op, thr, v)
            if pn is None or m is None:
                continue
            o = (y < thr) if op == "<" else (y > thr)
            g, gw = 0.5 * m + 0.5 * pn, 0.5 * mw + 0.5 * pn
            out.append({k: r[k] for k in ("station", "issue_day", "lead", "day", "kind", "season", "not_independent")}
                       | {"line": name, "o": o, "G": g, "GW": gw, "bs_G": brier(g, o), "bs_GW": brier(gw, o),
                          "crps_wn3": pinball(wq, y), "crps_nbm": pinball(nq, y), "gefs_only": "ecmwf" not in r["members"]})
    return out


def week(d: str) -> str:
    x = date.fromisoformat(d)
    m = x - timedelta(days=x.weekday())
    return m.isoformat()


def boot_gain(items: list[dict], a: str, b: str, c: dict) -> dict:
    """Brier gain of b over a, summed over cells (kind, line, lead): the point and the 90% range
    from whole-local-week resamples (prereg 3)."""
    bc = c["bootstrap"]
    cells = sorted({(i["kind"], i["line"], i["lead"]) for i in items})
    weeks = sorted({week(i["day"]) for i in items})
    if not items or not weeks:
        return {"point": None, "lo": None, "hi": None, "n_items": 0, "n_weeks": 0}
    wi = {w: k for k, w in enumerate(weeks)}
    ci = {cl: k for k, cl in enumerate(cells)}
    S = np.zeros((len(weeks), len(cells)))
    N = np.zeros((len(weeks), len(cells)))
    for i in items:
        k, j = wi[week(i["day"])], ci[(i["kind"], i["line"], i["lead"])]
        S[k, j] += i[f"bs_{a}"] - i[f"bs_{b}"]
        N[k, j] += 1

    def stat(cnt):
        s, n = cnt @ S, cnt @ N
        return float(np.sum(np.where(n > 0, s / np.maximum(n, 1), 0.0)))

    rng = np.random.default_rng(int(bc["seed"]))
    ones = np.ones(len(weeks))
    draws = np.array([stat(np.bincount(rng.integers(0, len(weeks), len(weeks)), minlength=len(weeks)))
                      for _ in range(int(bc["resamples"]))])
    q = (1 - float(bc["range"])) / 2
    return {"point": round(stat(ones), 6), "lo": round(float(np.quantile(draws, q)), 6),
            "hi": round(float(np.quantile(draws, 1 - q)), 6), "n_items": len(items), "n_weeks": len(weeks)}


def summary(items: list[dict], keys: tuple[str, ...]) -> list[dict]:
    groups: dict = {}
    for i in items:
        groups.setdefault(tuple(i[k] for k in keys), []).append(i)
    out = []
    for g, its in sorted(groups.items()):
        n = len(its)
        out.append(dict(zip(keys, g)) | {
            "n": n, "days": len({i["day"] for i in its}), "weeks": len({week(i["day"]) for i in its}),
            "brier_G": round(sum(i["bs_G"] for i in its) / n, 5), "brier_GW": round(sum(i["bs_GW"] for i in its) / n, 5),
            "crps_wn3_k": round(sum(i["crps_wn3"] for i in its) / n, 4),
            "crps_nbm_k": round(sum(i["crps_nbm"] for i in its) / n, 4),
            "base_rate": round(sum(i["o"] for i in its) / n, 4)})
    return out


def t1(rows: list[dict], c: dict | None = None) -> dict:
    c = c or _yr()
    items = t1_items(rows)
    kbos = [i for i in items if i["station"] == "KBOS"]
    gain = boot_gain(kbos, "G", "GW", c)
    crps = {"wn3_k": round(float(np.mean([i["crps_wn3"] for i in kbos])), 4) if kbos else None,
            "nbm_k": round(float(np.mean([i["crps_nbm"] for i in kbos])), 4) if kbos else None}
    passes = bool(gain["lo"] is not None and gain["lo"] > 0 and crps["wn3_k"] is not None
                  and crps["wn3_k"] <= crps["nbm_k"])
    fresh = [i for i in items if i["station"] == "KRDU" and not i["not_independent"]]
    seen = [i for i in items if i["station"] == "KRDU" and i["not_independent"]]
    return {"test": "T1 KBOS WeatherNext check (ops/prereg/4.4a-yearround.md section 3)",
            "decision": {"gw_enters_kbos": passes, "brier_gain_GW_over_G": gain, "crps_p10_p90": crps,
                         "rule": "enter if the 90% week-block range of the summed Brier gain is above zero and "
                                 "WN3's quantile CRPS is no more than NBM's"},
            "kbos_by": {"kind_lead": summary(kbos, ("kind", "lead")), "season": summary(kbos, ("season",)),
                        "kind_line": summary(kbos, ("kind", "line"))},
            "reported_never_decides": {
                "krdu_fresh_16mar_30nov": {"gain": boot_gain(fresh, "G", "GW", c), "by": summary(fresh, ("kind", "lead"))},
                "krdu_not_independent_1dec_15mar": {"gain": boot_gain(seen, "G", "GW", c), "by": summary(seen, ("kind", "lead"))}},
            "sample": {"kbos_days": len({i["day"] for i in kbos}), "kbos_items": len(kbos),
                       "kbos_gefs_only_items": sum(i["gefs_only"] for i in kbos),
                       "by_station_kind_season": summary(items, ("station", "kind", "season"))}}



# ---- T2: the fitted blend F (prereg section 4) ---------------------------------------------------

Z90 = 2.563                       # (p90 - p10) / Z90 = SD of a Gaussian
SQPI = 1 / np.sqrt(np.pi)
SEASONS = ["DJF", "MAM", "JJA", "SON"]
_erf = np.frompyfunc(__import__("math").erf, 1, 1)


def Phi(z):
    return 0.5 * (1 + np.asarray(_erf(np.asarray(z, dtype=float) / np.sqrt(2)), dtype=float))


def phi(z):
    return np.exp(-0.5 * np.asarray(z, dtype=float) ** 2) / np.sqrt(2 * np.pi)


def predictors(r: dict) -> dict | None:
    """mbar (centre-weighted members mean: one vote per centre), n50, w50 and their spreads."""
    if not r["members"] or not r["nbm"] or not r["wn3_hours"]:
        return None
    cents = [np.array(list(v.values())) for v in r["members"].values() if v]
    w = 1 / len(cents)
    mbar = sum(w * c.mean() for c in cents)
    msd = np.sqrt(sum(w * (c.var() + (c.mean() - mbar) ** 2) for c in cents))
    wq = wn3_day(r["wn3_hours"], r["kind"])
    nsd = (r["nbm"]["90"] - r["nbm"]["10"]) / Z90
    wsd = (wq["90"] - wq["10"]) / Z90
    s = float(np.sqrt((msd ** 2 + nsd ** 2 + wsd ** 2) / 3))
    return {"m": float(mbar), "n": float(r["nbm"]["50"]), "w": float(wq["50"]), "s": max(s, 1e-3),
            "msd": float(msd), "nsd": float(nsd), "wsd": float(wsd)}


def _design(rows: list[dict]):
    X = np.array([[r["x"]["m"], r["x"]["n"], r["x"]["w"]] for r in rows])
    S = np.array([[1.0 if r["season"] == k else 0.0 for k in SEASONS] for r in rows])
    ls = np.log(np.array([r["x"]["s"] for r in rows]))
    l2 = np.array([1.0 if r["lead"] == 2 else 0.0 for r in rows])
    y = np.array([r["truth"] for r in rows])
    return X, S, ls, l2, y


def emos_musig(th: np.ndarray, X, S, ls, l2, floor: float):
    a, b, (c, d, e) = th[:4], th[4:7], th[7:10]
    mu = S @ a + X @ b
    eta = c + d * ls + e * l2
    sig = np.exp(eta)
    return mu, np.maximum(sig, floor), sig > floor, sig


def emos_obj(th: np.ndarray, data, pri: dict, floor: float, no_members: bool = False):
    """CRPS sum plus the prior penalties (prereg 4), and its gradient."""
    X, S, ls, l2, y = data
    mu, sig, free, raw = emos_musig(th, X, S, ls, l2, floor)
    z = (y - mu) / sig
    P, f = Phi(z), phi(z)
    crps = sig * (z * (2 * P - 1) + 2 * f - SQPI)
    dmu = -(2 * P - 1)
    dsig = 2 * f - SQPI
    deta = dsig * raw * free
    g = np.concatenate([S.T @ dmu, X.T @ dmu, [deta.sum(), (deta * ls).sum(), (deta * l2).sum()]])
    a, b, (c, d, e) = th[:4], th[4:7], th[7:10]
    bm, bs = pri["b"]["mean"], pri["b"]["sd"]
    val = crps.sum() + ((b - bm) ** 2).sum() / (2 * bs ** 2) + (b.sum() - 1) ** 2 / pri["b_sum_sd"] ** 2 \
        + ((a - pri["a_season"]["mean"]) ** 2).sum() / (2 * pri["a_season"]["sd"] ** 2) \
        + (c - pri["c"]["mean"]) ** 2 / (2 * pri["c"]["sd"] ** 2) + (d - pri["d"]["mean"]) ** 2 / (2 * pri["d"]["sd"] ** 2) \
        + (e - pri["e"]["mean"]) ** 2 / (2 * pri["e"]["sd"] ** 2)
    g[4:7] += (b - bm) / bs ** 2 + 2 * (b.sum() - 1) / pri["b_sum_sd"] ** 2
    g[:4] += (a - pri["a_season"]["mean"]) / pri["a_season"]["sd"] ** 2
    g[7] += (c - pri["c"]["mean"]) / pri["c"]["sd"] ** 2
    g[8] += (d - pri["d"]["mean"]) / pri["d"]["sd"] ** 2
    g[9] += (e - pri["e"]["mean"]) / pri["e"]["sd"] ** 2
    if no_members:
        g[4] = 0.0
    return float(val), g


def emos_fit(rows: list[dict], c: dict, no_members: bool = False, iters: int = 200) -> dict:
    """Damped Newton on the penalised CRPS (Hessian by differences of the exact gradient)."""
    pri, floor = c["fit"]["priors"], float(c["fit"]["sigma_floor_k"])
    data = _design(rows)
    b0 = 0.0 if no_members else 1 / 3
    th = np.array([0, 0, 0, 0, b0, (1 - b0) / 2 if no_members else 1 / 3, (1 - b0) / 2 if no_members else 1 / 3,
                   0, 1, 0], dtype=float)
    f, g = emos_obj(th, data, pri, floor, no_members)
    for it in range(iters):
        H = np.zeros((10, 10))
        for k in range(10):
            h = 1e-5 * max(1.0, abs(th[k]))
            tp = th.copy()
            tp[k] += h
            H[:, k] = (emos_obj(tp, data, pri, floor, no_members)[1] - g) / h
        H = (H + H.T) / 2 + 1e-8 * np.eye(10)
        if no_members:
            H[4, :] = H[:, 4] = 0.0
            H[4, 4] = 1.0
        try:
            step = -np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            step = -g
        if g @ step >= 0:
            step = -g / max(1.0, np.abs(g).max())
        t = 1.0
        while t > 1e-10:
            fn, gn = emos_obj(th + t * step, data, pri, floor, no_members)
            if fn <= f + 1e-4 * t * (g @ step):
                break
            t /= 2
        th, done = th + t * step, abs(f - fn) < 1e-9 * max(1.0, abs(f))
        f, g = fn, gn
        if done and np.abs(g).max() < 1e-4 * max(1.0, abs(f)):
            break
    return {"a_season": dict(zip(SEASONS, [round(float(x), 4) for x in th[:4]])),
            "b": {"members": round(float(th[4]), 4), "nbm": round(float(th[5]), 4), "wn3": round(float(th[6]), 4)},
            "c": round(float(th[7]), 4), "d": round(float(th[8]), 4), "e": round(float(th[9]), 4),
            "theta": [float(x) for x in th], "objective": round(f, 4), "iterations": it + 1, "n": len(rows),
            "mean_input_k": round(float(data[0].mean()), 3),
            "max_abs_grad": float(np.abs(g).max())}


def emos_predict(fit: dict, rows: list[dict], c: dict):
    X, S, ls, l2, _ = _design(rows) if rows and rows[0].get("truth") is not None else _design(
        [r | {"truth": 0.0} for r in rows])
    mu, sig, _, _ = emos_musig(np.array(fit["theta"]), X, S, ls, l2, float(c["fit"]["sigma_floor_k"]))
    return mu, sig


def effective_offsets(fit: dict) -> dict[str, float]:
    """What each season's correction really is on kelvin inputs"""
    bs = sum(fit["b"].values())
    return {k: round(a + (bs - 1) * float(fit["mean_input_k"]), 3) for k, a in fit["a_season"].items()}


def sane(fit: dict, c: dict) -> bool:
    sc = c["sanity"]
    bs = sum(fit["b"].values())
    ok = all(abs(v) <= float(sc["max_abs_a_k"]) for v in fit["a_season"].values()) and sc["b_sum"][0] <= bs <= sc["b_sum"][1]
    if "effective_offset_max_k" in sc:
        lo, hi = sc["b_sum_tight"]
        ok = ok and lo <= bs <= hi and all(abs(v) <= float(sc["effective_offset_max_k"])
                                           for v in effective_offsets(fit).values())
    return ok


def c_live(r: dict, op: str, thr: float) -> float | None:
    """C"""
    pn = p_nbm({"pcts": r["nbm"]}, op, thr)
    vote = None
    if r["station"] == "KRDU" and r["kind"] == "temp_min" and r["not_independent"]:
        vote = wn3_vote(r["wn3_hours"], r["kind"], op, thr)
    m = member_chance(r["members"], op, thr, vote)
    return None if pn is None or m is None else 0.5 * m + 0.5 * pn


def t2(rows: list[dict], c: dict | None = None) -> dict:
    c = c or _yr()
    usable = []
    for r in rows:
        x = predictors(r) if r["truth"] is not None and r["lines"] else None
        if x is not None:
            usable.append(r | {"x": x, "year": int(r["day"][:4])})
    out = {"test": "T2 year-round calibration (ops/prereg/4.4a-yearround.md section 4)", "by": {}}
    for st in c["stations"]:
        for kind in c["kinds"]:
            rs = [r for r in usable if r["station"] == st and r["kind"] == kind]
            fits, fits_nm, items, items_nm = [], [], [], []
            for fold in yrframe.folds(c):
                train = [r for r in rs if r["year"] == fold["fit"] and not r["not_independent"]]
                test = [r for r in rs if r["year"] == fold["score"]]
                f = emos_fit(train, c)
                fnm = emos_fit(train, c, no_members=True)
                fits.append(f | {"fold": fold, "sane": sane(f, c)})
                fits_nm.append(fnm | {"fold": fold})
                for fit, sink in ((f, items), (fnm, items_nm)):
                    mu, sig = emos_predict(fit, test, c)
                    for r, m_, s_ in zip(test, mu, sig):
                        for name, op, thr in events_of(r):
                            pc = c_live(r, op, thr)
                            if pc is None:
                                continue
                            pf = float(Phi((thr - m_) / s_)) if op == "<" else 1 - float(Phi((thr - m_) / s_))
                            o = (r["truth"] < thr) if op == "<" else (r["truth"] > thr)
                            z = (r["truth"] - m_) / s_
                            sink.append({k: r[k] for k in ("station", "day", "lead", "kind", "season", "not_independent")}
                                        | {"line": name, "o": o, "C": pc, "F": pf, "bs_C": brier(pc, o), "bs_F": brier(pf, o),
                                           "crps_F": float(s_ * (z * (2 * Phi(z) - 1) + 2 * phi(z) - SQPI)),
                                           "pin_F": pinball({k: float(m_ + s_ * NormalDist().inv_cdf(int(k) / 100))
                                                             for k in ("10", "50", "90")}, r["truth"]),
                                           "pin_nbm": pinball({k: r["nbm"][k] for k in ("10", "50", "90")}, r["truth"]),
                                           "pin_wn3": pinball(wn3_day(r["wn3_hours"], r["kind"]), r["truth"])})
            dec = [i for i in items if not i["not_independent"]]
            gain = boot_gain(dec, "C", "F", c)
            seasons = {}
            for se in SEASONS:
                its = [i for i in dec if i["season"] == se]
                if its:
                    bc, bf = np.mean([i["bs_C"] for i in its]), np.mean([i["bs_F"] for i in its])
                    seasons[se] = {"brier_C": round(float(bc), 5), "brier_F": round(float(bf), 5), "n": len(its),
                                   "guard_ok": bool(bf <= bc)}
            all_sane = all(f["sane"] for f in fits)
            ships = gain["lo"] is not None and gain["lo"] > 0 and all_sane
            out["by"][f"{st} {kind}"] = {
                "ships": bool(ships), "ship_seasons": [k for k, v in seasons.items() if v["guard_ok"]] if ships else [],
                "brier_gain_F_over_C": gain, "seasons": seasons, "sanity_ok": all_sane,
                "fits": [{k: v for k, v in f.items() if k != "theta"} for f in fits],
                "reported_never_decides": {
                    "F_without_members_gain_over_C": boot_gain([i for i in items_nm if not i["not_independent"]], "C", "F", c),
                    "fits_without_members": [{k: v for k, v in f.items() if k != "theta"} for f in fits_nm],
                    "pinball_p10_p90_K": {k: round(float(np.mean([i[k] for i in dec])), 4) if dec else None
                                          for k in ("pin_F", "pin_nbm", "pin_wn3")},
                    "crps_F_K": round(float(np.mean([i["crps_F"] for i in dec])), 4) if dec else None,
                    "reliability_by_season": reliability(dec),
                    "not_independent": boot_gain([i for i in items if i["not_independent"]], "C", "F", c)}}
    return out


def reliability(items: list[dict], bins=(0, 0.1, 0.3, 0.5, 0.7, 0.9, 1.0001)) -> dict:
    out = {}
    for se in SEASONS:
        its = [i for i in items if i["season"] == se]
        rows = []
        for lo, hi in zip(bins[:-1], bins[1:]):
            b = [i for i in its if lo <= i["F"] < hi]
            if b:
                rows.append({"bin": [lo, round(min(hi, 1.0), 2)], "n": len(b), "mean_F": round(float(np.mean([i["F"] for i in b])), 3),
                             "observed": round(float(np.mean([i["o"] for i in b])), 3)})
        out[se] = rows
    return out


def _complement(win: list) -> list:
    """The season outside a wrapping [[m0, d0], [m1, d1]] window: the day after its end to the day before its start."""
    (m0, d0), (m1, d1) = win
    a, b = date(2001, m1, d1) + timedelta(days=1), date(2001, m0, d0) - timedelta(days=1)
    return [[a.month, a.day], [b.month, b.day]]


def ship(rows: list[dict], t2res: dict, c: dict | None = None) -> dict:
    """The live parameters: for each station and kind that T2 shipped, F refitted on every decision
    day of both years (same priors; JC-161), with the seasons that passed."""
    c = c or _yr()
    out = {}
    for key, v in t2res["by"].items():
        if not v["ships"] or not v["ship_seasons"]:
            continue
        st, kind = key.split()
        rs = []
        for r in rows:
            if r["station"] == st and r["kind"] == kind and r["truth"] is not None and not r["not_independent"]:
                x = predictors(r)
                if x is not None:
                    rs.append(r | {"x": x})
        f = emos_fit(rs, c)
        if not sane(f, c):
            continue
        ni = (c.get("not_independent") or {}).get(st)
        out[key] = {"station": st, "kind": kind, "seasons": v["ship_seasons"], "n": f["n"],
                    "mean_input_k": f["mean_input_k"], "effective_offset_k": effective_offsets(f),
                    "a_season": f["a_season"], "b": f["b"], "c": f["c"], "d": f["d"], "e": f["e"],
                    "valid_season": _complement(ni) if ni else "any",
                    "show_outside_valid": bool(ni)}
    return out

def main(argv: list[str] | None = None) -> int:
    """python -m bb.yrscore t1: score T1 once and write reports/yearround_t1.json (never overwritten)."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="bb.yrscore")
    ap.add_argument("test", choices=["t1", "t2", "coverage", "ship"])
    a = ap.parse_args(argv)
    rows = frame()
    if a.test == "coverage":                     # input counts only: no truth, no score
        keys = ("truth", "lines", "members", "nbm", "wn3_hours")
        out = {}
        for r in rows:
            k = f"{r['station']} {r['kind']} lead{r['lead']}"
            o = out.setdefault(k, {"rows": 0, **{x: 0 for x in keys}, "all": 0})
            o["rows"] += 1
            for x in keys:
                o[x] += bool(r[x])
            o["all"] += all(bool(r[x]) for x in keys)
        print(json.dumps(out, indent=1))
        return 0
    if a.test == "ship":                         # writes config/yearround_fit.json from T2's verdict
        res = ship(rows, json.loads((config.ROOT / "reports" / "yearround_t2.json").read_text()))
        (config.ROOT / "config" / "yearround_fit.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
        print(json.dumps(res, indent=1))
        return 0
    path = config.ROOT / "reports" / f"yearround_{a.test}.json"
    if path.exists():
        print(f"bb.yrscore: {path.name} exists; results are written once (prereg section 6)", file=sys.stderr)
        return 2
    res = t1(rows) if a.test == "t1" else t2(rows)
    path.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    print(json.dumps(res["decision"] if a.test == "t1" else
                     {k: {"ships": v["ships"], "seasons": v["ship_seasons"], "gain": v["brier_gain_F_over_C"],
                          "sane": v["sanity_ok"]} for k, v in res["by"].items()}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
