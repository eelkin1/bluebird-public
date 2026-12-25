"""Freezing rain at a place from the ensembles, against airport reports (level D2, part 3).

Rules: ops/prereg/d2-ice.md. The forecasts come with the snow test's pull (bb.townsnow fetch).

    python -m bb.townice truth      freezing rain and measured ice by airport and day (Iowa State) -> data/town/ice_truth.json.gz
    python -m bb.townice score      the fit, the test and the decision                    -> data/town/ice_score.json
    python -m bb.townice final      after a pass: the curve on all of it                  -> config/town_ice_fit.json
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import numpy as np

from bb import townsnow as ts

IEM = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
BATCH = 24
FREEZING = ("FZRA", "FZDZ")


def day_of(valid: str) -> str:
    """The day a report belongs to, named by the morning it ends on: 12Z to 12Z."""
    t = datetime.strptime(valid, "%Y-%m-%d %H:%M") + timedelta(hours=12)
    return f"{t:%Y-%m-%d}"


def summarize(text: str) -> dict[tuple[str, str], list]:
    """{(station, day): [reports, freezing rain or drizzle, sleet, snow, rain, ice in]}. The sensor's hourly ice builds within the hour: its
    largest value each hour, summed."""
    out: dict[tuple[str, str], list] = {}
    ice: dict[tuple[str, str, str], float] = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) != 4 or r[0] == "station":
            continue
        k = (r[0], day_of(r[1]))
        d = out.setdefault(k, [0, 0, 0, 0, 0, 0.0])
        d[0] += 1
        w = r[2]
        for i, on in ((1, any(x in w for x in FREEZING)), (2, "PL" in w), (3, "SN" in w), (4, "RA" in w and "FZRA" not in w)):
            d[i] |= int(on)
        if r[3] not in ("", "T"):
            h = (*k, r[1][:13])
            ice[h] = max(ice.get(h, 0.0), float(r[3]))
    for (s, d, _), v in ice.items():
        out[(s, d)][5] = round(out[(s, d)][5] + v, 2)
    return out


def truth() -> None:
    from bb import net
    ids = [a["id"] for a in json.loads((ts.OUT / "ice_airports.json").read_text())]
    want = set(ts.days_used())
    cache = ts.RAW.parent / "townice"
    cache.mkdir(parents=True, exist_ok=True)
    jobs = [(i, a, min(b + timedelta(days=5), datetime.now().date())) for a, b in ts.SPANS for i in range(0, len(ids), BATCH)]

    def one(job) -> dict:
        i, a, b = job
        f = cache / f"{a}_{i}.json"
        if f.exists():
            return json.loads(f.read_text())
        q = [("station", s) for s in ids[i:i + BATCH]] + [("data", "wxcodes"), ("data", "ice_accretion_1hr"), ("year1", a.year), ("month1", a.month), ("day1", a.day),
             ("year2", b.year), ("month2", b.month), ("day2", b.day), ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("missing", "empty"),
             ("trace", "T"), ("report_type", 3), ("report_type", 4)]
        got = {f"{s} {d}": v for (s, d), v in summarize(net.default().get(f"{IEM}?{urlencode(q)}", cache=False).decode()).items() if d in want}
        f.write_text(json.dumps(got))
        return got
    out, bad = {}, []

    def safe(j):
        try:
            return one(j)
        except OSError as e:
            bad.append((j[0], str(j[1]), str(e)[:80]))
            return {}
    with ThreadPoolExecutor(2) as pool:
        for g in pool.map(safe, jobs):
            out |= g
    if bad:
        print(len(bad), "of", len(jobs), "requests failed; run again:", bad[:3])
        return
    (ts.OUT / "ice_truth.json.gz").write_bytes(gzip.compress(json.dumps(out, separators=(",", ":"), sort_keys=True).encode(), mtime=0))
    a = np.array([v for v in out.values()], float)
    print(len(out), "airport-days;", int(a[:, 1].sum()), "with freezing rain or drizzle;", int((a[:, 5] >= 0.01).sum()), "with ice measured;", int((a[:, 5] >= 0.1).sum()), "0.10 in or more")


# ----- the members' ice ---------------------------------------------------------------------------------------
LINES_MM = {"any": 0.254, "tenth": 2.54}
LIQUID = {1: 1.0, 3: 1.0, 12: 1.0, 7: 0.5}      # ECMWF precipitation types that reach the ground as liquid
OWN = {3: 1.0, 12: 1.0}                         # freezing rain, freezing drizzle
STEPS = [(m, w) for m in (-1.0, -0.5, 0.0, 0.5, 1.0, 1.5) for w in (0.3, 0.7, 1.2)]
MIN_REPORTS = 18


def events(v: list) -> tuple[bool, bool]:
    """(freezing rain or drizzle reported, and with 0.10 in or more measured). The sensor alone isn't enough: it also ices in frost, fog and wet snow."""
    return bool(v[1]), bool(v[1] and v[5] >= 0.1)


def measured(seen: dict) -> set[str]:
    """Airports whose sensor measured ice at least once: elsewhere "none measured" is a missing reading, not a zero (Amendment 2)."""
    return {k.split()[0] for k, v in seen.items() if v[5] > 0}


def for_line(r: dict, line: str) -> dict:
    """The rows a line may be judged and fitted on."""
    return r if line == "any" else {k: v[r["sensor"]] for k, v in r.items()}


def _flag(p: np.ndarray, codes: dict) -> np.ndarray:
    look = np.zeros(256, "f4")
    for k, v in codes.items():
        look[k] = v
    a = look[p]
    return (a[1:] + a[:-1]) / 2


def member_ice(z, src: str, lead: int, ground: np.ndarray, el: np.ndarray, first: int) -> dict:
    """{way: [member, airport] mm of water frozen on the ground}: "own" and one per (middle, width) in STEPS."""
    def r(v):
        a = z[f"{src}_{v}_{lead}"][..., first:]
        if a.dtype in (np.uint8, np.float16):
            return a if a.dtype == np.uint8 else a.astype("f4")
        x = np.where(a == 65535, np.nan, a.astype("f4"))
        return x / 100 if v == "tp" else x / 100 + 180 - 273.15
    half = lambda a: (a[1:] + a[:-1]) / 2
    wet = half(ts.wet_bulb(r("2t"), r("2d"))) - ts.WET_LAPSE * (el - ground) / 1000
    if src == "ec":
        water, p = np.maximum(np.diff(r("tp"), axis=0), 0), r("ptype")
        own, liquid = _flag(p, OWN), _flag(p, LIQUID)
    else:
        water, own = r("tp"), r("ice")
        liquid = np.minimum(r("rain") + own, 1)
    out = {"own": (water * own).sum(axis=0)}
    lw = water * liquid
    for mid, wid in STEPS:
        out[(mid, wid)] = (lw / (1 + np.exp(np.clip((wet - mid) / wid, -30, 30)))).sum(axis=0)
    return out


def rows() -> dict:
    """One row per airport, run and lead: the truth, and each way's share of members at each line."""
    ap = json.loads((ts.OUT / "ice_airports.json").read_text())
    seen = json.loads(gzip.decompress((ts.OUT / "ice_truth.json.gz").read_bytes()))
    ever = {k.split()[0] for k, v in seen.items() if events(v)[0]}
    first = len(ts.load()[1])
    keep = np.array([a["id"] in ever for a in ap])
    ids = [a["id"] for a in ap]
    lat, lon, el = (np.array([a[k] for a in ap], float) for k in ("lat", "lon", "el"))
    g = {"ec": np.array([a["ecmwf"] for a in ap], float), "us": np.array([a["gefs"] for a in ap], float)}
    out: dict[str, list] = {}
    for d in ts.runs():
        f = ts.RAW / f"{d:%Y%m%d}.npz"
        if not f.exists():
            continue
        with np.load(f) as z:
            for lead in ts.LEADS:
                day = str(d + timedelta(days=lead))
                t = [seen.get(f"{i} {day}") for i in ids]
                k = np.flatnonzero(keep & np.array([v is not None and v[0] >= MIN_REPORTS for v in t]))
                if not len(k):
                    continue
                row = {"run": np.full(len(k), d.toordinal()), "lead": np.full(len(k), lead), "at": k, "month": np.full(len(k), int(day[5:7])),
                       "any": np.array([events(t[i])[0] for i in k], float), "tenth": np.array([events(t[i])[1] for i in k], float)}
                for src in ("ec", "us"):
                    for way, mm in member_ice(z, src, lead, g[src], el, first).items():
                        for ln, x in LINES_MM.items():
                            row[f"{src} {way} {ln}"] = np.nanmean(np.where(np.isnan(mm[:, k]), np.nan, mm[:, k] >= x - 1e-6), axis=0).astype("f4")
                for c, v in row.items():
                    out.setdefault(c, []).append(v)
    r = {c: np.concatenate(v) for c, v in out.items()}
    r |= {"lat": lat[r["at"]], "lon": lon[r["at"]], "id": np.array(ids)[r["at"]]}
    sensor, where = measured(seen), dict(zip(ids, zip(lat, lon)))
    r["sensor"] = np.array([i in sensor for i in r["id"]])
    r["base any"] = base_rate(r, seen, where, ever)[0]
    r["base tenth"] = base_rate(r, seen, where, ever & sensor)[1]
    odd = (np.floor(r["lat"] / 2) + np.floor(r["lon"] / 2)).astype(int) % 2 == 1
    late = r["run"] >= ts.OWN_SNOW_FROM.toordinal()
    return r | {"fit": ~odd & ~late, "test": odd & late}


def winter(d: str) -> int:
    return int(d[:4]) + (int(d[5:7]) >= 7)


def base_rate(r: dict, seen: dict, where: dict, ever: set) -> tuple[np.ndarray, np.ndarray]:
    """How often it happened within 300 km in that month of the other winters (all their months where that month has no day)."""
    ids = sorted(ever & set(where))
    at = {s: i for i, s in enumerate(ids)}
    ws = sorted({winter(k.split()[1]) for k in seen})
    n = np.zeros((len(ids), len(ws), 13, 3))
    for k, v in seen.items():
        s, d = k.split()
        if s in at and v[0] >= MIN_REPORTS:
            n[at[s], ws.index(winter(d)), int(d[5:7])] += (1, *events(v))
    la, lo = (np.array([where[s][i] for s in ids]) for i in (0, 1))
    km = np.hypot((la[:, None] - la) * 111.2, (lo[:, None] - lo) * 111.2 * np.cos(np.radians(la))[:, None])
    near = np.einsum("ab,bwmx->awmx", (km < 300).astype(float), n)
    rate = np.zeros((len(ids), len(ws), 13, 2))
    for w in range(len(ws)):
        other = near.sum(axis=1) - near[:, w]
        whole = other.sum(axis=1, keepdims=True)
        use = np.where(other[:, :, :1] > 0, other, whole)
        rate[:, w] = use[:, :, 1:] / np.maximum(use[:, :, :1], 1)
    i = np.array([at.get(s, 0) for s in r["id"]])
    w = np.array([ws.index(date.fromordinal(int(x)).year + (date.fromordinal(int(x)).month >= 7)) for x in r["run"]])
    got = rate[i, w, r["month"]]
    return got[:, 0], got[:, 1]


# ----- the curve and the test ---------------------------------------------------------------------------------
def logit(p: np.ndarray, n: int = 25) -> np.ndarray:
    q = np.clip((p * n + 0.25) / (n + 0.5), 1e-4, 1 - 1e-4)
    return np.log(q / (1 - q))


def curve(p: np.ndarray, lead: np.ndarray, y: np.ndarray) -> np.ndarray:
    """level, slope, lead: least log loss (Newton), with a light pull to no change."""
    X = np.stack([np.ones(len(p)), logit(p), (lead - 1) / 4.0], axis=1)
    w, prior, pull = np.array([0.0, 1.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.diag([0.01, 0.1, 0.1])
    for _ in range(40):
        q = 1 / (1 + np.exp(-X @ w))
        step = np.linalg.solve(X.T @ (X * (q * (1 - q))[:, None]) + pull, X.T @ (y - q) - pull @ (w - prior))
        w = w + step
        if np.abs(step).max() < 1e-8:
            break
    return w


def curved(w: np.ndarray, p: np.ndarray, lead: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-(w[0] + w[1] * logit(p) + w[2] * (lead - 1) / 4.0)))


BINS = ((0, .05), (.05, .15), (.15, .3), (.3, .5), (.5, .7), (.7, 1.0001))


def share(r: dict, way, line: str, who: str) -> np.ndarray:
    return (r[f"ec {way} {line}"] + r[f"us {way} {line}"]) / 2 if who == "both" else r[f"{who} {way} {line}"]


def test_line(r: dict, line: str) -> dict:
    a, b = ({k: v[r[s]] for k, v in r.items()} for s in ("fit", "test"))
    ya, yb = a[line], b[line]
    if ya.sum() < 30 or not len(yb):
        return {"fit_events": int(ya.sum()), "test_events": int(yb.sum()), "pass": False, "why": "too few"}
    out: dict = {"fit_rows": len(ya), "fit_events": int(ya.sum()), "test_rows": len(yb), "test_events": int(yb.sum())}
    miss = {"base": (b[f"base {line}"] - yb) ** 2}
    said = {}
    loss = lambda way: float(((curved(curve(share(a, way, line, "both"), a["lead"], ya), share(a, way, line, "both"), a["lead"]) - ya) ** 2).mean())
    best = min(STEPS, key=loss)
    out["ground_step"] = {"middle_c": best[0], "width_c": best[1]}
    for name, way in (("own", "own"), ("ground", best)):
        for who in ("ec", "us", "both"):
            w = curve(share(a, way, line, who), a["lead"], ya)
            said[f"{name} {who}"] = q = curved(w, share(b, way, line, who), b["lead"])
            miss[f"{name} {who}"] = (q - yb) ** 2
            out[f"{name} {who}"] = {"curve": [round(float(x), 3) for x in w], "raw_said": round(float(share(b, way, line, who).mean()), 4)}
    out["miss"] = {k: round(float(v.mean()), 5) for k, v in miss.items()}
    gap = lambda x, y, m: ts.gap5(miss[x][m], miss[y][m], b["run"][m])
    every = np.ones(len(yb), bool)
    pick = "ground both" if out["miss"]["ground both"] < out["miss"]["own both"] else "own both"
    out |= {"proposed": pick, "gain_on_base": gap(pick, "base", every), "gain_on_own": gap("ground both", "own both", every),
            "lead": {str(k): {"gain_on_base": gap(pick, "base", b["lead"] == k), "events": int(yb[b["lead"] == k].sum())} for k in ts.LEADS}}
    q = said[pick]
    out["bins"] = [{"bin": f"{lo * 100:.0f}-{min(hi, 1) * 100:.0f}%", "n": int(m.sum()), "said": round(float(q[m].mean()), 3), "happened": round(float(yb[m].mean()), 3)}
                   for lo, hi in BINS if (m := (q >= lo) & (q < hi)).any()]
    out["at_30"] = {"hits": int(((q >= .3) & (yb == 1)).sum()), "misses": int(((q < .3) & (yb == 1)).sum()), "false": int(((q >= .3) & (yb == 0)).sum())}
    c = {"1": out["gain_on_base"][1] > 0, "2": all(v["gain_on_base"][0] > 0 for v in out["lead"].values()),
         "3": all(abs(x["said"] - x["happened"]) <= 0.10 for x in out["bins"] if x["n"] >= 200)}
    return out | {"checks": c, "pass": all(c.values())}


def score() -> None:
    r = rows()
    out = {"made_utc": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "airports": len(np.unique(r["at"]))} | {ln: test_line(for_line(r, ln), ln) for ln in LINES_MM}
    out["tenth"]["pass"] = out["tenth"]["pass"] and out["tenth"]["test_events"] >= 100
    (ts.OUT / "ice_score.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


def final() -> None:
    """After a pass: each passed line's curve on every airport and winter, for bb.icelive -> config/town_ice_fit.json."""
    got, every = json.loads((ts.OUT / "ice_score.json").read_text()), rows()
    out = {"made_utc": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"}
    for ln in LINES_MM:
        s, r = got[ln], for_line(every, ln)
        if s["pass"]:
            step = (s["ground_step"]["middle_c"], s["ground_step"]["width_c"])
            way = "own" if s["proposed"].startswith("own") else step
            out[ln] = {"way": way, "rows": len(r["lead"]), "events": int(r[ln].sum()), "leads": list(ts.LEADS),
                       "curve": [round(float(x), 4) for x in curve(share(r, way, ln, "both"), r["lead"], r[ln])]}
    Path("config/town_ice_fit.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.townice")
    ap.add_argument("step", choices=["truth", "score", "final"])
    {"truth": truth, "score": score, "final": final}[ap.parse_args(argv).step]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
