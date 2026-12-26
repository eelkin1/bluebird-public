"""The Canadian ensemble, saved every morning because no free archive keeps it (engine plan, brief 1).

    python -m bb.canada save [YYYY-MM-DD]    that day's 00Z run -> out/snow/canada/<run>.npz.xz
    python -m bb.canada push FILE...         ...onto the trial's own branch (bb/snowbranch.py)

NOAA's server holds about two days of it. Each member and 6-hour step is one request, already cut to the lower 48. Kept:
- `air`: every field up to `top_hpa`, at the grid point nearest each airport of the trial;
- `town`: water, the share of it that fell as snow, and the 6-hour high and low, at every grid point nearest one of the towns
  the town numbers were checked at (data/town/towns.json.gz), so trained code can learn from it later.
Values are the file's own, at its own steps and grid points: nothing is interpolated. A piece that never came is NaN and
`got` says which. Field names are GRIB2 numbers (discipline-category-number@level), because the tables name some of them wrongly.
"""

from __future__ import annotations

import gzip
import io
import json
import lzma
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np

from bb import config, net, output

HOME = config.ROOT / "out" / "snow" / "canada"


def cfg() -> dict:
    return config.load("snowtrial")


def members(c: dict) -> list[str]:
    return ["gec00"] + [f"gep{i:02d}" for i in range(1, int(c["perturbed"]) + 1)]


def steps(c: dict) -> list[int]:
    return list(range(int(c["every_h"]), int(c["to_h"]) + 1, int(c["every_h"])))


def url(c: dict, run: datetime, mem: str, f: int) -> str:
    return c["url"].format(ymd=f"{run:%Y%m%d}", hh=f"{run:%H}", mem=mem, f3=f"{f:03d}", **c["box"])


def airports() -> list[tuple]:
    return [(p[0], p[2], p[3]) for p in cfg()["places"]]


def town_points() -> list[tuple]:
    """The half-degree grid points nearest a town, north to south then west to east."""
    towns = json.loads(gzip.decompress((config.ROOT / "data" / "town" / "towns.json.gz").read_bytes()))["towns"]
    return sorted({(round(t["lat"] * 2) / 2, round(t["lon"] * 2) / 2) for t in towns.values()}, key=lambda p: (-p[0], p[1]))


def fields(body: bytes) -> dict[str, tuple]:
    """{name: (lats, lons, values on the grid)} of every message in one cut-out; a missing value is NaN."""
    import eccodes
    from bb.natens import split_messages
    out = {}
    msgs = split_messages(body)
    if not msgs or sum(map(len, msgs)) != len(body):
        raise ValueError("not a whole GRIB file")
    for m in msgs:
        h = eccodes.codes_new_from_message(m)
        try:
            g = lambda k, t=None: eccodes.codes_get(h, k, t) if t else eccodes.codes_get(h, k)
            name = f"{g('discipline')}-{g('parameterCategory')}-{g('parameterNumber')}@{g('typeOfLevel')}{g('level')}"
            eccodes.codes_set(h, "missingValue", 1e20)
            v = np.asarray(eccodes.codes_get_values(h), dtype=float).reshape(g("Nj"), g("Ni"))
            if g("alternativeRowScanning"):
                v = v.copy()
                v[1::2] = v[1::2, ::-1]
            dy, dx = g("jDirectionIncrementInDegrees"), g("iDirectionIncrementInDegrees")
            la = g("latitudeOfFirstGridPointInDegrees") + np.arange(g("Nj")) * (dy if g("jScansPositively") else -dy)
            lo = (g("longitudeOfFirstGridPointInDegrees") + np.arange(g("Ni")) * dx + 180) % 360 - 180
        finally:
            eccodes.codes_release(h)
        out[name] = la, lo, np.where(v >= 1e19, np.nan, v)
    return out


def at(field: tuple, points: list[tuple]) -> np.ndarray:
    la, lo, v = field
    return np.array([v[np.abs(la - a).argmin(), np.abs(lo - b).argmin()] for a, b in points])


def kept(name: str, c: dict) -> bool:
    lev = name.split("@")[1]
    return not lev.startswith("isobaricInhPa") or int(lev[len("isobaricInhPa"):]) >= int(c["top_hpa"])


def rounded(v: np.ndarray) -> np.ndarray:
    """Four figures: finer than the model means, and half the size."""
    with np.errstate(all="ignore"):
        e = np.where((v == 0) | ~np.isfinite(v), 0, np.floor(np.log10(np.abs(v))))
        return (np.round(v / 10.0 ** (e - 3)) * 10.0 ** (e - 3)).astype(np.float32)


def pull(run: datetime, get=None, clock=time.monotonic, limit_s: float | None = None, fs: list[int] | None = None) -> dict:
    """{fields, members, steps, air [field, member, step, airport], town [town field, member, step, point], got, out_of_time}.
    With `parts/<run>/` pieces from an earlier call that ran out of time, only the rest is asked for. `fs`: these steps only (the snow trial reads its two days first, and the save then goes on from them)."""
    c = cfg()["canada"]
    get = get or (lambda u: net.default().get(u, cache=False, timeout=60))
    mems, fs = members(c), fs or steps(c)
    air_at, town_at = [p[1:] for p in airports()], town_points()
    end = clock() + float(limit_s or c["limit_s"])
    parts = HOME / "parts" / f"{run:%Y%m%dT%HZ}"
    parts.mkdir(parents=True, exist_ok=True)
    air: dict[str, np.ndarray] = {}
    town = np.full((len(c["town_fields"]), len(mems), len(fs), len(town_at)), np.nan, np.float32)
    got = np.zeros((len(mems), len(fs)), bool)

    def one(job):
        p = parts / f"{mems[job[0]]}-{fs[job[1]]:03d}.npz"
        try:
            if not p.exists():
                if clock() > end:
                    return None
                d = fields(get(url(c, run, mems[job[0]], fs[job[1]])))
                if c["town_fields"][0] not in d:
                    return None
                raw = io.BytesIO()
                np.savez(raw, **{f"air {n}": at(f, air_at) for n, f in d.items() if kept(n, c)},
                         **{f"town {n}": at(d[n], town_at) for n in c["town_fields"] if n in d})
                output.atomic_write(p, raw.getvalue())
            with np.load(p) as z:
                return dict(z)
        except (OSError, ValueError):
            return None
    jobs = [(i, k) for k in range(len(fs)) for i in range(len(mems))]
    for attempt in range(2):                     # a second go at whatever failed
        todo = [j for j in jobs if not got[j]]
        with ThreadPoolExecutor(int(c["workers"])) as pool:
            for (i, k), d in zip(todo, pool.map(one, todo)):
                if d is None:
                    continue
                got[i, k] = True
                for n, v in d.items():
                    where, n = n.split(" ", 1)
                    if where == "town":
                        town[c["town_fields"].index(n), i, k] = v
                    else:
                        air.setdefault(n, np.full((len(mems), len(fs), len(air_at)), np.nan, np.float32))[i, k] = v
        if got.all():
            break
    names = sorted(air)
    return {"run": f"{run:%Y-%m-%dT%HZ}", "saved": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "members": mems, "steps": fs,
            "fields": names, "town_fields": c["town_fields"], "airports": [p[0] for p in airports()], "points": town_at, "got": got,
            "out_of_time": bool(clock() > end and not got.all()),
            "air": np.stack([rounded(air[n]) for n in names]) if names else np.zeros((0,)),
            "town": small(town, c["town_fields"])}


SCALE = 50              # town values are kept as whole fiftieths: 0.02 mm, 0.02 of the water; temperatures to 0.1 K, a quarter smaller


def small(town: np.ndarray, names: list[str]) -> np.ndarray:
    for k, n in enumerate(names):
        if n.startswith("0-0-"):
            town[k] = np.round(town[k] * 10) / 10
    return np.where(np.isnan(town), -32768, np.round(np.nan_to_num(town) * SCALE)).astype(np.int16)


def write(d: dict, p: Path) -> None:
    raw = io.BytesIO()
    np.savez(raw, **{k: d[k] for k in ("got", "air", "town")},
             head=json.dumps({k: d[k] for k in ("run", "saved", "members", "steps", "fields", "town_fields", "airports", "points")}))
    p.parent.mkdir(parents=True, exist_ok=True)
    output.atomic_write(p, lzma.compress(raw.getvalue(), preset=6))


def read(p: Path) -> dict:
    return unpack(Path(p).read_bytes())


def unpack(raw: bytes) -> dict:
    z = np.load(io.BytesIO(lzma.decompress(raw)))
    d = {**json.loads(str(z["head"])), "got": z["got"], "air": z["air"]}
    t = z["town"].astype(np.float32)
    d["town"] = np.where(t == -32768, np.nan, t / SCALE)
    return d


def run_of(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, int(cfg()["canada"]["cycle"]), tzinfo=UTC)


def path(run: datetime) -> Path:
    return HOME / f"{run:%Y%m%dT%HZ}.npz.xz"


def save(day: date, get=None, limit_s: float | None = None) -> tuple[Path | None, float]:
    """(the day's file, share of the pieces it holds); no file yet when `limit_s` ran out first: call again and it goes on."""
    run = run_of(day)
    d = pull(run, get, limit_s=limit_s)
    share = float(d["got"].mean())
    if d["out_of_time"] and limit_s:
        return None, share
    if share == 0:
        raise OSError(f"nothing of the {d['run']} Canadian run came")
    write(d, path(run))
    shutil.rmtree(HOME / "parts" / f"{run:%Y%m%dT%HZ}", ignore_errors=True)
    return path(run), share


def main(argv: list[str]) -> int:
    if argv[:1] == ["save"]:
        day = date.fromisoformat(argv[1]) if len(argv) > 1 else datetime.now(UTC).date()
        p, share = save(day)
        whole = share >= float(cfg()["canada"]["least"])
        print(f"{p.relative_to(config.ROOT)}: {share:.0%} of the pieces, {p.stat().st_size / 1e6:.1f} MB{'' if whole else ' (NOT WHOLE)'}")
        return 0 if whole else 2
    if argv[:1] == ["push"] and argv[1:]:
        from bb import snowbranch
        files = {f"canada/{Path(a).name}": Path(a).read_bytes() for a in argv[1:]}
        print(snowbranch.add(files, f"Canadian ensemble: {', '.join(sorted(files))}"))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
