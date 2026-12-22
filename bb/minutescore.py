"""Tune and score the nowcast on the archive windows (step 4 V2; ops/prereg/v2-nowcast.md). Builder only.

    python -m bb.minutescore motion --dir DIR            each window's motion, once (cached beside the crops)
    python -m bb.minutescore tune   --dir DIR            training windows: spread numbers and calibration
    python -m bb.minutescore test   --dir DIR            the held-out windows, once
    python -m bb.minutescore final  --dir DIR            what ships: refitted on every window, scored one window out
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from bb import config
from bb.minute import motion as M
from bb.minute import nowcast as N
from bb.minute import radar as R
from bb.minutebt import REPO, WINDOWS, box

FIT = REPO / "config" / "minute_fit.json"
OUT = REPO / "data" / "minute"
SPOT_KM = np.array([(y, x) for y in (-40, -20, 0, 20, 40) for x in (-40, -20, 0, 20, 40)], float)
FIRST, EVERY, AHEAD = 10, 5, 70          # scans: 20 minutes in, every 10 minutes, 140 minutes of radar must follow
INF = 1e9
QS = (.02, .05, .1, .5, .9, .95, .98)      # member quantiles of the start and stop time kept per forecast


def windows(split: str | None = None) -> list[dict]:
    ws = [w for c in json.loads(WINDOWS.read_text())["cells"] for w in c["windows"]]
    return [w for w in ws if split in (None, w["split"])]


def prepare(job: tuple[dict, str]) -> str:
    """Margin pictures, truth at the spots and the motion at each issue time -> <id>.pkl."""
    w, d = job
    out = Path(d) / f"{w['id']}.pkl"
    if out.exists():
        return f"{w['id']} have"
    c = config.load("minute")
    b = box(w["region"])
    z = np.load(Path(d) / f"{w['id']}.npz")
    t0 = int(dt.datetime.fromisoformat(w["start"]).timestamp())
    slot = np.round((z["t"] - t0) / 120).astype(int)
    n = 121
    if len(set(slot.tolist())) < 0.9 * n:
        pickle.dump(None, out.open("wb"))
        return f"{w['id']} DROPPED: {len(set(slot.tolist()))} of {n} scans"
    have = {int(s): i for i, s in enumerate(slot)}
    Z, F = z["z"], z["f"]
    H, W = Z.shape[1:]
    jj = np.rint(SPOT_KM[:, 0] / b.km[0] + (H - 1) / 2).astype(int)
    ii = np.rint(SPOT_KM[:, 1] / b.km[1] + (W - 1) / 2).astype(int)
    issues = list(range(FIRST, n - AHEAD, EVERY))
    truth, fields, last = np.zeros((25, n), "f4"), {}, None
    for k in range(n):
        i = have.get(k, last)
        i = 0 if i is None else i
        last = i
        e = R.echo(Z[i].astype("f4") / 2, F[i])
        m = N.near_max(N.margin(e, F[i], c["wet"]), b.km, c["wet"]["near_km"])
        truth[:, k] = m[jj, ii]
        if k in issues:
            fields[k] = m.astype("f2")

    def pic(k: int) -> np.ndarray:
        i = have.get(k, have.get(k - 1, have.get(k + 1, 0)))
        return M.picture(R.echo(Z[i].astype("f4") / 2, F[i]))
    mos = {}
    for k in issues:
        mos[k] = M.estimate([(0, pic(k))] + [(l, pic(k - l // 2)) for l in c["motion"]["lags_min"]], b.km, c["motion"])
    pickle.dump({"w": w, "km": b.km, "truth": truth, "fields": fields, "motion": mos}, out.open("wb"))
    return f"{w['id']} ok, wet {np.mean(truth > 0):.2f}"


def rows(job: tuple[dict, str, dict, int]) -> list[dict]:
    w, d, sp, n = job
    p = pickle.load((Path(d) / f"{w['id']}.pkl").open("rb"))
    if p is None:
        return []
    c = config.load("minute")
    out = []
    for k, f in p["fields"].items():
        wet = p["truth"] > 0
        past, now = wet[:, k - c["start"]["dry_min"] // 2 + 1:k + 1], wet[:, k - 4:k + 1]
        dry, raining = ~past.any(1), (now.sum(1) >= 4) & wet[:, k]
        ahead = wet[:, k + 1:k + AHEAD + 1]
        ys, ye = N.first_start(ahead, c["start"]), N.first_stop(ahead, c["stop"])
        v = N.members(f.astype("f4"), p["km"], SPOT_KM, p["motion"][k], AHEAD + 1, N.Spread(**sp), n,
                      np.random.default_rng(k)) > 0
        ms, me = N.first_start(v[:, :, 1:], c["start"]), N.first_stop(v[:, :, 1:], c["stop"])
        for s in range(25):
            kind = "S" if dry[s] else "E" if raining[s] else None
            if kind is None:
                continue
            y, m = (ys[s], ms[s]) if kind == "S" else (ye[s], me[s])
            t = np.where(m >= 0, 2.0 * (m + 1), INF)
            in2 = np.sort(t[t <= 120])
            out.append({"id": w["id"], "cell": f"{w['region']}-{w['kind']}", "wkind": w["kind"], "k": k, "s": s, "what": kind,
                        "y": 2.0 * (y + 1) if y >= 0 else INF, "det": float(t[0]),
                        **{f"p{h}": float((t <= h).mean()) for h in (30, 60, 120)},
                        "q": [float(np.quantile(in2, a, method="nearest")) for a in QS] if len(in2) else None})
    return out


def table(ws: list[dict], d: str, sp: dict, ex, n: int = 100) -> dict[str, np.ndarray]:
    r = [x for part in ex.map(rows, [(w, d, sp, n) for w in ws]) for x in part]
    return {k: np.array([x[k] for x in r], dtype=object if k == "q" else None) for k in r[0]}


def brier(p, y) -> float:
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def cover(t: dict, lo: int = 2, hi: int = 4, what: str = "S") -> tuple[float, float, int]:
    """Real starts within 2 hours inside the range, from forecasts of 50% or more; its median width; how many."""
    m = (t["what"] == what) & (t["y"] <= 120) & (t["p120"] >= 0.5)
    q = [t["q"][i] for i in np.flatnonzero(m)]
    y = t["y"][m]
    if not len(y):
        return float("nan"), float("nan"), 0
    a, b = np.array([x[lo] for x in q]), np.array([x[hi] for x in q])
    return float(np.mean((y >= a - 1) & (y <= b + 1))), float(np.median(b - a)), len(y)


def logit(p):
    p = np.clip(p, 0.005, 0.995)
    return np.log(p / (1 - p))


def newton(X: np.ndarray, y: np.ndarray, prior: np.ndarray) -> list[float]:
    """Logistic fit with a light pull toward `prior`; a step that makes the loss worse is halved."""
    def loss(th):
        z = X @ th
        return float(np.sum(np.logaddexp(0, z) - y * z) + 0.5 * np.sum((th - prior) ** 2))
    th = prior.copy()
    for _ in range(50):
        q = 1 / (1 + np.exp(-np.clip(X @ th, -30, 30)))
        step = np.linalg.solve((X * (q * (1 - q))[:, None]).T @ X + np.eye(len(th)), X.T @ (q - y) + (th - prior))
        while loss(th - step) > loss(th) and np.abs(step).max() > 1e-7:
            step = step / 2
        th = th - step
        if np.abs(step).max() < 1e-6:
            break
    return [round(float(v), 4) for v in th]


def fit_curve(p: np.ndarray, y: np.ndarray) -> list[float]:
    """a + b logit(p), pulled toward (0, 1)."""
    return newton(np.c_[np.ones(len(p)), logit(p)], y, np.array([0.0, 1.0]))


def curve(p, ab):
    return 1 / (1 + np.exp(-(ab[0] + ab[1] * logit(p))))


GOALS = [("S", 30), ("S", 60), ("S", 120), ("E", 30), ("E", 60)]


def tune(d: str, ex) -> dict:
    ws = windows("train")
    best = None
    for a, f, g in itertools.product((12, 18, 25), (0.1, 0.25), (3.0, 5.0, 8.0)):     # 4 and 8 km/h, 1.5 dB lost in a first pass
        sp = {"speed_abs": a, "speed_frac": f, "grow_db": g}
        t = table(ws, d, sp, ex, 60)
        sc = [brier(t[f"p{h}"][t["what"] == k], t["y"][t["what"] == k] <= h) for k, h in GOALS]
        cv = cover(t)
        print(sp, " ".join(f"{x:.4f}" for x in sc), "range %.2f width %.0f n %d" % cv, flush=True)
        tot = sum(sc) + 0.05 * abs(cv[0] - 0.8)
        if best is None or tot < best[0]:
            best = (tot, sp)
    sp = best[1]
    t = table(ws, d, sp, ex, 200)
    fit = {"spread": sp, "curves": {}, "base": {}, "from": "ops/prereg/v2-nowcast.md, training windows"}
    for k, h in GOALS:
        m = t["what"] == k
        fit["curves"][f"{k}{h}"] = fit_curve(t[f"p{h}"][m], (t["y"][m] <= h).astype(float))
        fit["base"][f"{k}{h}"] = {kk: round(float((t["y"][m & (t["wkind"] == kk)] <= h).mean()), 4) for kk in ("snow", "coldrain", "warm")}
    # The stated range: the narrowest pair of member quantiles that held 80% of the training starts (and stops).
    fit["range"] = {}
    for k in ("S", "E"):
        for i, pair in enumerate(QS[:3]):
            got = cover(t, i, 6 - i, k)
            print("range", k, pair, got, flush=True)
            if got[0] >= 0.8 or i == 0:
                fit["range"][k] = [QS[i], QS[6 - i]]
    FIT.write_text(json.dumps(fit, indent=1) + "\n")
    return fit


def final(d: str, ex) -> dict:
    """The curves and ranges that ship: refitted on every window once the test was spent, scored leaving one window out."""
    fit = json.loads(FIT.read_text())
    t = table(windows(), d, fit["spread"], ex, 200)
    out = {"split": "all, one window left out at a time", "goals": {}}
    for k, h in GOALS:
        m = t["what"] == k
        p, y, w = t[f"p{h}"][m], (t["y"][m] <= h).astype(float), t["id"][m]
        q = np.zeros(len(y))
        for i in np.unique(w):
            q[w == i] = curve(p[w == i], fit_curve(p[w != i], y[w != i]))
        fit["curves"][f"{k}{h}"] = fit_curve(p, y)
        b = np.minimum((q * 10).astype(int), 9)
        out["goals"][f"{k}{h}"] = {"n": len(y), "brier": round(brier(q, y), 4), "raw": round(brier(p, y), 4),
                                   "reliability": [[round(float(q[b == j].mean()), 2), round(float(y[b == j].mean()), 2), int((b == j).sum())]
                                                   for j in range(10) if (b == j).any()]}
    for k, name in (("S", "start_range"), ("E", "stop_range")):
        for i in range(3):
            got = cover(t, i, 6 - i, k)
            out.setdefault(name, []).append([QS[i], QS[6 - i], round(got[0], 3), got[1]])
            if got[0] >= 0.8 or i == 0:
                fit["range"][k] = [QS[i], QS[6 - i]]
    fit["from"] = "all 62 windows, after the test (ops/prereg/v2-nowcast.md, part 7)"
    FIT.write_text(json.dumps(fit, indent=1) + "\n")
    return out


def report(d: str, split: str, ex, fit: dict) -> dict:
    t = table(windows(split), d, fit["spread"], ex, 100)
    ids = np.unique(t["id"])
    rng = np.random.default_rng(1)
    out = {"split": split, "windows": len(ids), "goals": {}}
    for k, h in GOALS:
        m = t["what"] == k
        y = (t["y"][m] <= h).astype(float)
        raw, det = t[f"p{h}"][m], (t["det"][m] <= h).astype(float)
        base = np.array([fit["base"][f"{k}{h}"][x] for x in t["wkind"][m]])
        ps = {"bluebird": curve(raw, fit["curves"][f"{k}{h}"]), "raw": raw, "one_track": det, "no_motion": np.zeros(len(y)), "base": base}
        b = {n: round(brier(p, y), 4) for n, p in ps.items()}
        cells = {c: [round(brier(ps[n][t["cell"][m] == c], y[t["cell"][m] == c]), 4) for n in ("bluebird", "one_track")] for c in np.unique(t["cell"][m])}
        w = t["id"][m]
        e = (ps["bluebird"] - y) ** 2 - (det - y) ** 2
        per = {i: (e[w == i].sum(), (w == i).sum()) for i in ids}
        bs = []
        for _ in range(1000):
            pick = rng.choice(ids, len(ids))
            bs.append(sum(per[i][0] for i in pick) / max(1, sum(per[i][1] for i in pick)))
        P = ps["bluebird"]
        rel = [[round(float(P[g].mean()), 2), round(float(y[g].mean()), 2), int(g.sum())]
               for lo in np.arange(0, 1, .1) if (g := (P >= lo) & (P < lo + .1 + 1e-9 * (lo > .85))).sum()]
        out["goals"][f"{k}{h}"] = {"n": int(m.sum()), "rate": round(float(y.mean()), 3), "brier": b,
                                   "minus_one_track_90": [round(float(np.quantile(bs, q)), 4) for q in (.05, .95)],
                                   "cells_won": sum(v[0] < v[1] for v in cells.values()), "cells": cells, "reliability": rel}
    for name, k in (("start_range", "S"), ("stop_range", "E")):
        i = QS.index(fit["range"][k][0])
        cv = cover(t, i, 6 - i, k)
        out[name] = {"quantiles": fit["range"][k], "inside": round(cv[0], 3), "median_width_min": cv[1], "n": cv[2],
                     "windows": len({x for x in t["id"][(t["what"] == k) & (t["y"] <= 120) & (t["p120"] >= 0.5)]})}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minutescore", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["motion", "tune", "train", "test", "final"])
    ap.add_argument("--dir", required=True)
    a = ap.parse_args(argv)
    with ProcessPoolExecutor(4) as ex:
        if a.cmd == "motion":
            for line in ex.map(prepare, [(w, a.dir) for w in windows()]):
                print(line, flush=True)
        elif a.cmd == "tune":
            print(json.dumps(tune(a.dir, ex)))
        else:
            r = final(a.dir, ex) if a.cmd == "final" else report(a.dir, a.cmd, ex, json.loads(FIT.read_text()))
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / f"score_{a.cmd}.json").write_text(json.dumps(r, indent=1) + "\n")
            print(json.dumps(r, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
