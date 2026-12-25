"""The past-storm test of the Storm Table's odds (ops/prereg/storm-camps.md).

    python -m bb.stormbt pull --part 0 --parts 3      tracks of every run and of the analyses -> data/stormbt/
    python -m bb.stormbt score                         -> reports/stormcamps.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bb import cards, config, grib, natens, stormcamps, stormcone, stormtable, stormtrack

UTC = timezone.utc
DATA = config.ROOT / "data" / "stormbt"
WINTERS = {"2024-25": 2024, "2025-26": 2025}
PLACES = {"Boston": (42.36, -71.01), "Durham": (36.0, -78.94)}
AREA = (66, 16, -118, -41)          # holds both places' search areas
ANL = "https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{t:%Y%m%d}/{t:%H}/atmos/gfs.t{t:%H}z.pgrb2.0p25.anl"


def runs(winter: str) -> list[datetime]:
    y, out = WINTERS[winter], []
    t = datetime(y, 10, 1, tzinfo=UTC)
    while t <= datetime(y + 1, 3, 31, tzinfo=UTC):
        out.append(t)
        t += timedelta(days=4)
    return out


def _write(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(gzip.compress(json.dumps(d, separators=(",", ":")).encode(), 9, mtime=0))


def read(p: Path) -> dict:
    return json.loads(gzip.decompress(p.read_bytes()))


def pull_run(init: datetime, c: dict) -> None:
    p = DATA / "runs" / f"{init:%Y%m%d%H}.json.gz"
    if p.exists():
        return
    out = {"init_utc": cards.utc_text(init), "families": {}}
    for fam in ("ecmwf", "gefs"):
        got = stormtrack.fields(fam, init, stormtrack._steps(c, 6, 144), AREA, c, natens._fetch)
        if len(got["p"]) >= c["sources"][fam]["least"]:
            tr = stormtrack.tracks(got, c)
            out["families"][fam] = {"init_utc": out["init_utc"], "fields": sum(len(v) for v in got["p"].values()), "members": tr}
    _write(p, out)
    print(p.name, {f: (len(v["members"]), v["fields"]) for f, v in out["families"].items()}, flush=True)


def pull_analyses(winter: str, c: dict) -> None:
    p = DATA / f"analysis-{winter}.json.gz"
    if p.exists():
        return
    y = WINTERS[winter]
    t0 = datetime(y, 10, 1, tzinfo=UTC)
    hours = list(range(0, int((datetime(y + 1, 4, 7, tzinfo=UTC) - t0).total_seconds() // 3600), 6))

    def one(h):
        u = ANL.format(t=t0 + timedelta(hours=h))
        try:
            e = next(x for x in grib.parse_idx(natens._fetch(u + ".idx").decode()) if x.var == "PRMSL")
            la, lo, v = stormtrack.decode(grib.fetch_one((u, e), natens._fetch), AREA, 2)
        except (OSError, StopIteration):
            return h, None
        return h, stormtrack.centres(v, la, lo, c["track"])
    with ThreadPoolExecutor(8) as pool:
        got = dict(pool.map(one, hours))
    miss = [h for h, v in got.items() if v is None]
    tr = stormtrack.link({h: v for h, v in got.items() if v is not None}, c["track"], 6)
    _write(p, {"start_utc": cards.utc_text(t0), "missing": miss, "tracks": tr})
    print(p.name, len(tr), "tracks", len(miss), "hours missing", flush=True)


# ----- the scores ----------------------------------------------------------------------------------------------
BANDS = ((0, 0.2), (0.2, 0.35), (0.35, 0.5), (0.5, 1.01))
LEADS = {"1-2 days": (6, 48), "3-4 days": (48, 96), "5-6 days": (96, 132)}


def happened(storm: dict, ways: list[dict], passes: list[dict]) -> tuple[int | None, dict | None]:
    """(which way the observed storm went, its pass). None: a miss of every way offered."""
    c = stormtrack.cfg()["camps"]
    got = stormcamps.match(passes, storm["hour"], storm["side_km"], c)
    if got is None:
        return next((i for i, q in enumerate(ways) if q.get("away")), None), None
    x = (got["side"] / c["side_scale_km"], got["h"] / c["hour_scale"])
    d = [(np.hypot(x[0] - q["centre"][0], x[1] - q["centre"][1]), i) for i, q in enumerate(ways) if not q.get("away")]
    return min(d)[1], got


def observed(ana: dict, init: datetime, lat: float, lon: float) -> list[dict]:
    """Every observed track's pass by a place, on the run's own clock."""
    add = (init - cards.parse_utc(ana["start_utc"], "start")).total_seconds() / 3600
    out = []
    for k in ana["tracks"]:
        if k[-1][0] - add < -36 or k[0][0] - add > 200:
            continue
        p = stormcamps.passing(k, lat, lon)
        if p and p["km"] <= stormtrack.cfg()["camps"]["reach_km"]:
            out.append(p | {"h": p["h"] - add, "track": [(q[0] - add, *q[1:]) for q in k]})
    return out


def in_band(storm: dict, way: dict, got: dict, lat: float, lon: float, init: datetime) -> dict | None:
    """Did the observed storm keep to the band drawn for the way it went (bb/stormcone.py)? Only told the way after the fact: this tests
    the band, not the odds. None when the way has no band."""
    a, b = ((x - init).total_seconds() / 3600 for x in stormtable.window(storm, init))
    _, q = stormcone.way(storm["members"], storm["w"], way["members"], a, b, lat, lon)
    cut = q and [f for f in got["track"] if q["hours"][0] <= f[0] - got["h"] <= q["hours"][1]]
    if not cut or len(cut) < 2:
        return None
    band, path = np.array(q["band"], float), stormcone.dense(stormcone.flat(cut, lat, lon), 30.0)
    gap, beside = stormcone.off(path, band)
    if not beside.any():
        return None
    return {"stayed": bool((gap[beside] <= 0).all()), "in": int((gap[beside] <= 0).sum()), "of": int(beside.sum()), "half_km": round(float(band[:, 2].mean()))}


def cases(winter: str, last_h: float = 132) -> tuple[list[dict], list[dict]]:
    """(a row per forecast storm, a row per observed close pass) over a winter."""
    ana, rows, seen = read(DATA / f"analysis-{winter}.json.gz"), [], []
    for t in runs(winter):
        f = DATA / "runs" / f"{t:%Y%m%d%H}.json.gz"
        if not f.exists():
            continue
        d = read(f)
        if len(d["families"]) < 2:
            continue
        for name, (lat, lon) in PLACES.items():
            obs = observed(ana, t, lat, lon)
            got = [s for s in stormcamps.storms({"lat": lat, "lon": lon} | d) if 6 <= s["hour"] <= last_h]
            for s in got:
                ways = stormcamps.camps(s)
                k, p = happened(s, ways["camps"], obs)
                sides = [q["side"] for q in s["members"].values()]
                rows.append({"run": f"{t:%Y-%m-%d}", "place": name, "hour": s["hour"], "shares": [q["share"] for q in ways["camps"]],
                             "away": [bool(q.get("away")) for q in ways["camps"]], "way": k, "split": ways["split"],
                             "side": p and p["side"], "at": p and p["h"], "outside": bool(p and not min(sides) <= p["side"] <= max(sides)),
                             "band": in_band(s, ways["camps"][k], p, lat, lon, t) if p and k is not None and not ways["camps"][k].get("away") else None})
            for p in obs:
                if p["km"] <= stormtrack.cfg()["camps"]["near_km"] and 6 <= p["h"] <= last_h:
                    seen.append({"run": f"{t:%Y-%m-%d}", "place": name, "hour": p["h"],
                                 "covered": any(abs(p["h"] - s["hour"]) <= stormtrack.cfg()["camps"]["window_h"] for s in got)})
    return rows, seen


def brier(shares: list[float], k: int | None) -> float:
    return sum((p - (i == k)) ** 2 for i, p in enumerate(shares)) + (1.0 if k is None else 0.0)


def pulled_in(shares: list[float], a: float) -> list[float]:
    """Shares moved toward equal: a = 1 leaves them, 0 makes them equal."""
    return [a * p + (1 - a) / len(shares) for p in shares]


def _range(rows: list[dict], f, n: int = 2000) -> list[float] | None:
    """90% range of f(rows) when whole runs are redrawn."""
    by: dict = {}
    for r in rows:
        by.setdefault(r["run"], []).append(r)
    ks, rng, got = sorted(by), np.random.default_rng(7), []
    for _ in range(n):
        v = f([r for i in rng.integers(0, len(ks), len(ks)) for r in by[ks[i]]])
        if v is not None:
            got.append(v)
    return [round(float(x), 4) for x in np.percentile(got, [5, 95])] if got else None


def score(rows: list[dict], a: float = 1.0) -> dict:
    two = [r for r in rows if len(r["shares"]) > 1]
    gain = lambda rs: float(np.mean([brier(pulled_in(r["shares"], a), r["way"]) - brier([1 / len(r["shares"])] * len(r["shares"]), r["way"]) for r in rs])) if rs else None
    out = {"storms": len(rows), "with_two_or_more_ways": len(two), "none_of_them": sum(r["way"] is None for r in rows),
           "outside_every_member": sum(r["outside"] for r in rows), "gain_vs_equal": gain(two) and round(gain(two), 4), "gain_range": _range(two, gain), "bands": []}
    for lo, hi in BANDS:
        def rate(rs):
            v = [(p, r["way"] == i) for r in rs for i, p in enumerate(pulled_in(r["shares"], a)) if lo <= p < hi]
            return float(np.mean([x[1] for x in v])) if v else None
        v = [(p, r["way"] == i) for r in two for i, p in enumerate(pulled_in(r["shares"], a)) if lo <= p < hi]
        out["bands"].append({"band": [lo, hi], "n": len(v)} | ({"said": round(float(np.mean([x[0] for x in v])), 3), "happened": round(rate(two), 3),
                                                                 "range": _range(two, rate)} if v else {}))
    return out


def bands(rows: list[dict]) -> dict:
    """How often the real centre was inside its way's band: storms it never left, and the part of its path inside."""
    got = [r for r in rows if r["band"]]
    b = [r["band"] for r in got]
    return {"storms": len(b), "stayed": round(float(np.mean([q["stayed"] for q in b])), 3), "stayed_range": _range(got, lambda rs: float(np.mean([r["band"]["stayed"] for r in rs])) if rs else None),
            "inside": round(sum(q["in"] for q in b) / sum(q["of"] for q in b), 3), "half_km": round(float(np.mean([q["half_km"] for q in b])))}


def report() -> dict:
    got = {w: cases(w) for w in WINTERS}
    rows = [r for w in WINTERS for r in got[w][0]]
    seen = [r for w in WINTERS for r in got[w][1]]
    out = {"all": score(rows), "winters": {w: score(got[w][0]) for w in WINTERS}, "places": {p: score([r for r in rows if r["place"] == p]) for p in PLACES}}
    out["leads"] = {k: score([r for r in rows if a <= r["hour"] < b]) for k, (a, b) in LEADS.items()}
    out["missed"] = {k: {"observed": sum(a <= r["hour"] < b for r in seen), "no_forecast_storm": sum(a <= r["hour"] < b and not r["covered"] for r in seen)} for k, (a, b) in LEADS.items()}
    out["band"] = {"all": bands(rows)} | {k: bands([r for r in rows if a <= r["hour"] < b]) for k, (a, b) in LEADS.items()}
    return out | {"rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormbt")
    ap.add_argument("cmd", choices=["pull", "analyses", "score"])
    ap.add_argument("--part", type=int, default=0)
    ap.add_argument("--parts", type=int, default=1)
    a = ap.parse_args(argv)
    if a.cmd == "score":
        out = report()
        (config.ROOT / "reports" / "stormcamps.json").write_text(json.dumps(out, indent=1) + "\n")
        print(json.dumps({k: v for k, v in out.items() if k != "rows"}, indent=1))
        return 0
    c = stormtrack.cfg()
    if a.cmd == "analyses":
        for w in WINTERS:
            pull_analyses(w, c)
        return 0
    from bb import ens
    ens.mirror_bases = lambda *_a, **_k: ["https://storage.googleapis.com/ecmwf-open-data"]     # the archive with every run (build only)
    for i, t in enumerate([t for w in WINTERS for t in runs(w)]):
        if i % a.parts == a.part:
            try:
                pull_run(t, c)
            except OSError as x:
                print(t, x, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
