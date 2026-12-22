"""Test of the National Blend's thunder chance against station reports (step 4 W1; ops/prereg/w1-thunder.md).

    python -m bb.thunderbt pull --year 2025       data/thunder/nbm_<year>.csv   (resumable)
    python -m bb.thunderbt truth --year 2025      data/thunder/truth_<year>.csv
    python -m bb.thunderbt score                  reports/thunder.json, printed

One row per run, window and station. Probabilities 0-1, times UTC. Build-side only: no live run imports this.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import re
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config, grib, net  # noqa: E402

OUT = config.ROOT / "data/thunder"
FIELDS = ["init_utc", "end_h", "station", "p"]
WX = re.compile(r"^pres_wx_(MW|AU|AW)\d$")
PAST_HOUR = re.compile(r"TS:9[1-4]$")     # manual (MW) codes: thunder in the past hour, not now


def cfg() -> dict:
    return config.load("thunder")


def core_url(cycle: datetime, fhour: int) -> str:
    m = config.load("models")
    return f"{m['nbm']['bucket']}/" + m["nbm_core_path"].format(ymd=f"{cycle:%Y%m%d}", hh=f"{cycle:%H}", fff=f"{fhour:03d}")


def days(year: int) -> list[date]:
    s = cfg()["study"]
    a, b = date(year, *s["from"]), date(year, *s["to"])
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


# ---- forecasts ---------------------------------------------------------------------------------

def one_run(day: date) -> list[dict]:
    c, s = cfg()["nbm"], cfg()["study"]
    ses = net.Session(run_id=f"thunder{day:%Y%m%d}")

    def get(u, r, timeout=None):
        return ses.get(u, r, cache=False)
    cyc = datetime(day.year, day.month, day.day, int(s["cycle_h"]), tzinfo=timezone.utc)
    out = []
    for f in s["ends_h"]:
        want = f"{f - 6}-{f} hour acc fcst"
        try:
            idx = grib.parse_idx(get(core_url(cyc, f) + ".idx", None).decode())
            e = next((x for x in idx if x.var == c["var"] and x.forecast == want and x.extra.startswith(c["extra"])), None)
            msg = grib.fetch_one((core_url(cyc, f), e), getter=get) if e else None
        except OSError:
            msg = None
        for st, g in s["stations"].items():
            p = None if msg is None else round(grib.point_value(msg, g["lat"], g["lon"]).value / 100, 4)
            out.append({"init_utc": f"{cyc:%Y-%m-%dT%H:%M:%SZ}", "end_h": f, "station": st, "p": "" if p is None else p})
    return out


def pull(year: int, procs: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"nbm_{year}.csv"
    have = {r["init_utc"][:10] for r in csv.DictReader(path.open())} if path.is_file() else set()
    todo = [d for d in days(year) if d.isoformat() not in have]
    new = not path.is_file()
    with path.open("a", newline="") as fh, ProcessPoolExecutor(procs) as pool:
        w = csv.DictWriter(fh, FIELDS, lineterminator="\n")
        if new:
            w.writeheader()
        for i, fut in enumerate(as_completed([pool.submit(one_run, d) for d in todo]), 1):
            w.writerows(fut.result())
            fh.flush()
            if i % 40 == 0:
                print(f"{year}: {i}/{len(todo)}", flush=True)
    rows = sorted(csv.DictReader(path.open()), key=lambda r: (r["init_utc"], int(r["end_h"]), r["station"]))
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    print(f"{year}: {len(rows)} rows, {sum(r['p'] == '' for r in rows)} missing")


# ---- truth -------------------------------------------------------------------------------------

def is_thunder(row: dict) -> bool:
    for k, v in row.items():
        if v and WX.match(k) and "TS" in v and not v.startswith("VC") and "VCTS" not in v:
            if k.startswith("pres_wx_MW") and PAST_HOUR.search(v):
                continue
            return True
    return False


def reports(text: str) -> list[dict]:
    """"""
    by: dict[str, dict] = {}
    for r in csv.DictReader(io.StringIO(text), delimiter="|"):
        x = by.setdefault(r["DATE"], {"t": r["DATE"] + "Z", "ts": 0, "vc": 0})
        x["ts"] |= int(is_thunder(r))
        x["vc"] |= int("VCTS" in (r.get("REM") or "").split(" RMK")[0]
                       or any(v and "VCTS" in v for k, v in r.items() if k and WX.match(k)))
    return [by[k] for k in sorted(by)]


def truth(year: int) -> None:
    s = cfg()["study"]
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for st, g in s["stations"].items():
        text = net.Session(run_id="thundertruth").get(s["ghcnh_url"].format(year=year, id=g["ghcnh"]), cache=False, timeout=120).decode()
        reps = [r | {"d": datetime.fromisoformat(r["t"].replace("Z", "+00:00"))} for r in reports(text)]
        for d in days(year):
            for h in (18, 24):                       # windows 18-00Z and 00-06Z of the UTC day's afternoon and evening
                a = datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(hours=h)
                b = a + timedelta(hours=6)
                inn = [r for r in reps if a < r["d"] <= b]
                rows.append({"station": st, "start_utc": f"{a:%Y-%m-%dT%H:%M:%SZ}", "hours": len({r["d"].replace(minute=0) for r in inn}),
                             "ts": max((r["ts"] for r in inn), default=0), "vc": max((r["vc"] for r in inn), default=0)})
    with (OUT / f"truth_{year}.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    for st in s["stations"]:
        mine = [r for r in rows if r["station"] == st]
        print(year, st, len(mine), "windows;", sum(r["ts"] for r in mine), "with thunder;", sum(r["hours"] < s["min_report_hours"] for r in mine), "thin")


# ---- scoring -----------------------------------------------------------------------------------

def logit(p: float, lo: float = 0.005) -> float:
    p = min(max(p, lo), 1 - lo)
    return math.log(p / (1 - p))


def expit(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def fit(ps: list[float], ys: list[int], ridge: float = 0.01) -> tuple[float, float]:
    """Newton steps for logit(p') = a + b logit(p), weak ridge toward (0, 1)."""
    a, b, xs = 0.0, 1.0, [logit(p) for p in ps]
    for _ in range(50):
        q = [expit(a + b * x) for x in xs]
        ga = sum(y - m for y, m in zip(ys, q)) - ridge * a
        gb = sum((y - m) * x for y, m, x in zip(ys, q, xs)) - ridge * (b - 1)
        w = [m * (1 - m) for m in q]
        haa, hab, hbb = sum(w) + ridge, sum(v * x for v, x in zip(w, xs)), sum(v * x * x for v, x in zip(w, xs)) + ridge
        det = haa * hbb - hab * hab
        da, db = (hbb * ga - hab * gb) / det, (haa * gb - hab * ga) / det
        a, b = a + da, b + db
        if abs(da) + abs(db) < 1e-10:
            break
    return a, b


def load(year: int) -> list[dict]:
    s = cfg()["study"]
    tr = {(r["station"], r["start_utc"]): r for r in csv.DictReader((OUT / f"truth_{year}.csv").open())}
    out = []
    for r in csv.DictReader((OUT / f"nbm_{year}.csv").open()):
        init = datetime.fromisoformat(r["init_utc"].replace("Z", "+00:00"))
        a = init + timedelta(hours=int(r["end_h"]) - 6)
        t = tr.get((r["station"], f"{a:%Y-%m-%dT%H:%M:%SZ}"))
        if r["p"] == "" or t is None or int(t["hours"]) < s["min_report_hours"]:
            continue
        local = a - timedelta(hours=4)
        out.append({"st": r["station"], "init": init, "end_h": int(r["end_h"]), "lead": (int(r["end_h"]) + 12) // 24 if int(r["end_h"]) % 24 == 12 else (int(r["end_h"]) + 6) // 24,
                    "win": a.hour, "week": local.date().isocalendar()[:2], "block": (local.month - 4) // 2, "p": float(r["p"]), "y": int(t["ts"]), "vc": int(t["vc"])})
    return out


def brier(ps, ys) -> float:
    return sum((p - y) ** 2 for p, y in zip(ps, ys)) / len(ys)


def gain_range(rows, pa, pb, n: int) -> tuple[float, float, float]:
    """Brier of a minus Brier of b (positive: b better), 90% range over resampled weeks."""
    by: dict = {}
    for r, a, b in zip(rows, pa, pb):
        x = by.setdefault(r["week"], [0.0, 0])
        x[0] += (a - r["y"]) ** 2 - (b - r["y"]) ** 2
        x[1] += 1
    rng, ks = random.Random(1), list(by)
    boot = []
    for _ in range(n):
        pick = [by[k] for k in rng.choices(ks, k=len(ks))]
        boot.append(sum(x[0] for x in pick) / sum(x[1] for x in pick))
    boot.sort()
    return sum(x[0] for x in by.values()) / sum(x[1] for x in by.values()), boot[int(0.05 * n)], boot[int(0.95 * n)]


def pairs(rows: list[dict]) -> list[tuple[dict, dict]]:
    k = {(r["st"], r["init"], r["end_h"]): r for r in rows}
    return [(k[(s, i, e)], k[(s, i, e + 6)]) for (s, i, e) in k if e in (12, 36) and (s, i, e + 6) in k]


def score() -> dict:
    s = cfg()["study"]
    F, S = load(s["years"]["fit"]), load(s["years"]["score"])
    a, b = fit([r["p"] for r in F], [r["y"] for r in F])
    clim: dict = {}
    for r in F:
        if r["lead"] == 1:                          # each window once
            x = clim.setdefault((r["st"], r["win"], r["block"]), [0, 0])
            x[0] += r["y"]
            x[1] += 1
    cl = [clim[(r["st"], r["win"], min(r["block"], 3))] for r in S]
    cl = [x[0] / x[1] for x in cl]
    N, R, ys = [r["p"] for r in S], [expit(a + b * logit(r["p"])) for r in S], [r["y"] for r in S]
    g = gain_range(S, N, R, int(s["boot"]))
    live, name = (R, "R") if g[1] > 0 else (N, "N")
    out: dict = {"a": a, "b": b, "n_fit": len(F), "n_score": len(S), "rate_2025": sum(r["y"] for r in F) / len(F), "rate_2026": sum(ys) / len(ys),
                 "brier": {"N": brier(N, ys), "R": brier(R, ys), "climatology": brier(cl, ys)}, "mean_p": {"N": sum(N) / len(N), "R": sum(R) / len(R)},
                 "gain_R_over_N": g, "live": name, "leads": {}, "stations": {}, "bands": [], "join": {}}
    for key, field in (("leads", "lead"), ("stations", "st")):
        for v in sorted({r[field] for r in S}):
            i = [j for j, r in enumerate(S) if r[field] == v]
            sub = lambda q: [q[j] for j in i]       # noqa: E731
            gg = gain_range([S[j] for j in i], sub(cl), sub(live), int(s["boot"]))
            storms = len({(S[j]["st"], S[j]["init"] + timedelta(hours=S[j]["end_h"])) for j in i if ys[j]})
            out[key][str(v)] = {"n": len(i), "events": sum(sub(ys)), "storms": storms, "N": brier(sub(N), sub(ys)), "R": brier(sub(R), sub(ys)),
                                "climatology": brier(sub(cl), sub(ys)), "live_gain_over_climatology": gg}
    for lo, hi in ((0, .05), (.05, .15), (.15, .3), (.3, .5), (.5, .7), (.7, 1.01)):
        row = {"band": [lo, min(hi, 1)]}
        for nm, q in (("N", N), ("R", R)):
            i = [j for j, p in enumerate(q) if lo <= p < hi]
            row[nm] = {"n": len(i), "said": sum(q[j] for j in i) / len(i) if i else None, "happened": sum(ys[j] for j in i) / len(i) if i else None,
                       "within_10mi": sum(max(S[j]["vc"], S[j]["y"]) for j in i) / len(i) if i else None}
        out["bands"].append(row)
    f = (lambda p: expit(a + b * logit(p))) if name == "R" else (lambda p: p)
    for yr, rows in (("2025", F), ("2026", S)):
        pr = pairs(rows)
        y = [max(p["y"], q["y"]) for p, q in pr]
        out["join"][yr] = {"n": len(pr), "events": sum(y), "largest": brier([max(f(p["p"]), f(q["p"])) for p, q in pr], y),
                           "independent": brier([1 - (1 - f(p["p"])) * (1 - f(q["p"])) for p, q in pr], y)}
    out["join"]["use"] = min(("largest", "independent"), key=lambda k: out["join"]["2025"][k])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.thunderbt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("pull", "truth"):
        p = sub.add_parser(c)
        p.add_argument("--year", type=int, required=True)
        p.add_argument("--procs", type=int, default=2)
    sub.add_parser("score")
    a = ap.parse_args(argv)
    if a.cmd == "pull":
        pull(a.year, a.procs)
    elif a.cmd == "truth":
        truth(a.year)
    else:
        r = score()
        (config.ROOT / "reports/thunder.json").write_text(json.dumps(r, indent=1) + "\n")
        print(json.dumps(r, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
