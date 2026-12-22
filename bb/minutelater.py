"""Two backtests beside the nowcast's own: the HRRR beyond an hour, and NOAA's lightning chance (step 4 V2;
ops/prereg/v2-nowcast.md, part 6). Builder only: reads NOAA's open archive.

    python -m bb.minutelater pull  --dir DIR
    python -m bb.minutelater train --dir DIR      fits, adds "wet" and "lightning" to config/minute_fit.json
    python -m bb.minutelater test  --dir DIR      once
    python -m bb.minutelater storms --dir DIR     lightning on fresh storm windows, once
    python -m bb.minutelater final --dir DIR      what ships: refitted on every window
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pickle
import random
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np

from bb import config
from bb.minute import hrrr as H
from bb.minute import lightning as L
from bb.minute import nowcast as N
from bb.minute import radar as R
from bb.minute.service import _get_range
from bb.minutebt import KINDS, REGIONS, SEED, SPLITS, box, get
from bb.minutescore import AHEAD, EVERY, FIRST, FIT, OUT, SPOT_KM, brier, curve, fit_curve, logit, newton, windows

UTC = dt.timezone.utc
ISSUES = list(range(FIRST, 121 - AHEAD, EVERY))
BANDS = ((0, 30), (30, 60), (60, 90), (90, 120))


def start(w: dict) -> dt.datetime:
    return dt.datetime.fromisoformat(w["start"])


def run_for(issue: dt.datetime, ready_min: int) -> dt.datetime:
    return (issue - dt.timedelta(minutes=ready_min)).replace(minute=0, second=0, microsecond=0)


def spots(b: R.Box) -> list[tuple[float, float]]:
    ky, kx = b.km
    return [(b.lat - y / ky * 0.01, b.lon + x / kx * 0.01) for y, x in SPOT_KM]


def model(w: dict, c: dict) -> dict:
    """{(run, minutes ahead): wet share within near_km at each of the 25 spots}."""
    import eccodes
    line = c["wet"]["rate_mm_h"]["snow" if w["kind"] == "snow" else "rain"]
    need: dict[dt.datetime, set[int]] = {}
    for k in ISSUES:
        t = start(w) + dt.timedelta(minutes=2 * k)
        run = run_for(t, c["hrrr"]["ready_min"])
        age = (t - run).total_seconds() / 60
        need.setdefault(run, set()).update(m for m in range(15, 360, 15) if 60 < m - age <= 120)
    jobs = []
    for run, mins in need.items():
        for hour in sorted({-(-m // 60) for m in mins}):
            try:
                rg = H.ranges(get(H.url(run, hour) + ".idx").decode(), ("PRATE",))
            except OSError:
                continue
            jobs += [(run, m, H.url(run, hour), a, z) for (m, _), (a, z) in rg.items() if m in mins]

    def one(j):
        try:
            return _get_range(j[2], f"bytes={j[3]}-{j[4]}")
        except OSError:
            return None
    with ThreadPoolExecutor(8) as ex:
        blobs = list(ex.map(one, jobs))
    near, out = None, {}
    for (run, m, *_), blob in zip(jobs, blobs):
        if blob is None:
            continue
        g = eccodes.codes_new_from_message(blob)
        try:
            if near is None:
                la, lo = eccodes.codes_get_array(g, "latitudes"), eccodes.codes_get_array(g, "longitudes")
                lo = (lo + 180) % 360 - 180
                near = [np.flatnonzero(R.KM_PER_DEG * np.hypot(la - a, (lo - o) * np.cos(np.radians(a))) <= c["hrrr"]["near_km"])
                        for a, o in spots(box(w["region"]))]
            v = eccodes.codes_get_values(g) * 3600.0
        finally:
            eccodes.codes_release(g)
        out[(run, m)] = np.array([(v[i] >= line).mean() for i in near], "f4")
    return out


def storms(w: dict, c: dict) -> list[dict]:
    """Per issue and spot: NOAA's chance, a strike in the last 5 minutes, a strike in the next 30, all within watch_km."""
    b, km = box(w["region"]), c["lightning"]["watch_km"]
    y, x = L.offsets((2 * b.half_rows + 1, 2 * b.half_cols + 1), b.km)
    disks = [np.nonzero(np.hypot(y - sy, x - sx) <= km) for sy, sx in SPOT_KM]
    t0 = start(w)
    ch, st = (R.listing(p, t0, t0 + dt.timedelta(hours=4), get) for p in (L.CHANCE, L.STRIKES))

    def at(ks: dict, t: dt.datetime, p: str) -> np.ndarray | None:
        ts = [u for u in ks if dt.timedelta(minutes=-4) <= u - t <= dt.timedelta(seconds=30)]
        if not ts:
            return None
        try:
            return L.read(get(f"{R.BUCKET}/{ks[max(ts)]}"), p, b)
        except (OSError, ValueError):
            return None
    out = []
    strikes = {}
    for m in sorted({2 * k + a for k in ISSUES for a in range(0, 31, 5)}):
        strikes[m] = at(st, t0 + dt.timedelta(minutes=m), L.STRIKES)
    for k in ISSUES:
        g = at(ch, t0 + dt.timedelta(minutes=2 * k), L.CHANCE)
        nxt = [strikes[2 * k + a] for a in range(5, 31, 5)]
        if g is None or strikes[2 * k] is None or any(n is None for n in nxt):
            continue
        for s, d in enumerate(disks):
            v = g[d]
            v = v[(v >= 0) & (v <= 100)]
            out.append({"id": w["id"], "p": float(v.max()) / 100 if v.size else 0.0, "now": float((strikes[2 * k][d] > 0).any()),
                        "y": float(any((n[d] > 0).any() for n in nxt))})
    return out


def pull(job: tuple[dict, str]) -> str:
    w, d = job
    out, c = Path(d) / f"{w['id']}.later", config.load("minute")
    if out.exists():
        return f"{w['id']} have"
    got = {"hrrr": model(w, c), "light": storms(w, c) if w["kind"] == "warm" else []}
    tmp = out.with_suffix(".part")
    tmp.write_bytes(pickle.dumps(got))
    tmp.rename(out)
    return f"{w['id']} {len(got['hrrr'])} model steps, {len(got['light'])} lightning rows"


def pick_storms(region: str) -> list[dict]:
    """Part 7 of the prereg: random warm-season windows with a strike within 100 km of the centre 2 hours in."""
    b, got, rng = box(region), [], random.Random(f"{SEED}-lightning-{region}")
    lo, hi = SPLITS["train"][0], SPLITS["test"][1]
    used = [start(w) for w in windows() if w["region"] == region]
    y, x = L.offsets((2 * b.half_rows + 1, 2 * b.half_cols + 1), b.km)
    near = np.hypot(y, x) <= 100
    for _ in range(4000):
        t0 = lo + dt.timedelta(minutes=10 * rng.randrange(int((hi - lo).total_seconds() // 600)))
        if t0.month not in KINDS["warm"] or any(abs(t0 - u) < dt.timedelta(days=1) for u in used):
            continue
        mid = t0 + dt.timedelta(hours=2)
        try:
            ks = R.listing(L.STRIKES, mid, mid + dt.timedelta(minutes=3), get)
            if ks and (L.read(get(f"{R.BUCKET}/{next(iter(ks.values()))}"), L.STRIKES, b)[near] > 0).any():
                got.append({"id": f"{region}-storm-{t0:%Y%m%dT%H%M}", "region": region, "kind": "warm", "start": t0.isoformat()})
                used.append(t0)
        except (OSError, ValueError):
            continue
        if len(got) == 6:
            break
    return got


def storm_rows(w: dict) -> list[dict]:
    return storms(w, config.load("minute"))


def light_score(light: list[dict], fit: dict) -> dict:
    lid, lp, ln, ly = (np.array([x[k] for x in light]) for k in ("id", "p", "now", "y"))
    q, line = curve(lp, fit["lightning"]["curve"]), config.load("minute")["lightning"]["chance"]

    def crossed(p):
        hot = p >= line
        return [int(hot.sum()), round(float(ly[hot].mean()), 3) if hot.any() else None]
    return {"n": len(ly), "windows": len(set(lid)), "windows_with_strikes": len(set(lid[ly > 0])), "rate": round(float(ly.mean()), 3),
            "brier": {"noaa_raw": round(brier(lp, ly), 4), "noaa_curve": round(brier(q, ly), 4), "strike_now": round(brier(ln, ly), 4),
                      "base": round(brier(np.full(len(ly), fit["lightning"]["base"]), ly), 4)},
            "crossed_then_strike": crossed(q), "crossed_raw_then_strike": crossed(lp),
            "minus_strike_now_90": boot(lid, (q - ly) ** 2 - (ln - ly) ** 2), "reliability": bins(q, ly), "reliability_raw": bins(lp, ly)}


def rows(job: tuple[dict, str, dict]) -> list[tuple]:
    """(id, lead, radar share, model share or nan, wet then) at the scan nearest each 15-minute clock mark."""
    w, d, sp = job
    p = pickle.loads((Path(d) / f"{w['id']}.pkl").read_bytes())
    if p is None:
        return []
    c, h, out = config.load("minute"), pickle.loads((Path(d) / f"{w['id']}.later").read_bytes())["hrrr"], []
    for k, f in p["fields"].items():
        t = start(w) + dt.timedelta(minutes=2 * k)
        run = run_for(t, c["hrrr"]["ready_min"])
        v = N.members(f.astype("f4"), p["km"], SPOT_KM, p["motion"][k], AHEAD + 1, N.Spread(**sp), 100, np.random.default_rng(k)) > 0
        mark = t.replace(minute=t.minute // 15 * 15) + dt.timedelta(minutes=15)
        while (mark - t).total_seconds() <= 7200:
            lead = (mark - t).total_seconds() / 60
            i = round(lead / 2)
            m = h.get((run, round((mark - run).total_seconds() / 60)))
            for s in range(25):
                out.append((w["id"], lead, float(v[s, :, i].mean()), float(m[s]) if m is not None else np.nan, float(p["truth"][s, k + i] > 0)))
            mark += dt.timedelta(minutes=15)
    return out


def fit_both(a: np.ndarray, b: np.ndarray, y: np.ndarray) -> list[float]:
    return newton(np.c_[np.ones(len(a)), logit(a), logit(b)], y, np.array([0.0, 0.5, 0.5]))


def both(a, b, th):
    return 1 / (1 + np.exp(-(th[0] + th[1] * logit(a) + th[2] * logit(b))))


def boot(ids: np.ndarray, e: np.ndarray) -> list[float]:
    u, rng = np.unique(ids), np.random.default_rng(1)
    s, n = np.array([e[ids == i].sum() for i in u]), np.array([(ids == i).sum() for i in u])
    z = [s[j].sum() / n[j].sum() for j in (rng.integers(0, len(u), len(u)) for _ in range(2000))]
    return [round(float(q), 4) for q in np.quantile(z, [.05, .95])]


def bins(p, y) -> list:
    b = np.minimum((np.asarray(p) * 10).astype(int), 9)
    return [[round(float(p[b == i].mean()), 2), round(float(y[b == i].mean()), 2), int((b == i).sum())] for i in range(10) if (b == i).any()]


def score(split: str, d: str, ex) -> dict:
    fit = json.loads(FIT.read_text())
    ws = windows(split)
    r = [x for part in ex.map(rows, [(w, d, fit["spread"]) for w in ws]) for x in part]
    ids, (lead, a, m, y) = np.array([x[0] for x in r]), np.array([x[1:] for x in r], float).T
    light = [x for w in ws if w["kind"] == "warm" for x in pickle.loads((Path(d) / f"{w['id']}.later").read_bytes())["light"]]
    lp, ly = (np.array([x[k] for x in light]) for k in ("p", "y"))
    if split == "train":
        wet = {}
        for lo, hi in BANDS:
            on = (lead > lo) & (lead <= hi)
            key = f"{lo}-{hi}"
            wet[key] = {"radar": fit_curve(a[on], y[on])}
            if lo >= 60:
                on &= np.isfinite(m)
                wet[key] |= {"model": fit_curve(m[on], y[on]), "both": fit_both(a[on], m[on], y[on])}
        fit["wet"] = wet
        fit["lightning"] = {"curve": fit_curve(lp, ly), "base": round(float(ly.mean()), 4)}
        FIT.write_text(json.dumps(fit, indent=1) + "\n")
    out = {"split": split, "wet": {}}
    for key, th in fit["wet"].items():
        lo, hi = map(int, key.split("-"))
        on = (lead > lo) & (lead <= hi) & (np.isfinite(m) | (lo < 60))
        ps = {"radar_raw": a[on], "radar": curve(a[on], th["radar"])}
        if lo >= 60:
            ps |= {"model": curve(m[on], th["model"]), "both": both(a[on], m[on], th["both"])}
        got = {"n": int(on.sum()), "rate": round(float(y[on].mean()), 3), "brier": {n: round(brier(p, y[on]), 4) for n, p in ps.items()}}
        if lo >= 60:
            got["both_minus_radar_90"] = boot(ids[on], (ps["both"] - y[on]) ** 2 - (ps["radar"] - y[on]) ** 2)
        got["reliability"] = bins(ps.get("both", ps["radar"]), y[on])
        out["wet"][key] = got
    out["lightning"] = light_score(light, fit)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"later_{split}.json").write_text(json.dumps(out, indent=1) + "\n")
    return out


def final(d: str, ex) -> dict:
    """What ships, on every window: the strip's curves (radar alone) and the lightning curve; one window left out to score."""
    fit = json.loads(FIT.read_text())
    r = [x for part in ex.map(rows, [(w, d, fit["spread"]) for w in windows()]) for x in part]
    ids, (lead, a, _, y) = np.array([x[0] for x in r]), np.array([x[1:] for x in r], float).T
    light = [x for w in windows() if w["kind"] == "warm" for x in pickle.loads((Path(d) / f"{w['id']}.later").read_bytes())["light"]]
    light += pickle.loads((Path(d) / "storms.pkl").read_bytes())
    lid, lp, ly = (np.array([x[k] for x in light]) for k in ("id", "p", "y"))
    fit["wet"], fit["lightning"], out = {}, {"curve": fit_curve(lp, ly)}, {}
    sets = {f"{lo}-{hi}": (lead > lo) & (lead <= hi) for lo, hi in BANDS}
    for key, on in sets.items():
        fit["wet"][key] = fit_curve(a[on], y[on])
    for key, i, p, t in [(k, ids[on], a[on], y[on]) for k, on in sets.items()] + [("lightning", lid, lp, ly)]:
        q = np.zeros(len(t))
        for w in np.unique(i):
            q[i == w] = curve(p[i == w], fit_curve(p[i != w], t[i != w]))
        out[key] = {"n": len(t), "brier": round(brier(q, t), 4), "raw": round(brier(p, t), 4), "reliability": bins(q, t)}
    FIT.write_text(json.dumps(fit, indent=1) + "\n")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minutelater", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["pull", "train", "test", "storms", "final"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    with ProcessPoolExecutor(a.workers) as ex:
        if a.cmd == "pull":
            for line in ex.map(pull, [(w, a.dir) for w in windows()]):
                print(line, flush=True)
        elif a.cmd == "final":
            out = final(a.dir, ex)
            (OUT / "later_final.json").write_text(json.dumps(out, indent=1) + "\n")
            print(json.dumps(out))
        elif a.cmd == "storms":
            ws = [w for part in ex.map(pick_storms, REGIONS) for w in part]
            light = [x for part in ex.map(storm_rows, ws) for x in part]
            out = {"ids": [w["id"] for w in ws], **light_score(light, json.loads(FIT.read_text()))}
            (OUT / "lightning_fresh.json").write_text(json.dumps(out, indent=1) + "\n")
            (Path(a.dir) / "storms.pkl").write_bytes(pickle.dumps(light))
            print(json.dumps(out))
        else:
            print(json.dumps(score(a.cmd, a.dir, ex), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
