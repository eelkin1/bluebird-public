"""The past-storm test of the models' main runs: tracks, and snow on the back side (rules: ops/prereg/storm-models.md).

    python -m bb.stormmodelbt analyses                  where storms really were, by both centres' analyses -> data/stormmodels/
    python -m bb.stormmodelbt pull --part 0 --parts 4   the storm tracks of every past main run
    python -m bb.stormmodelbt snow --part 0 --parts 4   snow around each storm, forecast and measured
    python -m bb.stormmodelbt score                     -> reports/storm-models.json
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np

from bb import config, grib, natens, net, stormbt, stormtrack
from bb import stormmodels as M

UTC = timezone.utc
DATA = config.ROOT / "data" / "stormmodels"
MODELS = ("gfs", "ecmwf")


def past() -> dict:
    return M.cfg()["past"]


def span(season: str) -> tuple[datetime, datetime]:
    a, b = past()["seasons"][season]
    return (datetime.combine(date.fromisoformat(str(a)), datetime.min.time(), UTC), datetime.combine(date.fromisoformat(str(b)), datetime.min.time(), UTC))


def runs(season: str) -> list[datetime]:
    a, b = span(season)
    return [a + timedelta(days=k) for k in range((b - a).days + 1)]


def area() -> tuple:
    return tuple(past()["area"])


def round_(ks: list) -> list:
    return [[[h, round(la, 2), round(lo, 2), round(pa)] for h, la, lo, pa in k] for k in ks]


def pull_analyses() -> None:
    for s in past()["seasons"]:
        a, b = span(s)
        for m in MODELS:
            p = DATA / f"analysis-{s.replace(' ', '-')}-{m}.json.gz"
            if p.exists():
                continue
            got = M.analysis(m, a, min(b + timedelta(days=6), datetime(2026, 12, 24, tzinfo=UTC)), area(), bases=past()["bases"], workers=12)
            stormbt._write(p, {"start_utc": a.isoformat(), "missing": got["missing"], "tracks": round_(got["tracks"])})
            print(p.name, len(got["tracks"]), "tracks;", len(got["missing"]), "times missing", flush=True)


def pull(part: int, parts: int) -> None:
    for i, t in enumerate([t for s in past()["seasons"] for t in runs(s)]):
        if i % parts != part:
            continue
        for m in MODELS:
            p = DATA / "runs" / f"{t:%Y%m%d%H}-{m}.json.gz"
            if p.exists():
                continue
            got = M.track_run(m, t, area(), past()["reach_h"], bases=past()["bases"], workers=6)
            if len(got["missing"]) > 4:
                print(p.name, "missing", got["missing"], flush=True)
                continue
            stormbt._write(p, {"missing": got["missing"], "tracks": round_(got["tracks"])})
        print(f"{t:%Y-%m-%d}", flush=True)


# ----- the storms, and each run beside them ------------------------------------------------------------------------------
def analyses(s: str) -> tuple[datetime, dict[str, list]]:
    d = {m: stormbt.read(DATA / f"analysis-{s.replace(' ', '-')}-{m}.json.gz") for m in MODELS}
    return datetime.fromisoformat(d["gfs"]["start_utc"]), {m: v["tracks"] for m, v in d.items()}


def storms(s: str) -> tuple[datetime, list[list[tuple]]]:
    """The season's real storms while inside the region (hours counted from its start)."""
    t0, a = analyses(s)
    return t0, [k for k in M.truth(a["gfs"], a["ecmwf"]) if sum(M.inside(q[1], q[2]) for q in k) >= 2]


def run_tracks(t: datetime, m: str) -> list | None:
    p = DATA / "runs" / f"{t:%Y%m%d%H}-{m}.json.gz"
    return stormbt.read(p)["tracks"] if p.exists() else None


def day_of(f: float) -> int:
    """Day N: from 24N-12 (not included) to 24N+12 hours ahead."""
    return math.ceil((f - 12) / 24)


def track_rows(real_by: dict | None = None) -> list[dict]:
    """One row a storm, run and time both models could forecast: {season, storm, run, f, gfs: error or None, ecmwf: ...}."""
    out = []
    for s in past()["seasons"]:
        t0, real = (real_by or {}).get(s) or storms(s)
        for t in runs(s):
            h0 = (t - t0).total_seconds() / 3600
            now = [(i, [(q[0] - h0, *q[1:]) for q in k]) for i, k in enumerate(real) if k[-1][0] > h0 + 12 and k[0][0] <= h0 + past()["reach_h"]]
            now = [(i, [q for q in k if 0 <= q[0] <= past()["reach_h"]]) for i, k in now]
            now = [(i, k) for i, k in now if len(k) >= 2]
            made = {m: run_tracks(t, m) for m in MODELS}
            if any(v is None for v in made.values()) or not now:
                continue
            err: dict = {}
            for m, ks in made.items():
                for a, b in M.match([k for _, k in now], ks).items():
                    err[(m, now[a][0])] = {e["h"]: e for e in M.errors(now[a][1], ks[b])}
            for i, k in now:
                for h, la, lo, _ in k:
                    if M.inside(la, lo) and h > 12:
                        out.append({"season": s, "storm": f"{s}-{i}", "run": f"{t:%Y%m%d}", "f": h} | {m: err.get((m, i), {}).get(h) for m in MODELS})
    return out


# ----- the scores --------------------------------------------------------------------------------------------------------
def spread(v: np.ndarray, f=np.mean, n: int = 4000, level: float = 95) -> list[float]:
    """The range of f over storms redrawn `n` times (`v`: a row a storm)."""
    i = np.random.default_rng(7).integers(0, len(v), (n, len(v)))
    got = np.array([f(v[k]) for k in i]) if f is not np.mean else v[i].mean(axis=1)
    a = (100 - level) / 2
    return [round(float(x), 2) for x in np.percentile(got, [a, 100 - a])]


def by_storm(rows: list[dict], f) -> dict[str, float]:
    got: dict[str, list] = {}
    for r in rows:
        v = f(r)
        if v is not None:
            got.setdefault(r["storm"], []).append(v)
    return {k: float(np.mean(v)) for k, v in got.items()}


def same_sign(rows: list[dict], f) -> bool:
    x = [np.mean(list(v.values())) for w in past()["winters"] if (v := by_storm([r for r in rows if r["season"] == w], f))]
    return bool(len(x) == 2 and x[0] * x[1] > 0)


def score_tracks(rows: list[dict]) -> dict:
    out = {}
    for n in past()["days"]:
        day = [r for r in rows if day_of(r["f"]) == n]
        both = [r for r in day if r["gfs"] and r["ecmwf"]]
        d = by_storm(both, lambda r: r["gfs"]["km"] - r["ecmwf"]["km"])
        v = np.array(list(d.values()))
        q = {"storms": len(v), "closer_european": round(float(np.mean(v > 0)), 3), "km": {}, "missed": {}, "habits": {},
             "american_minus_european": round(float(v.mean()), 1), "range": spread(v), "both_winters": same_sign(both, lambda r: r["gfs"]["km"] - r["ecmwf"]["km"])}
        for m in MODELS:
            km = by_storm(both, lambda r: r[m]["km"])                                                                # noqa: B023
            q["km"][m] = {"mean": round(float(np.mean(list(km.values())))), "middle": round(float(np.median(list(km.values()))))}
            q["missed"][m] = round(float(np.mean(list(by_storm(day, lambda r: float(r[m] is None)).values()))), 3)    # noqa: B023
            q["habits"][m] = {}
            for h in ("right", "ahead", "pa"):
                x = np.array(list(by_storm(both, lambda r: r[m][h]).values()))                                        # noqa: B023
                rg = spread(x, level=99)
                q["habits"][m][h] = {"mean": round(float(x.mean()), 1), "range99": rg, "storms": len(x),
                                     "holds": bool(len(x) >= past()["storms_min"] and rg[0] * rg[1] > 0 and same_sign(both, lambda r: r[m][h]))}    # noqa: B023
        a, b = q["range"]
        q["closer"] = None if len(v) < past()["storms_min"] or a * b <= 0 or not q["both_winters"] else "ecmwf" if a > 0 else "gfs"
        out[str(n)] = q
    return out


# ----- snow around a storm -------------------------------------------------------------------------------------------------
class Around:
    """Spots laid out around a storm's centre along its heading: `back` is behind it."""

    def __init__(self):
        c = M.cfg()["snow"]
        x = np.arange(-c["near_km"], c["near_km"] + 1, c["cell_km"]) + 0.0
        a, r = np.meshgrid(x, x, indexing="ij")
        ok = (np.hypot(a, r) <= c["near_km"]) & (a != 0)
        self.a, self.r, self.back = a[ok], r[ok], a[ok] < 0

    def spots(self, la: float, lo: float, u: tuple[float, float]) -> tuple[np.ndarray, np.ndarray]:
        e, n = self.a * u[0] + self.r * u[1], self.a * u[1] - self.r * u[0]
        lat = la + n / stormtrack.KM
        return lat, lo + e / (stormtrack.KM * np.cos(np.radians(lat)))


def at(grid: tuple, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """A field at the nearest grid points; outside it, not a number."""
    la, lo, v = grid
    j, i = np.rint((lat - la[0]) / (la[1] - la[0])).astype(int), np.rint((lon - lo[0]) / (lo[1] - lo[0])).astype(int)
    ok = (j >= 0) & (j < len(la)) & (i >= 0) & (i < len(lo))
    return np.where(ok, v[np.clip(j, 0, len(la) - 1), np.clip(i, 0, len(lo) - 1)], np.nan)


def measured(t: datetime, get=None) -> tuple | None:
    """(lats, lons, snow depth m of the six hours ending at `t`), the national analysis averaged to about 25 km."""
    import h5py
    try:
        f = h5py.File(io.BytesIO((get or natens._fetch)(M.cfg()["snow"]["url"].format(t=t), None)), "r")
        v, la, lo = f["Data"][:], f["lat"][:], f["lon"][:]
    except (OSError, KeyError):
        return None
    k = 6
    ny, nx = v.shape[0] // k, v.shape[1] // k
    v = np.where(v < 0, np.nan, v)[:ny * k, :nx * k].reshape(ny, k, nx, k)
    n = np.isfinite(v).sum(axis=(1, 3))
    return la[:ny * k].reshape(ny, k).mean(1), lo[:nx * k].reshape(nx, k).mean(1), np.where(n >= k * k / 2, np.nansum(v, axis=(1, 3)) / np.maximum(n, 1), np.nan)


def snow_field(m: str, t: datetime, f: int, get=None, bases=None) -> tuple:
    """(lats, lons, snow depth m at ten to one) a main run gives for the six hours ending `f` hours ahead."""
    get, box = get or natens._fetch, area()
    ratio = M.cfg()["snow"]["ratio"]
    read = lambda x: stormtrack.decode(grib.fetch_one((x[3], x[4]), get), box, 1)                                    # noqa: E731
    if m == "gfs":
        es = M.entries(m, t, f, get)
        six = lambda s: s.startswith(f"{f - 6}-{f} hour") or (f == 6 and s.startswith("0-6 hour")) or (f == 24 and s.startswith("18-24"))      # noqa: E731
        la, lo, w = read(next(x for x in es if x[0] == "APCP" and six(x[2])))
        return la, lo, np.maximum(w, 0) / 1000 * np.clip(read(next(x for x in es if x[0] == "CSNOW" and six(x[2])))[2], 0, 1) * ratio
    a, b = (M.entries(m, t, h, get, bases) for h in (f - 6, f))
    pick = lambda es, p: read(next(x for x in es if x[0] == p))                                                      # noqa: E731
    la, lo, w = pick(b, "tp")
    flag = lambda v: np.isin(np.rint(v), (5, 6)) * 1.0 + (np.rint(v) == 7) * 0.5                                      # noqa: E731
    return la, lo, np.maximum(w - pick(a, "tp")[2], 0) * (flag(pick(a, "ptype")[2]) + flag(pick(b, "ptype")[2])) / 2 * ratio


def _mid(k: list, h: float) -> tuple | None:
    """(lat, lon, heading) of a storm over the six hours ending at `h`."""
    at_ = {q[0]: i for i, q in enumerate(k)}
    if h not in at_ or h - 6 not in at_:
        return None
    i = at_[h]
    u = M.heading(k, i) or M.heading(k, i - 1)
    return u and ((k[i][1] + k[i - 1][1]) / 2, (k[i][2] + k[i - 1][2]) / 2, u)


def snowy(real: list, t0: datetime, seen: dict, grid: Around) -> dict[float, tuple]:
    """{hour: (measured field, its spots)} of a storm whose measured snow is wide and deep enough at some time; {} otherwise."""
    c, out, best = M.cfg()["snow"], {}, 0
    for h in [q[0] for q in real]:
        p = _mid(real, h)
        if p is None or not M.inside(p[0], p[1]):
            continue
        t = t0 + timedelta(hours=h)
        if t not in seen:
            seen[t] = measured(t)
        if seen[t] is None:
            continue
        v = at(seen[t], *grid.spots(*p))
        if np.isfinite(v).any():
            out[h] = v
            best = max(best, int(np.nansum(v >= c["least_m"])) * c["cell_km"] ** 2)
    return out if best >= c["least_km2"] else {}


def pull_snow(part: int, parts: int) -> None:
    """data/stormmodels/snow/<season>-<storm>.json.gz: a row a storm, run, model and six hours: snow in front of and behind the centre."""
    grid, c, last = Around(), M.cfg()["snow"], 24 * max(M.cfg()["snow"]["days"]) + 12
    todo = [(s, i, k, t0) for s in past()["seasons"] for t0, real in [storms(s)] for i, k in enumerate(real)]
    seen: dict = {}
    for s, i, real, t0 in todo[part::parts]:
        p = DATA / "snow" / f"{s.replace(' ', '-')}-{i:03d}.json.gz"
        if p.exists():
            continue
        real = [tuple(q) for q in real]
        for t in [t for t in seen if t < t0 + timedelta(hours=real[0][0] - 48)]:
            del seen[t]
        obs, rows = snowy(real, t0, seen, grid), []
        jobs = []
        for t in runs(s) if obs else []:
            h0 = (t - t0).total_seconds() / 3600
            hs = [h for h in obs if 12 < h - h0 <= last]
            shifted = [(q[0] - h0, *q[1:]) for q in real if 0 <= q[0] - h0 <= past()["reach_h"]]
            if not hs or len(shifted) < 2:
                continue
            everyone = [[(q[0] - h0, *q[1:]) for q in k if 0 <= q[0] - h0 <= past()["reach_h"]] for s2, _, k, _ in todo if s2 == s and k[-1][0] > h0 and k[0][0] < h0 + past()["reach_h"]]
            everyone = [k for k in everyone if len(k) >= 2]
            for m in MODELS:
                ks = run_tracks(t, m) or []
                got = M.match(everyone, ks)
                j = next((got[a] for a in got if everyone[a] == shifted), None)
                for h in hs if j is not None else []:
                    q = _mid([tuple(x) for x in ks[j]], h - h0)
                    if q:
                        jobs.append((m, t, int(h - h0), h, q))

        def one(x):
            m, t, f, h, q = x
            try:
                field = snow_field(m, t, f, bases=past()["bases"])
            except (OSError, StopIteration, ValueError, net.Throttled):
                return None
            made, real_ = at(field, *grid.spots(*q)), obs[h]                                                          # noqa: B023
            can = at(seen[t0 + timedelta(hours=h)], *grid.spots(*q))                                                  # noqa: B023
            ok = np.isfinite(made) & np.isfinite(real_) & np.isfinite(can)
            tot = lambda v, w: round(float(v[ok & w].sum()), 4)                                                       # noqa: E731
            return {"m": m, "run": f"{t:%Y%m%d}", "f": f, "h": h, "spots": int(ok.sum()), "back": [tot(made, grid.back), tot(real_, grid.back)],
                    "front": [tot(made, ~grid.back), tot(real_, ~grid.back)]}
        with ThreadPoolExecutor(8) as pool:
            rows = [r for r in pool.map(one, jobs) if r]
        stormbt._write(p, {"storm": f"{s}-{i}", "season": s, "asked": len(jobs), "rows": rows})
        if jobs:
            print(p.name, len(jobs), len(rows), flush=True)


def snow_rows() -> list[dict]:
    """A row a storm, run and six hours both models have: {season, storm, f, gfs: {back: [made, measured], front: ...}, ecmwf: ...}."""
    out = []
    for p in sorted((DATA / "snow").glob("*.json.gz")):
        d, by = stormbt.read(p), {}
        for r in d["rows"]:
            by.setdefault((r["run"], r["f"]), {})[r["m"]] = r
        out += [{"season": d["season"], "storm": d["storm"], "run": k[0], "f": k[1], **v} for k, v in sorted(by.items()) if len(v) == 2]
    return out


def score_snow(rows: list[dict], n: int = 4000) -> dict:
    """Forecast over measured snow behind and ahead of the storms' centres, ranges from redrawing storms. A storm counts by its snow; one run or ten of
    it count the same (each storm's rows are averaged first)."""
    def table(rs):                                  # a row a storm: back made, back measured, front made, front measured, for each model
        by: dict[str, list] = {}
        for r in rs:
            by.setdefault(r["storm"], []).append([*r["gfs"]["back"], *r["gfs"]["front"], *r["ecmwf"]["back"], *r["ecmwf"]["front"]])
        return np.array([np.mean(v, axis=0) for v in by.values()])

    def say(s):                                     # `s`: summed columns, any leading shape
        s = np.moveaxis(np.asarray(s, float), -1, 0)
        q = {}
        for i, m in enumerate(MODELS):
            b, bo, f, fo = s[4 * i:4 * i + 4]
            q |= {f"{m}_back": b / bo, f"{m}_front": f / fo, f"{m}_back_over_front": (b / bo) / (f / fo), f"{m}_all": (b + f) / (bo + fo)}
        return q | {"gfs_over_ecmwf_back": q["gfs_back"] / q["ecmwf_back"], "gfs_over_ecmwf_front": q["gfs_front"] / q["ecmwf_front"]}

    def block(rs):
        t = table(rs)
        got, draw = say(t.sum(0)), say(t[np.random.default_rng(7).integers(0, len(t), (n, len(t)))].sum(1))
        return {"storms": len(t)} | {k: {"ratio": round(float(v), 2), "range": [round(float(x), 2) for x in np.percentile(draw[k], [2.5, 97.5])]} for k, v in got.items()}
    days = M.cfg()["snow"]["days"]
    use = [r for r in rows if day_of(r["f"]) in days]
    part = {s: [r for r in use if r["season"] == s] for s in past()["seasons"]}
    out = {"all": block(use), "seasons": {s: block(x) for s, x in part.items() if len({r["storm"] for r in x}) > 4},
           "days": {str(d): block(x) for d in days if (x := [r for r in use if day_of(r["f"]) == d])}}
    for m in MODELS:
        a, w = out["all"], [out["seasons"][x] for x in past()["winters"]]
        over = a[f"{m}_back"]["range"][0] > 1 and all(x[f"{m}_back"]["ratio"] > 1 for x in w) and a["storms"] >= past()["storms_min"]
        side = a[f"{m}_back_over_front"]["range"][0] > 1 and all(x[f"{m}_back_over_front"]["ratio"] > 1 for x in w)
        out[f"{m}_claim"] = "holds" if over and side else "overdoes snow, not the back side" if over else "does not hold"
    r = out["all"]["gfs_over_ecmwf_back"]["range"]
    out["american_against_european"] = "more" if r[0] > 1 else "less" if r[1] < 1 else "no clear difference"
    return out


def grades(rows: list[dict], snow: list[dict], out: dict) -> dict:
    """What the live grading adds to (bb.stormgrade): a row a storm, and what the test found."""
    from bb import stormgrade
    ids = sorted({r["storm"] for r in rows})
    by, sn = {k: [] for k in ids}, {}
    for r in rows:
        by[r["storm"]].append(r)
    for r in snow:
        if day_of(r["f"]) in M.cfg()["snow"]["days"]:
            sn.setdefault(r["storm"], []).append([*r["gfs"]["back"], *r["gfs"]["front"], *r["ecmwf"]["back"], *r["ecmwf"]["front"]])
    j = out["tracks"][str(past()["judge_day"])]
    return {"storms": [{"id": k, "days": stormgrade.days(by[k]), "snow": [round(float(x), 4) for x in np.mean(sn[k], axis=0)] if k in sn else None} for k in ids],
            "habits": {m: {h: round(v["mean"]) for h, v in j["habits"][m].items() if v["holds"]} for m in MODELS},
            "claim": {k: out["snow"][k] for k in ("gfs_claim", "ecmwf_claim", "american_against_european")}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormmodelbt")
    ap.add_argument("cmd", choices=["analyses", "pull", "snow", "score"])
    ap.add_argument("--part", type=int, default=0)
    ap.add_argument("--parts", type=int, default=1)
    a = ap.parse_args(argv)
    if a.cmd == "analyses":
        pull_analyses()
    elif a.cmd == "pull":
        pull(a.part, a.parts)
    elif a.cmd == "snow":
        pull_snow(a.part, a.parts)
    else:
        rows, snow = track_rows(), snow_rows()
        out = {"tracks": score_tracks(rows), "snow": score_snow(snow), "storms": {s: len(storms(s)[1]) for s in past()["seasons"]}}
        stormbt._write(DATA / "grades.json.gz", grades(rows, snow, out))
        (config.ROOT / "reports" / "storm-models.json").write_text(json.dumps(out, indent=1) + "\n")
        print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
