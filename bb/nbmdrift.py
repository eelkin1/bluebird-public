"""NBM moved to v5 after the backtest winters (the qmd threshold was relabelled 273.15 K, JC-22). The K-ville
night-1 model was fitted on v4-era NBM. This check asks: on live v5 runs this December, do the NBM inputs
behave the way they did in the backtest?"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import backtest, btfit, btnbm, config  # noqa: E402

OUT = Path("data/nbmdrift")
RAW = OUT / "nbm_2026-12.csv"
OBS = OUT / "krdu_2026-12.json"
REPORT = Path("reports/nbm_v5_drift.json")
ISS = "16:22"


def _cfg() -> dict:
    c = json.loads(json.dumps(btnbm._cfg()))
    c["nbm"]["issuances"] = [ISS]
    return c


def _nights(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def fetch(first: date, last: date, root: Path = Path(".")) -> dict:   # pragma: no cover - network
    from bb import grib, obs
    c = _cfg()
    rows, lows = [], {}
    tz = config.load("climo")["night"]["tz"]
    for n in _nights(first, last):
        rows += btnbm.night_rows(n, c)
        a = backtest.checkpoint_utc(n, "18:00", tz)
        s = backtest.checkpoints(n)["s"]
        got = obs.asos("krdu", a, s + timedelta(minutes=1), grib.http_get)["rows"]
        vals = [r["t2m_k"] for r in got if r.get("t2m_k") is not None]
        lows[n.isoformat()] = {"min_s_k": min(vals) if vals else None, "reports": len(vals)}
        print(f"{n}: {len([r for r in rows if r['night'] == n.isoformat()])} NBM values, low {lows[n.isoformat()]}",
              flush=True)
    (root / OUT).mkdir(parents=True, exist_ok=True)
    (root / RAW).write_text(btnbm.to_csv(rows))
    (root / OBS).write_text(json.dumps(lows, indent=1, sort_keys=True) + "\n")
    return {"nights": len(lows), "rows": len(rows)}


def brier(p, y) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2))


def report(root: Path = Path(".")) -> dict:
    w32 = float(config.load("kville")["threshold"]["w32"])
    lines = backtest.lines_k()
    lows = json.loads((root / OBS).read_text())
    raw = list(csv.DictReader(open(root / RAW)))
    for r in raw:
        if r["field"] != "gap":
            r["value"] = float(r["value"])
    feats = {r["night"]: r for r in btnbm.features([r for r in raw if r["field"] != "gap"]) if r["point"] == "krdu"
             and r["issuance"] == ISS}
    new = []
    for night, o in sorted(lows.items()):
        f = feats.get(night)
        if not f or o["min_s_k"] is None or f.get("core_pmax_s") is None or f.get("qmd_tmin_prob_lt273") is None:
            continue
        clip = tuple(btfit._cfg()["fit"]["logit_clip"])
        new.append({"night": night, "y_s": backtest.label(o["min_s_k"], w32, lines),
                    "bias_k": round(f["core_minmean_s_k"] - o["min_s_k"], 2),
                    "x_core_s": btfit.L(f["core_pmax_s"], clip), "x_qmd": btfit.L(f["qmd_tmin_prob_lt273"], clip),
                    "raw_core": f["core_pmax_s"], "raw_qmd": f["qmd_tmin_prob_lt273"]})
    first, last = date.fromisoformat(new[0]["night"]), date.fromisoformat(new[-1]["night"])

    # the backtest: every winter's 4:22 pm rows (v4-era NBM)
    hist = [r for r in btfit.table() if r["issuance"] == ISS and r["y_s"] is not None
            and r["x_core_s"] is not None and r["x_qmd"] is not None]
    nbm_hist = {r["night"]: r for r in csv.DictReader(open(config.ROOT / "data/backtest/features_nbm.csv"))
                if r["point"] == "krdu" and r["issuance"] == ISS} if (config.ROOT / "data/backtest/features_nbm.csv").exists() else {}
    dec = hist
    hb = []
    for r in dec:
        f = nbm_hist.get(r["night"])
        if f and f.get("core_minmean_s_k") not in (None, "") and r["krdu_min_s_k"] is not None:
            hb.append(float(f["core_minmean_s_k"]) - r["krdu_min_s_k"])
    nb = [r["bias_k"] for r in new]

    names = ["core", "qmd"]
    X = lambda rows: np.array([[r["x_core_s"], r["x_qmd"]] for r in rows], float)
    m = btfit.Model().fit(X(hist), np.array([r["y_s"] for r in hist]))
    p_new = m.predict(X(new))
    b_new = brier(p_new, [r["y_s"] for r in new])
    lowo = btfit.lowo(hist, names, "s")                       # backtest nights scored out of sample
    dec_p = [(lowo[r["night"]], r["y_s"]) for r in dec if r["night"] in lowo]
    rng = random.Random(20261220)
    blocks = []
    for _ in range(2000):
        s = [dec_p[rng.randrange(len(dec_p))] for _ in range(len(new))]
        blocks.append(brier([a for a, _ in s], [b for _, b in s]))
    p90 = float(np.percentile(blocks, 90))

    bins = []
    for lo, hi in ((0, .1), (.1, .3), (.3, .6), (.6, 1.01)):
        sel = [(p, r["y_s"]) for p, r in zip(p_new, new) if lo <= p < hi]
        if sel:
            bins.append({"bin": f"{int(lo * 100)}-{min(int(hi * 100), 100)}%", "nights": len(sel),
                         "forecast": round(float(np.mean([a for a, _ in sel])), 3),
                         "observed": round(float(np.mean([b for _, b in sel])), 3)})
    se = float(np.sqrt(np.var(nb, ddof=1) / len(nb) + np.var(hb, ddof=1) / len(hb)))
    shift = float(np.mean(nb) - np.mean(hb))
    bias_drift = abs(shift) > 1.0 and abs(shift) > 2 * se
    brier_drift = b_new > p90
    out = {"made_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "issuance": ISS,
           "window": [first.isoformat(), last.isoformat()], "nights": len(new),
           "events": round(sum(r["y_s"] for r in new), 2),
           "bias_k": {"dec2026_mean": round(float(np.mean(nb)), 2), "dec2026_sd": round(float(np.std(nb, ddof=1)), 2),
                      "backtest_mean": round(float(np.mean(hb)), 2), "backtest_sd": round(float(np.std(hb, ddof=1)), 2),
                      "backtest_nights": len(hb), "shift": round(shift, 2), "se": round(se, 2)},
           "brier_nbm_terms": {"dec2026": round(b_new, 4), "backtest_lowo": round(brier(*zip(*dec_p)), 4),
                               "backtest_p90_block": round(p90, 4)},
           "bins": bins, "per_night": [{**{k: r[k] for k in ("night", "y_s", "bias_k", "raw_core", "raw_qmd")},
                                        "p": round(float(p), 3)} for r, p in zip(new, p_new)],
           "drift": {"bias": bias_drift, "brier": brier_drift},
           "verdict": "clear drift: goes to Owner as a class A call" if (bias_drift or brier_drift)
           else "no clear drift: recorded; re-check with January's nights"}
    (root / REPORT).write_text(json.dumps(out, indent=1) + "\n")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.nbmdrift")
    ap.add_argument("cmd", choices=["fetch", "report"])
    ap.add_argument("--first", default="2026-12-01")
    ap.add_argument("--last", default="2026-12-19")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        print(json.dumps(fetch(date.fromisoformat(a.first), date.fromisoformat(a.last))))
    else:
        r = report()
        print(json.dumps({k: r[k] for k in ("nights", "events", "bias_k", "brier_nbm_terms", "bins", "verdict")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
