"""The snow trial's frozen morning: every number and text any forecaster of it may use, none published after 8:20 am in New York.

Each source is read from the centre's own files, for the 56 airports, and saved with the time its server says the file was posted
(Last-Modified). A run posted later than the cut-off is passed over for the one before. A bulletin counts by the times written in it.
Nothing is interpolated: values are at the nearest grid point and the model's own steps, in the files' own units.

    d = snowfreeze.source("gefs", day)      # {"run", "posted", "members", "steps", "fields": {name: [member][step][airport]}}
"""

from __future__ import annotations

import json
import lzma
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import canada, config, ens, grib, net, output, snowfamilies, stormtrack, tripgefs, tripnbm, wpc


class Late(OSError):
    """No run of a source was posted by the cut-off."""


class More(Exception):
    """Out of time with pieces kept: call again and it goes on."""


def cfg() -> dict:
    return config.load("snowtrial")


def codes() -> list[str]:
    return [p[0] for p in cfg()["places"]]


def points() -> dict[str, tuple[float, float]]:
    return {p[0]: (p[2], p[3]) for p in cfg()["places"]}


def land_points() -> dict[str, tuple[float, float]]:
    """Where Europe's grid is read: the square the live app reads, which beside a lake is the land one next to the nearest."""
    return {k: tuple(cfg()["ecmwf_land"].get(k, v)) for k, v in points().items()}


def cutoff(day: date) -> datetime:
    c = cfg()["cutoff"]
    h, m = map(int, c["at"].split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ZoneInfo(c["tz"])).astimezone(UTC)


def at_hour(day: date, h: int) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(hours=h)


def window(day: date, tz: str) -> tuple[datetime, datetime]:
    """One day as the snowfall record counts it: midnight to midnight, local standard time all year."""
    t = datetime(day.year, 1, 15, tzinfo=ZoneInfo(tz))
    start = datetime(day.year, day.month, day.day, tzinfo=UTC) - t.utcoffset()
    return start, start + timedelta(hours=24)


NATIVE = {"gefs": [[6, 240]], "ecmwf": [[3, 144]], "geps": [[6, 384]]}        # the steps each one's snow is added up in
SLACK_H = {"gefs": 3.0, "ecmwf": snowfamilies.SLACK_H, "geps": 3.0}


def blocks(fam: str, run: datetime, day: date, tz: str) -> list[int]:
    """The run's forecast hours ending each whole native step of that day (the live rule: bb.snowfamilies.block_ends)."""
    got = snowfamilies.block_ends(run, *window(day, tz), NATIVE[fam], SLACK_H[fam])
    if not got or sum(h for _, h in got) != 24:
        raise ValueError(f"{fam} {run:%HZ} doesn't cover {day}")
    return [int((t - run).total_seconds() // 3600) for t, _ in got]


def hours(fam: str, run: datetime, day: date) -> tuple[list[int], list[int]]:
    """(step ends, those and the hour each step begins) for both days at every airport."""
    step = NATIVE[fam][0][0]
    ends = sorted({f for d in (1, 2) for p in cfg()["places"] for f in blocks(fam, run, day + timedelta(days=d), p[5])})
    return ends, sorted({*ends, *(f - step for f in ends)})


# ----- the servers ------------------------------------------------------------------------------------------------------------
class Server:
    """bb.net's governed downloads, with the posting time each server states."""

    def __init__(self, opener=None):
        self.heads: dict[str, str] = {}
        self.opener = opener or self._open
        self.net = net.Session(use_cache=False, opener=self.opener)

    def _open(self, req, timeout: float) -> bytes:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (hosts from config)
            self.heads[req.full_url] = r.headers.get("Last-Modified") or ""
            return r.read()

    def get(self, url: str, rng: str | None = None) -> bytes:
        return self.net.get(url, rng, cache=False, timeout=90)

    def posted(self, url: str) -> datetime:
        self.net.request("HEAD", url, cache=False)
        return parsedate_to_datetime(self.heads[url]).astimezone(UTC)

    def all_posted(self, urls: list[str], workers: int = 16) -> datetime:
        with ThreadPoolExecutor(workers) as pool:
            return max(pool.map(self.posted, urls))


GRID: dict = {}
LOCK = threading.Lock()


def near(msg: bytes, units: str | None = None, at=points) -> list[float]:
    """One message's value at the grid point nearest each airport; the points are worked out once a grid.
    With `units`, a message in any other unit is refused: a centre that changes metres to kg a square metre must cost a vote, not turn it round."""
    import eccodes
    h = eccodes.codes_new_from_message(msg)
    try:
        if units and (has := str(eccodes.codes_get(h, "units"))) != units:
            raise ValueError(f"{eccodes.codes_get(h, 'shortName')} is now in {has}, not {units}")
        key = (at.__name__, *(str(eccodes.codes_get(h, k)) for k in ("gridType", "Nx", "Ny", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees",
                                                           "jScansPositively", "alternativeRowScanning")))
        with LOCK:
            if key not in GRID:
                la, lo = (np.asarray(eccodes.codes_get_array(h, k)) for k in ("latitudes", "longitudes"))
                far = lambda a, b: (la - a) ** 2 + (((lo - b + 180) % 360 - 180) * np.cos(np.radians(a))) ** 2  # noqa: E731
                GRID[key] = [grib.value_index(eccodes, h, int(far(a, b).argmin())) for a, b in at().values()]
        eccodes.codes_set(h, "missingValue", 1e20)
        return [float("nan") if v >= 1e19 else float(v) for v in eccodes.codes_get_double_elements(h, "values", GRID[key])]
    finally:
        eccodes.codes_release(h)


def newest(day: date, starts: list[int], look) -> tuple[datetime, datetime]:
    """(run, posting time) of the first run in `starts` that was all out by the cut-off; `look(run)` gives its last posting time."""
    why = []
    for h in starts:
        run = at_hour(day, h)
        try:
            t = look(run)
        except (OSError, ValueError, TypeError) as e:
            why.append(f"{run:%d %HZ} {type(e).__name__}")
            continue
        if t <= cutoff(day):
            return run, t
        why.append(f"{run:%d %HZ} posted {t:%H:%M}")
    raise Late("; ".join(why)[:300])


def table(got: dict, mems: list[str], steps: list[int], names: list[str]) -> dict:
    """{(name, member, step): airports} as nested lists, a missing piece as None."""
    none = [None] * len(codes())
    r = lambda v: [None if x is None or x != x else float(f"{x:.5g}") for x in v]  # noqa: E731
    return {n: [[r(got.get((n, m, f), none)) for f in steps] for m in mems] for n in names}


# ----- the sources ------------------------------------------------------------------------------------------------------------
GEFS = {"water": ("APCP", "acc"), "snow": ("CSNOW", "ave"), "zr": ("CFRZR", "ave"), "sleet": ("CICEP", "ave"), "rain": ("CRAIN", "ave"), "t2": ("TMP", "")}


def gefs(day: date, srv: Server) -> dict:
    mems = tripgefs.members()
    run, posted = newest(day, cfg()["runs"]["gefs"], lambda r: srv.all_posted([tripgefs.url(m, r, f) for m in mems for f in hours("gefs", r, day)[1]]))
    ends, steps = hours("gefs", run, day)

    def index(k):
        return k, grib.parse_idx(srv.get(tripgefs.url(*k[:1], run, k[1]) + ".idx").decode())
    jobs = []
    with ThreadPoolExecutor(16) as pool:
        for (m, f), ix in pool.map(index, [(m, f) for m in mems for f in steps]):
            for n, (var, stat) in GEFS.items():
                lev, fc = ("2 m above ground", f"{f} hour fcst") if n == "t2" else ("surface", f"{f - 6}-{f} hour {stat} fcst")
                e = next((e for e in ix if (e.var, e.level, e.forecast) == (var, lev, fc)), None)
                if e and (n == "t2" or f in ends):
                    jobs.append(((n, m, f), tripgefs.url(m, run, f), e.range_header()))
        got = dict(pool.map(lambda j: (j[0], near(srv.get(j[1], j[2]))), jobs))
    return {"run": run, "posted": posted, "members": mems, "steps": steps, "fields": table(got, mems, steps, list(GEFS))}


ECMWF = {"snow": "sf", "water": "tp", "t2": "2t", "type": "ptype"}
ECMWF_UNITS = {"snow": "m of water equivalent", "water": "m", "t2": "K"}


def ecmwf(day: date, srv: Server, parts=None, limit_s: float | None = None) -> dict:
    """Snow and water run on from the start of the forecast (metres of water); water is read only where a day begins or ends.
    Each step is kept in `parts` as it comes, and past `limit_s` it stops with More: it takes minutes."""
    def posted_at(url: str) -> datetime:      # out once the first of the public servers had it
        base = "https://data.ecmwf.int/forecasts"
        times = []
        for b in [x for x in ens.mirror_bases("ecmwf", at_hour(day, 0)) if "googleapis" not in x]:
            try:
                times.append(srv.posted(url.replace(base, b)))
            except OSError:
                continue
        return min(times)

    def files(r):
        return [ens.url("ecmwf", r, f, base="https://data.ecmwf.int/forecasts") for f in hours("ecmwf", r, day)[1]]
    run, posted = newest(day, cfg()["runs"]["ecmwf"], lambda r: max(map(posted_at, files(r))))
    steps = hours("ecmwf", run, day)[1]
    get = ens.with_mirrors(srv.get, [b for b in ens.mirror_bases("ecmwf", run) if "googleapis" not in b])
    edges = {f for d in (1, 2) for p in cfg()["places"] for e in [blocks("ecmwf", run, day + timedelta(days=d), p[5])] for f in (e[0] - 3, e[-1])}
    back, end = {v: k for k, v in ECMWF.items()}, time.monotonic() + (limit_s or 1e9)
    got: dict = {}
    read = lambda m: near(m, at=land_points)  # noqa: E731
    for f, u in zip(steps, files(run)):
        piece = parts and Path(parts) / f"ecmwf-{run:%Y%m%dT%HZ}-{f:03d}.json"
        if piece and piece.exists():
            got |= {(n, m, f): v for n, m, v in json.loads(piece.read_text())}
            continue
        if time.monotonic() > end:
            raise More(f"European ensemble to {f} h of {steps[-1]}")
        jobs = []
        for r in ens.parse_ecmwf_index(get(u.replace(".grib2", ".index"), None).decode()):
            if r.get("levtype") == "sfc" and r["param"] in back and r["type"] in ("cf", "pf") and (r["param"] != "tp" or f in edges):
                off = int(r["_offset"])
                jobs.append(((back[r["param"]], f"{r['type']}{int(r.get('number', 0)):02d}"), f, u,
                             grib.IdxEntry(0, off, off + int(r["_length"]) - 1, "", "", "", "", "")))
        for n, unit in ECMWF_UNITS.items():
            if j := next((j for j in jobs if j[0][0] == n), None):
                near(grib.fetch_one((j[2], j[3]), get), unit, land_points)
        now = stormtrack.together(jobs, stormtrack.cfg(), srv.get, read)

        def one(j):
            try:
                return j[:2], read(grib.fetch_one((j[2], j[3]), get))
            except (OSError, ValueError):
                return None
        with ThreadPoolExecutor(4) as pool:
            now |= dict(x for x in pool.map(one, [j for j in jobs if j[:2] not in now]) if x)
        if piece and len(now) == len(jobs) > 0:
            piece.parent.mkdir(parents=True, exist_ok=True)
            output.atomic_write(piece, json.dumps([[n, m, v] for ((n, m), _), v in now.items()]).encode())
        got |= {(n, m, f): v for ((n, m), _), v in now.items()}
    mems = sorted({k[1] for k in got})
    return {"run": run, "posted": posted, "members": mems, "steps": steps, "fields": table(got, mems, steps, list(ECMWF))}


GEPS = {"water": "0-1-8@surface0", "snow": "0-1-195@surface0", "sleet": "0-1-194@surface0", "zr": "0-1-193@surface0", "rain": "0-1-192@surface0", "t2": "0-0-0@heightAboveGround2"}
NOMADS = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/naefs/prod/cmce.{r:%Y%m%d}/{r:%H}/pgrb2ap5/cmc_{m}.t{r:%H}z.pgrb2a.0p50.f{f:03d}"


def geps(day: date, srv: Server, saved=None, limit_s: float | None = None) -> dict:
    """From the server, or on a past morning from the file the trial saved that day (`saved(name)`: its bytes, or None)."""
    mems = canada.members(cfg()["canada"])
    raw = saved(f"canada/{canada.path(canada.run_of(day)).name}") if saved else None
    if raw:
        d = canada.unpack(raw)
        run = canada.run_of(day)
        if (posted := datetime.fromisoformat(d["posted"]) if d.get("posted") else None) and posted > cutoff(day):
            raise Late(f"the saved run was posted {posted:%H:%M}")
    else:
        run, posted = newest(day, cfg()["runs"]["geps"], lambda r: srv.all_posted([NOMADS.format(r=r, m=m, f=hours("geps", r, day)[0][-1]) for m in mems], 2))
        d = canada.pull(run, srv.get, fs=hours("geps", run, day)[1], limit_s=limit_s)
        if d["out_of_time"]:
            raise More(f"Canadian ensemble {d['got'].mean():.0%}")
    steps = hours("geps", run, day)[1]
    A = {n: d["air"][d["fields"].index(k)] for n, k in GEPS.items() if k in d["fields"]}
    got = {(n, m, f): [float(x) for x in a[i, d["steps"].index(f)]] for n, a in A.items() for i, m in enumerate(mems) for f in steps if f in d["steps"]}
    return {"run": run, "posted": posted, "members": mems, "steps": steps, "fields": table(got, mems, steps, list(GEPS))}


def blend(day: date, srv: Server) -> dict:
    """The National Blend: its chance of an inch and of ice in each 6 hours of tomorrow, and its snowfall on both days, from its newest run."""
    ends = [at_hour(day + timedelta(days=1), 6 + 6 * i) for i in range(1, 9)]
    want = {"p_snow": ("ASNOW", "prob >0.0254"), "p_ice": ("FICEAC", "prob >0.254"), "snow": ("ASNOW", "")}
    base = cutoff(day).replace(minute=0)
    lead = lambda run, t: int((t - run).total_seconds() // 3600)  # noqa: E731

    def look(run):
        for t in ends[:4]:
            ix = grib.parse_idx(srv.get(tripnbm.url("core", run, lead(run, t)) + ".idx").decode())
            if not any(e.var == "ASNOW" and e.extra.startswith("prob >0.0254") and e.forecast.startswith(f"{lead(run, t) - 6}-") for e in ix):
                raise ValueError("no chances in this run")
        return srv.all_posted([tripnbm.url("core", run, lead(run, t)) for t in ends])
    run, posted = newest(day, [int((base - at_hour(day, 0)).total_seconds() // 3600) - b for b in range(int(cfg()["runs"]["blend_back"]) + 1)], look)
    out = {n: [] for n in want}
    for t in ends:
        f = lead(run, t)
        u = tripnbm.url("core", run, f)
        ix = grib.parse_idx(srv.get(u + ".idx").decode())
        for n, (var, extra) in want.items():
            e = next((e for e in ix if e.var == var and e.forecast == f"{f - 6}-{f} hour acc fcst" and (e.extra.startswith(extra) if extra else not e.extra)), None)
            if e is None and n == "p_snow" and t in ends[:4]:
                raise ValueError(f"the Blend's {f} h file has no chance of an inch")
            out[n].append(None if e is None else [None if v != v else round(v, 5) for v in near(srv.get(u, e.range_header()))])
    return {"run": run, "posted": posted, "ends": [f"{t:%Y-%m-%dT%HZ}" for t in ends], "fields": out}


def center(day: date, srv: Server) -> dict:
    """The Weather Service's own chances (Weather Prediction Center): 24 hours to 06Z for tomorrow; its files stop at 72 hours, so the day after is the 24 hours to its last."""
    labels = {"snow": ["1", "2", "4"], "ice": [".01"]}
    files = lambda r: {(k, lab, f): wpc.url(k, lab, r, f) for k, L in labels.items() for lab in L for f in (lead(r, 1), min(72, lead(r, 2)))}  # noqa: E731
    lead = lambda r, d: int((at_hour(day + timedelta(days=d + 1), 6) - r).total_seconds() // 3600)  # noqa: E731
    run, posted = newest(day, cfg()["runs"]["wpc"], lambda r: srv.all_posted(list(files(r).values()), 2))
    got = {k: [round(v, 4) for v in near(wpc.grib_message(srv.get(u)))] for k, u in files(run).items()}
    return {"run": run, "posted": posted, "fields": {f"{k} {lab} f{f:03d}": v for (k, lab, f), v in got.items()}}


SOURCES = {"gefs": gefs, "ecmwf": ecmwf, "geps": geps, "blend": blend, "center": center}


def source(name: str, day: date, srv: Server | None = None, **kw) -> dict:
    d = SOURCES[name](day, srv or Server(), **kw)
    if d["posted"] and d["posted"] > cutoff(day):
        raise Late(f"{name} posted {d['posted']}")
    return d | {"run": f"{d['run']:%Y-%m-%dT%HZ}", "posted": f"{d['posted']:%Y-%m-%dT%H:%M:%SZ}" if d["posted"] else None}


def keep(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    output.atomic_write(p, lzma.compress(json.dumps(d, separators=(",", ":")).encode(), preset=6))


def load(p: Path) -> dict:
    return json.loads(lzma.decompress(Path(p).read_bytes()))


def array(d: dict, name: str) -> np.ndarray:
    """One field as [member, step, airport], a missing piece as NaN."""
    return np.array(d["fields"][name], dtype=float)
