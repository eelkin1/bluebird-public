"""Backtest of the minute-by-minute nowcast on the radar archive (step 4 V2; ops/prereg/v2-nowcast.md).

Builder only: it reads NOAA's open archive directly and keeps the crops outside the repo.

    python -m bb.minutebt pick  --dir DIR     choose the windows by the written rule -> data/minute/windows.json
    python -m bb.minutebt pull  --dir DIR     download and crop every scan of every window
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from bb import config
from bb.minute import radar as R

UTC = dt.timezone.utc
REPO = Path(__file__).resolve().parent.parent
WINDOWS = REPO / "data" / "minute" / "windows.json"
REGIONS = {"boston": (42.3606, -71.0097), "durham": (36.0019, -78.9403), "albany": (42.75, -73.80)}
KINDS = {"snow": (11, 12, 1, 2, 3), "coldrain": (11, 12, 1, 2, 3), "warm": (4, 5, 6, 7, 8, 9, 10)}
SPLITS = {"train": (dt.datetime(2023, 11, 1, tzinfo=UTC), dt.datetime(2025, 11, 1, tzinfo=UTC), 4),
          "test": (dt.datetime(2025, 11, 1, tzinfo=UTC), dt.datetime(2026, 12, 20, tzinfo=UTC), 3)}
HOURS, TRIES, WET_MIN, SNOW_SHARE, NEAR_KM = 4, 600, 0.10, 1 / 3, 150.0
SEED = 20261222


def get(url: str) -> bytes:
    for i in range(4):
        try:
            return R.http_get(url, 60)
        except OSError:
            if i == 3:
                raise
    raise AssertionError


def box(region: str) -> R.Box:
    lat, lon = REGIONS[region]
    # The 5 by 5 spots reach 40 km from the centre; the crop holds each one's own box.
    h = config.load("minute")["radar"]["half_deg"]
    return R.Box(lat, lon, round((h[0] + 0.4) * 100), round((h[1] + 0.55) * 100))


def mix(flag: np.ndarray, b: R.Box) -> tuple[float, float]:
    """(wet share of the pixels within 150 km, snow share of the wet ones)."""
    ky, kx = b.km
    y, x = np.ogrid[-b.half_rows:b.half_rows + 1, -b.half_cols:b.half_cols + 1]
    near = ((y * ky) ** 2 + (x * kx) ** 2 <= NEAR_KM ** 2) & (flag > R.NO_COVER)
    wet = near & (flag > 0)
    return float(wet.sum() / max(1, near.sum())), float((wet & (flag == R.SNOW)).sum() / max(1, wet.sum()))


def fits(kind: str, wet: float, snow: float) -> bool:
    if wet < WET_MIN:
        return False
    return {"snow": snow >= SNOW_SHARE, "coldrain": snow < SNOW_SHARE, "warm": True}[kind]


def pick_cell(job: tuple[str, str, str]) -> dict:
    split, region, kind = job
    lo, hi, want = SPLITS[split]
    rng = random.Random(f"{SEED}-{split}-{region}-{kind}")
    b, got, tries, missing = box(region), [], 0, 0
    span = int((hi - lo).total_seconds() // 600)
    while len(got) < want and tries < TRIES:
        t0 = lo + dt.timedelta(minutes=10 * rng.randrange(span))
        if t0.month not in KINDS[kind]:
            continue
        tries += 1
        mid = t0 + dt.timedelta(hours=2)
        if any(abs((mid - dt.datetime.fromisoformat(g["start"])).total_seconds()) < 86400 for g in got):
            continue
        try:
            keys = R.listing(R.FLAG, mid, mid + dt.timedelta(minutes=4), get)
            if not keys:
                missing += 1
                continue
            flag = R.crop(R.decode(get(f"{R.BUCKET}/{next(iter(keys.values()))}")), b, R.NO_COVER)
        except (OSError, ValueError):
            missing += 1
            continue
        w, s = mix(flag, b)
        if fits(kind, w, s):
            got.append({"id": f"{region}-{kind}-{t0:%Y%m%dT%H%M}", "split": split, "region": region, "kind": kind,
                        "start": t0.isoformat(), "wet": round(w, 3), "snow": round(s, 3)})
    return {"cell": list(job), "tries": tries, "no_file": missing, "want": want, "windows": got}


def pull_window(job: tuple[dict, str]) -> str:
    w, d = job
    out = Path(d) / f"{w['id']}.npz"
    if out.exists():
        return f"{w['id']} have"
    t0, b = dt.datetime.fromisoformat(w["start"]), box(w["region"])
    t1 = t0 + dt.timedelta(hours=HOURS)
    ks = {p: R.listing(p, t0, t1, get) for p in (R.HSR, R.FLAG)}
    times = [t for t in ks[R.HSR] if t in ks[R.FLAG]]
    Z, F = [], []
    for t in times:
        try:
            z = R.crop(R.decode(get(f"{R.BUCKET}/{ks[R.HSR][t]}")), b, -999.0)
            f = R.crop(R.decode(get(f"{R.BUCKET}/{ks[R.FLAG][t]}")), b, R.NO_COVER)
        except (OSError, ValueError):
            z = f = None
        Z.append(z)
        F.append(f)
    ok = [i for i in range(len(times)) if Z[i] is not None]
    tmp = out.with_suffix(".part.npz")
    np.savez_compressed(tmp, t=np.array([int(times[i].timestamp()) for i in ok]),
                        z=np.stack([np.round(Z[i] * 2).astype("i2") for i in ok]),     # half dBZ
                        f=np.stack([F[i].astype("i1") for i in ok]))
    tmp.rename(out)
    return f"{w['id']} {len(ok)} scans"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.minutebt", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["pick", "pull"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args(argv)
    Path(a.dir).mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(a.workers) as ex:
        if a.cmd == "pick":
            jobs = [(s, r, k) for s in SPLITS for r in REGIONS for k in KINDS]
            cells = []
            for c in ex.map(pick_cell, jobs):
                print(c["cell"], c["tries"], len(c["windows"]), flush=True)
                cells.append(c)
            WINDOWS.parent.mkdir(parents=True, exist_ok=True)
            WINDOWS.write_text(json.dumps({"seed": SEED, "cells": cells}, indent=1) + "\n")
        else:
            ws = [w for c in json.loads(WINDOWS.read_text())["cells"] for w in c["windows"]]
            for line in ex.map(pull_window, [(w, a.dir) for w in ws]):
                print(line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
