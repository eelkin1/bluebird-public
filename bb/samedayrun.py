"""    uv run --frozen python -m bb.samedayrun moment                                 the moment of this hour, if it is one: pull, check, make, save (the hourly run)
    uv run --frozen python -m bb.samedayrun ready                                  waits for the first moment's hour (the engine's run, before `morning`)
    uv run --frozen --with scikit-learn==1.10.0 python -m bb.samedayrun morning     the 6:15 am moment, then what happened eight days ago, then a weekly lesson (the engine's run)
    ... python -m bb.samedayrun moment --first | settle | teach [--now] | score      each of those by itself, and the score against the pass mark
    ... python -m bb.samedayrun first FOLDER                                         (once) put the past days on its branch

The formula is the one the town test passed (`names` and `job` in data/sameday/town_score.py) on that test's own columns: its reader and its table are used
here as they stand (town_pull.py, town_table.py), except that the HRRR comes from NOAA's own files. The reviewer's five rules are in ops/handoff/same-day.md.

A lesson needs scikit-learn. What it leaves behind is plain arrays, so the hourly run speaks with numpy alone and every moment of the week uses the same code.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import sys
import time
import warnings
from datetime import UTC, date, datetime, timedelta

import numpy as np

from bb import config, engine, sameday, samedaybeside, towntemp
from bb import enginerun as E

HOME = config.ROOT / "data" / "sameday"
KINDS = sameday.KINDS
RAIN = ("rest", "next3")
QS = np.array([.1, .5, .9])
SETS = {"high": "town", "rest": "spot", "next3": "spot"}
GROUND = ("plain", "hill", "valley")
HRRR = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
MRMS_LIVE = "https://mrms.ncep.noaa.gov/2D/PrecipRate"           # the same pictures where they are first posted; the run environment reaches this one
STILL = ("n", "sun", "z", "dz_m", "dz_b", "valley", "a_km", "a_number")
TEMPS = ("b_left", "b_next", "h_left", "h_next", "h1_left", "sofar")      # read as a distance from the Blend's high
SAID = {"blend": "the Blend", "hrrr": "the HRRR", "radar": "the radar", "airports": "the airports' reports"}


def cfg() -> dict:
    return sameday.cfg()


def store():
    """Its lessons' branch, in a git folder of its own: the hourly run fetches in the usual one at the same time."""
    from bb.enginestore import Store, aside
    return Store(aside("sameday"), branch=cfg()["lessons"])


def fronts_():
    """The engine's branch, where the numbers go, in that same folder."""
    from bb.enginestore import Store, aside
    return Store(aside("sameday"))


def source(col: str) -> str:
    """Which source a column comes from; "" for the ones no file brings."""
    return "" if col in STILL else {"b": "blend", "h": "hrrr", "h1": "hrrr", "r": "radar", "was": "radar", "a": "airports"}[col.split("_")[0]]


# ----- the places --------------------------------------------------------------------------------------------------------------
def roles() -> dict[str, list[int]]:
    """Which volunteer towns (their number in bb.towntemp's list) teach highs, which only say how wide the ranges must be, and which are only scored: always the same."""
    n = len(towntemp.places())
    return {"teach": list(range(0, n, 4)), "range": list(range(2, n, 4)), "score": E.shares()[1]}


def spots() -> dict:
    """The stand-ins with a gauge worth believing: {"id", "teach": bool, "ground"}. Made once from the past days (`first` data): data/sameday/spots.json."""
    return json.loads((HOME / "spots.json").read_text())


def ground_of(z, valley) -> np.ndarray:
    """0 plain, 1 hill, 2 valley: GROUND's order."""
    return np.where(np.asarray(valley) > cfg()["valley_m"], 2, np.where(np.asarray(z) > cfg()["hill_m"], 1, 0))


class Places:
    """Everywhere a moment is read"""

    def __init__(self, his: list[dict]):
        towns, R, S = towntemp.places(), roles(), spots()
        import town_pull as T
        self.town = np.array([*R["teach"], *R["range"], *R["score"]])
        self.role = np.repeat([0, 1, 2], [len(R[k]) for k in ("teach", "range", "score")])
        self.his, self.nt = his, len(self.town) + len(his)
        self.spots, self.ns = [s["id"] for s in S], len(S)
        G = [towns[i] for i in self.town] + [p["ground_m"] for p in his] + [s["ground"] for s in S]
        self.ground = E.lay(G) | {"valley": np.array([g["around"] - g["z"] for g in G], float)}          # not cut at zero here: the test's own column
        self.pts = [(towns[i]["lat"], towns[i]["lon"]) for i in self.town] + [(p["lat"], p["lon"]) for p in his] + [tuple(T.G["towns"][k]["town"]) for k in self.spots]
        self.all = self.pts + [tuple(T.G["airports"][k]) for k in T.AIR]
        self.mine = np.arange(len(self.town), self.nt)
        self.rows = {"town": np.arange(len(self.town)), "spot": np.arange(self.nt, self.nt + self.ns)}
        self.teach = {"town": self.role == 0, "spot": np.array([s["teach"] for s in S])}


def modules():
    """The town test's reader and table."""
    for d in ("sameday", "town"):
        if (p := str(config.ROOT / "data" / d)) not in sys.path:
            sys.path.insert(0, p)
    work, was = E.WORK / "sameday", dict(os.environ)
    work.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("ST_WORK", str(work))
    import town_pull as T
    import town_table as TT
    if "ENGINE_WORK" not in was:
        os.environ.pop("ENGINE_WORK", None)
    return T, TT


def aim(P: Places):
    """Those two modules, pointed at these places."""
    T, TT = modules()
    T.E.PTS, T.NT, T.NS, T.SPOTS = P.all, P.nt, P.ns, P.spots
    TT.PTS, TT.NP, TT.NT, TT.NS = np.array(P.all), P.nt + P.ns, P.nt, P.ns
    for kept in (T.E.IDX, T.XY, T.CELLS):
        kept.clear()
    T.E.nearest = lambda msg, key: lambert(msg, P.all)
    if not hasattr(T.E, "plain_get"):
        T.E.plain_get = T.E.get
        T.E.get = lambda u, *a, **k: radar_file(T, u) if u.startswith(T.MRMS) else T.E.plain_get(u, *a, **k)
    return T, TT


def radar_file(T, u: str) -> bytes:
    """A radar picture from where it is first posted, else from NOAA's archive."""
    import urllib.error
    try:
        return T.E.plain_get(f"{MRMS_LIVE}/{u.rsplit('/', 1)[1]}")
    except urllib.error.HTTPError as e:
        if e.code not in (403, 404):
            raise
        return T.E.plain_get(u)


def lambert(msg: bytes, pts) -> np.ndarray:
    """The value index of the gridpoint nearest each place on a Lambert grid (the Blend's), by its own projection: no search, and no scipy."""
    import eccodes

    from bb import grib
    g = eccodes.codes_new_from_message(msg)
    try:
        k = lambda n: eccodes.codes_get(g, n)      # noqa: E731
        if k("gridType") != "lambert" or k("Latin1InDegrees") != k("Latin2InDegrees") or not k("jScansPositively"):
            raise ValueError("not the Blend's grid")
        nx, ny, dx, dy, lat0, lov, r, alt = k("Nx"), k("Ny"), k("DxInMetres"), k("DyInMetres"), math.radians(k("Latin1InDegrees")), k("LoVInDegrees"), k("radius"), k("alternativeRowScanning")
        first = k("latitudeOfFirstGridPointInDegrees"), k("longitudeOfFirstGridPointInDegrees")
    finally:
        eccodes.codes_release(g)
    n = math.sin(lat0)

    def xy(la, lo):
        rho = r * math.cos(lat0) / n * (math.tan(math.pi / 4 + lat0 / 2) / np.tan(math.pi / 4 + np.radians(la) / 2)) ** n
        a = n * np.radians((np.asarray(lo) - lov + 180) % 360 - 180)
        return rho * np.sin(a), -rho * np.cos(a)
    a = np.array(pts, float)
    (x, y), (x0, y0) = xy(a[:, 0], a[:, 1]), xy(np.array(first[0]), np.array(first[1]))
    i, j = np.clip(np.rint((x - x0) / dx), 0, nx - 1).astype(int), np.clip(np.rint((y - y0) / dy), 0, ny - 1).astype(int)
    at = j * nx + i
    return np.array([grib.alt_row_index(int(v), nx) for v in at]) if alt else at


# ----- the files ---------------------------------------------------------------------------------------------------------------
def hrrr_run(T, d0: datetime, now: datetime, by: datetime | None = None) -> int | None:
    """The hour of the newest run whose 18th hour NOAA had posted by `now`, as the test chose it, and all the others by `by` (`now`): NOAA doesn't post them in order, and at
    three runs in ten another hour is the last one in (JC-SD-19)."""
    url = lambda r, f: f"{HRRR}/hrrr.{r:%Y%m%d}/conus/hrrr.t{r:%H}z.wrfsfcf{f:02d}.grib2.idx"      # noqa: E731
    at = lambda r, f: T.gone(lambda: T.E.posted(url(r, f)))      # noqa: E731
    for h in range(now.hour - 1, now.hour - 6, -1):
        r = d0 + timedelta(hours=h)
        t = at(r, 18)
        if t and t <= now and all(v and v <= (by or now) for v in T.E.POOL.map(lambda f, r=r: at(r, f), range(1, 18))):
            return h
    return None


def hrrr(T, d0: datetime, h: int) -> dict:
    """One run's 18 hours from NOAA's own files: town_pull.hrrr's numbers, whose copy in Utah comes half an hour later."""
    import eccodes
    r, xy = d0 + timedelta(hours=h), np.array([T.E.P.hrrr_xy(*p) for p in T.E.PTS])
    n, out = T.NT + T.NS, {"h_run": np.array(h)} | {f"h_{k}": np.full((18, len(xy)), np.nan, "f4") for k in ("t", "p", "near", "share")}
    x, y = xy.T

    def one(j):
        f, k = j
        u = f"{HRRR}/hrrr.{r:%Y%m%d}/conus/hrrr.t{r:%H}z.wrfsfcf{f:02d}.grib2"
        e = next(e for e in ix[f] if (e.var, e.level) == ("TMP", "2 m above ground")) if k == "t" else next(e for e in ix[f] if e.var == "APCP" and e.forecast.startswith(f"{f - 1}-{f} hour"))
        g = eccodes.codes_new_from_message(T.E.get(u, e.range_header()))
        try:
            if not eccodes.codes_get(g, "jScansPositively") or eccodes.codes_get(g, "alternativeRowScanning"):
                raise ValueError("the HRRR's rows run another way")
            v = eccodes.codes_get_array(g, "values").astype("f4").reshape(eccodes.codes_get(g, "Ny"), eccodes.codes_get(g, "Nx"))
        finally:
            eccodes.codes_release(g)
        v[np.abs(v) >= 9000] = np.nan
        out[f"h_{k}"][f - 1] = v[y, x]
        if k == "p":
            out["h_near"][f - 1, :n] = around(v, y[:n], x[:n], 4).max(1)
            out["h_share"][f - 1, :n] = (around(v, y[:n], x[:n], 13) >= .254).mean(1)
    ix = dict(zip(range(1, 19), T.E.POOL.map(lambda f: T.E.index(f"{HRRR}/hrrr.{r:%Y%m%d}/conus/hrrr.t{r:%H}z.wrfsfcf{f:02d}.grib2"), range(1, 19))))
    list(T.E.POOL.map(one, [(f, k) for f in range(1, 19) for k in "tp"]))
    return out


def around(v: np.ndarray, y: np.ndarray, x: np.ndarray, r: int) -> np.ndarray:
    """The squares within `r` of each place, a row a place."""
    s = np.arange(-r, r + 1)
    return v[(y[:, None, None] + s[None, :, None]), (x[:, None, None] + s[None, None, :])].reshape(len(y), -1)


REPORTS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
FIELDS = ("tmpf", "dwpf", "p01i", "drct", "sknt", "skyc1", "skyc2", "skyc3", "wxcodes")


def network(get, a: datetime, b: datetime) -> dict[str, list[dict]]:
    """Every airport's reports between two times under a day apart, in one request: {airport: rows as town_table.py reads them}."""
    q = "&".join(f"data={c}" for c in FIELDS)
    t = lambda x: x.strftime("%Y-%m-%dT%H:%MZ")      # noqa: E731
    b_ = get(f"{REPORTS}?{q}&sts={t(a)}&ets={t(b)}&tz=Etc/UTC&format=onlycomma&missing=M&trace=T&report_type=3&report_type=4")
    if not b_.startswith(b"station,"):
        raise OSError("Iowa State answered something else")
    out: dict = {}
    for r in csv.DictReader(io.StringIO(b_.decode())):
        out.setdefault(r["station"], []).append(r)
    return out


def reports(TT, rows: list[dict]) -> list[dict]:
    """One airport's rows as numbers, in order of time: town_table.one's reading."""
    out = []
    for r in rows:
        wx = [m for w in r["wxcodes"].split() if (m := TT.WETS.fullmatch(w))]
        c = [TT.COVER[r[s]] for s in ("skyc1", "skyc2", "skyc3") if r[s] in TT.COVER]
        out.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC), "f": TT.num(r["tmpf"]), "td": TT.num(r["dwpf"]), "p": TT.num(r["p01i"]), "dir": TT.num(r["drct"]), "s": TT.num(r["sknt"]),
                    "sky": max(c, default=None), "wet": float(bool(wx))})
    return sorted(out, key=lambda r: r["t"])


def seen(TT, R: list[dict], now: datetime) -> list[float]:
    """What one airport's reports said by `now`, in town_table.SEEN's order; nothing when the newest with a temperature is over 95 minutes old. As town_table.one."""
    none, noon = [np.nan] * len(TT.SEEN), now.replace(hour=12, minute=0, second=0, microsecond=0)
    K = [r for r in R if now - timedelta(hours=7) < r["t"] <= now - TT.LAG]
    G = [r for r in K if r["f"] is not None]
    if not G or now - G[-1]["t"] > timedelta(minutes=95):
        return none
    a = G[-1]
    ang = math.radians(a["dir"] or 0)
    x = {"t": a["f"], "dep": np.nan if a["td"] is None else a["f"] - a["td"], "sky": np.nan if a["sky"] is None else a["sky"], "east": (a["s"] or 0) * math.sin(ang), "north": (a["s"] or 0) * math.cos(ang)}
    x["sofar"] = max((r["f"] for r in R if noon - timedelta(minutes=10) < r["t"] <= now - TT.LAG and r["f"] is not None), default=np.nan)
    for h in (1, 3):
        b = [r["f"] for r in G if abs((a["t"] - r["t"]).total_seconds() / 3600 - h) < .5]
        x[f"d{h}"] = a["f"] - b[-1] if b else np.nan
    for h in (1, 3, 6):
        g = [r for r in K if r["t"] > now - timedelta(hours=h, minutes=10)]
        x[f"rain{h}"] = max((r["p"] for r in g if r["p"] is not None), default=np.nan)
        x[f"wx{h}"] = max((max(r["wet"], (r["p"] or 0) >= .01) for r in g), default=0.)
    return [x[c] for c in TT.SEEN]


def pull(T, TT, n: int, now: datetime, wait: bool = True, clock=lambda: datetime.now(UTC), sleep=time.sleep) -> tuple[dict, dict, dict]:
    """({array: numbers} as town_table.columns_of reads them, the airports' numbers, {source: why it didn't come}). `now` is the moment; nothing later is read."""
    d0, raw, why = now.replace(hour=0, minute=0, second=0, microsecond=0), {}, {}
    obs = {k: np.full(len(T.AIR), np.nan) for k in TT.SEEN}

    def tried(s, fn):
        for k in range(2):
            try:
                return fn()
            except Exception as e:  # noqa: BLE001 - one source failing never costs the others their lesson
                late = isinstance(e, LookupError) or getattr(e, "code", 0) in (403, 404)
                why[s] = "not posted in time" if late else f"couldn't be read ({type(e).__name__})"
                if not late and k == 0:
                    sleep(2)
        return None

    def blend():
        got = T.blend(d0, now)
        if "b_max" not in got:
            raise LookupError("no high")
        return {f"{n}_{k}": v for k, v in got.items()}

    def radar():
        out = {tag: T.radar(now - timedelta(minutes=back)) for tag, back in (("r", 0), ("was", 30))}
        if any(v is None for v in out.values()):
            raise LookupError("radar")
        return {f"{n}_{k}": v for k, v in out.items()}

    def airports():
        a = min(now - timedelta(hours=7, minutes=10), d0 + timedelta(hours=11, minutes=45))
        got = network(T.E.get, a, now)
        v = np.array([seen(TT, reports(TT, got.get(k, [])), now) for k in T.AIR], float)
        return {k: v[:, i] for i, k in enumerate(TT.SEEN)}

    def shortrange():
        end = clock() + timedelta(minutes=cfg()["run"]["wait_min"])
        h, due = hrrr_run(T, d0, now), now.hour - (1 if now.minute >= 20 else 2)
        while wait and (h is None or h < due) and clock() < end:           # NOAA's last file lands within minutes of the moment
            sleep(cfg()["run"]["wait_s"])
            h = hrrr_run(T, d0, max(now, clock()))
        if h is None:
            raise LookupError("hrrr")
        out = {f"{n}_{k}": v for k, v in hrrr(T, d0, h).items()}
        if n:
            before = before_of(d0, n)
            b = hrrr_run(T, d0, before, max(now, clock()))
            if b is None:
                raise LookupError("hrrr before")
            out |= {f"{n - 1}_{k}": v for k, v in (hrrr(T, d0, b) if b != h else {k[2:]: v for k, v in out.items()}).items()}
        return out
    for s, fn in (("blend", blend), ("radar", radar), ("airports", airports), ("hrrr", shortrange)):
        got = tried(s, fn)
        if got is None:
            continue
        why.pop(s, None)
        if s == "airports":
            obs = got
        else:
            raw |= got
    return raw, obs, why


def before_of(d0: datetime, n: int) -> datetime:
    """The moment before this one: the first is 6:15 am in New York."""
    M = cfg()["moments"]
    if n == 1:
        return E._local(d0 + timedelta(hours=12), "06:15")
    h, m = map(int, M[n - 1].split(":"))
    return d0 + timedelta(hours=h, minutes=m)


def columns(T, TT, P: Places, raw: dict, obs: dict, n: int, now: datetime) -> dict:
    """Every column of the test's table at every place, without the Weather Service's (a rival) and the weight it didn't choose; unknown where its source didn't come."""
    ix, km = TT.neighbours()
    z = raw
    if f"{n}_b_run" not in raw:
        return {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        x = TT.columns_of(z, n, now, obs, ix, km, P.ground)
    return {k: np.asarray(v, float) for k, v in x.items() if not k.startswith(("w_", "a_b_"))}


# ----- the formula ---------------------------------------------------------------------------------------------------------------
def names(q: str, who: str, cols) -> list[str]:
    """town_score.names: which columns a question's code reads ("code"), or the re-taught Blend ("blend")."""
    other = [k for k in RAIN if k != q]
    return [c for c in sorted(cols) if not (any(f"_{o}_" in c for o in other) or q == "high" and ("_rest_" in c or "_next3_" in c)) and (c in ("n", "sun", "z", "dz_m", "dz_b", "valley") or who == "code" or c.startswith("b_"))]


def lay(q: str, C: list[str], X: dict, day: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """The inputs in the test's order: its columns, the season, the place, and for a high the Blend's number."""
    A = X["b_max"] if q == "high" else None
    doy = 2 * math.pi * np.asarray(day, float) / 365.25
    return np.column_stack([*[X[c] - A if A is not None and c.endswith(TEMPS) else X[c] for c in C], np.sin(doy), np.cos(doy), pts, *([A] if A is not None else [])]).astype(np.float32)


def flat(F: np.ndarray, m: np.ndarray, s: np.ndarray) -> np.ndarray:
    F = F.astype(float)
    return np.column_stack([np.ones(len(F)), np.clip(np.where(np.isnan(F), 0, (F - m) / np.where(s > 1e-9, s, 1)), -6, 6)])


def wide(X: dict) -> np.ndarray:
    return np.fmax(np.nan_to_num(X["b_sd"], nan=3.), 1.) ** .5


def fit(q: str, who: str, X: dict, y: np.ndarray, day: np.ndarray, pts: np.ndarray) -> dict:
    """What score.line_high or line_rain and score.trees would learn from these rows, as plain arrays."""
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
    if (p := str(config.ROOT / "study")) not in sys.path:
        sys.path.insert(0, p)
    from rival import logistic
    R, C = json.loads((HOME / "recipe.json").read_text()), names(q, who, X)
    F = lay(q, C, X, day, pts)
    use = np.isfinite(F).any(0)
    F, n, high = F[:, use], X["n"], q == "high"
    G = F.astype(float)
    m, s = np.nanmean(G, 0), np.nanstd(G, 0)
    G = flat(F, m, s)
    W, Q = np.full((6, G.shape[1]), np.nan), np.full((6, 3), np.nan)
    t = y - X["b_max"] if high else y
    for k in range(6):
        i = np.flatnonzero(n == k if high else abs(n - k) <= 1)
        if not (n == k).any():
            continue
        if high:
            W[k] = np.linalg.solve(G[i].T @ G[i] + R["ridge"] * np.eye(G.shape[1]), G[i].T @ t[i])
            Q[k] = np.quantile((t[i] - G[i] @ W[k]) / wide(X)[i], QS)
        else:
            W[k] = logistic(G[i], y[i], R["ridge"])
    del G
    k = dict(R["trees"]["high" if high else "rain"], early_stopping=False, random_state=1)
    made = [HistGradientBoostingRegressor(loss="quantile", quantile=v, **k).fit(F, t) for v in QS] if high else [HistGradientBoostingClassifier(**k).fit(F, y)]
    out = {"cols": np.array(C), "use": use, "mean": m, "std": s, "w": W, "q": Q, "share": np.array(R["share"][q])}
    for i, g in enumerate(made):
        out |= {f"t{i}_{a}": v for a, v in grown(g).items()}
    return out


def grown(g) -> dict:
    """scikit-learn's trees as arrays: node after node, each tree's root by number."""
    T = [p[0].nodes for p in g._predictors]
    at = np.cumsum([0, *[len(t) for t in T]])
    N = np.concatenate(T)
    move = np.repeat(at[:-1], [len(t) for t in T])
    return {"root": at[:-1].astype("i4"), "base": np.asarray(g._baseline_prediction, float).ravel()[:1], "col": N["feature_idx"].astype("i2"), "cut": N["num_threshold"], "none_left": N["missing_go_to_left"].astype(bool),
            "left": (N["left"] + move).astype("i4"), "right": (N["right"] + move).astype("i4"), "leaf": N["is_leaf"].astype(bool), "value": N["value"]}


def climb(t: dict, F: np.ndarray) -> np.ndarray:
    """The trees' sum for every row."""
    F, out, rows = F.astype(float), np.full(len(F), float(t["base"][0])), np.arange(len(F))
    for r in t["root"]:
        at = np.full(len(F), r)
        while (go := ~t["leaf"][at]).any():
            v = F[rows[go], t["col"][at[go]]]
            left = np.where(np.isnan(v), t["none_left"][at[go]], v <= t["cut"][at[go]])
            at[go] = np.where(left, t["left"][at[go]], t["right"][at[go]])
        out += t["value"][at]
    return out


def say(q: str, M: dict, X: dict, day: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """The taught code's numbers: a chance, or a high's three points in °F, before the ranges are fixed (`stretched`)."""
    F = lay(q, M["cols"].tolist(), X, day, pts)[:, M["use"]]
    G, n, share = flat(F, M["mean"], M["std"]), X["n"].astype(int), float(M["share"])
    line = (G * M["w"][n]).sum(1)
    trees = [climb({k.split("_", 1)[1]: v for k, v in M.items() if k.startswith(f"t{i}_")}, F) for i in range(3 if q == "high" else 1)]
    sig = lambda v: 1 / (1 + np.exp(-v))      # noqa: E731
    if q != "high":
        return share * sig(trees[0]) + (1 - share) * sig(np.clip(line, -30, 30))
    A = X["b_max"]
    return np.sort(share * (A[:, None] + np.column_stack(trees)) + (1 - share) * ((A + line)[:, None] + wide(X)[:, None] * M["q"][n]), 1)


# ----- the ranges, by kind of ground (rule 4) ------------------------------------------------------------------------------------
def widen(v: np.ndarray, y: np.ndarray, ground: np.ndarray, floor: np.ndarray) -> dict:
    """{kind of ground: [shift, stretch]} from past highs at towns the code never learned from: in valleys the middle miss is taken out, and a range is widened just until
    `inside` of the highs fall in it. Never narrowed. Plain ground with nothing wrong gets [0, 1]."""
    c, out = cfg()["stretch"], {}
    for g, name in enumerate(GROUND):
        i = np.flatnonzero((ground == g) & np.isfinite(y) & np.isfinite(v).all(1))
        out[name] = [0.0, 1.0]
        if len(i) < c["least_rows"]:
            continue
        shift = float(np.median(y[i] - np.maximum(v[i, 1], floor[i]))) if name == "valley" else 0.0
        for s in np.arange(1, c["most"] + .001, .02):
            w = np.maximum(stretched(v[i], np.zeros(len(i), int), {GROUND[0]: [shift, s]}), floor[i][:, None])
            if ((y[i] >= w[:, 0]) & (y[i] <= w[:, 2])).mean() >= c["inside"]:
                break
        out[name] = [round(shift, 2), round(float(s), 2)]
    return out


def stretched(v: np.ndarray, ground: np.ndarray, S: dict) -> np.ndarray:
    a = np.array([S.get(g, [0., 1.]) for g in GROUND])[ground]
    mid = v[:, 1] + a[:, 0]
    return np.column_stack([mid - (v[:, 1] - v[:, 0]) * a[:, 1], mid, mid + (v[:, 2] - v[:, 1]) * a[:, 1]])


# ----- wrong units (JC-FE-1's rule) --------------------------------------------------------------------------------------------------
PAIRS = {"a_a_boff": ("airports", "blend"), "a_a_hoff": ("airports", "hrrr"), "h_left": ("hrrr", "blend")}      # three sources' temperatures, two at a time
WATER = ("h_rest_in", "r_4", "r_mm", "a_a_rain6")            # beside the Blend's chance for the rest of the day


def wet(c: str) -> bool:
    return source(c) == "radar" or "_rest_" in c or "_next3_" in c or c.startswith(("a_a_rain", "a_a_wx"))


def gist(X: dict) -> dict[str, float]:
    """One number a column for a whole moment, over the places that teach: the average distance between two sources' temperatures, or the logarithm of an average size.
    Rain is only held beside the Blend's chance: a very dry day looks like a wrong unit in every source at once, and a wrong unit is one only that source sees."""
    out = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for c, v in X.items():
            if c in PAIRS:
                out[c] = float(np.nanmean(v - X["b_left"])) if c == "h_left" else float(np.nanmean(v))
            elif source(c) and not wet(c) and not (c.endswith(TEMPS) or c in ("b_max", "h1_left", "a_near_off", "b_run", "h_run")):
                out[c] = float(np.log(np.nanmean(np.abs(v)) + 1e-3))
        if "b_rest_any" in X:
            size = lambda c: float(np.log(np.nanmean(np.abs(X[c])) + 1e-3))      # noqa: E731
            out |= {f"{c} beside the Blend": size(c) - size("b_rest_any") for c in WATER if c in X}
    return {k: v for k, v in out.items() if math.isfinite(v)}


def accepted(day: date) -> dict[str, str]:
    """{source: the first day its new numbers count as normal}, for a source that truly changed (config `odd.accepted`; ops/runbook.md R12), as known on `day`."""
    got = {s: date.fromisoformat(str(d)).isoformat() for s, d in (cfg()["odd"].get("accepted") or {}).items()}
    if unknown := set(got) - set(SAID):
        raise ValueError(f"config/sameday.yaml, odd.accepted: no source is called {', '.join(sorted(unknown))}")
    return {s: d for s, d in got.items() if d <= day.isoformat()}


def held(L: dict, about: dict, day: date) -> dict:
    """A lesson's limits without those of a source accepted since that lesson: they are its old numbers'."""
    new = {s for s, d in accepted(day).items() if (about.get("accepted") or {}).get(s) != d}
    return {k: v for k, v in L.items() if not new & set(sources(k[1]))}


def limits(T: dict, new: dict | None = None) -> dict:
    """{(moment, column): (lowest, highest)} of `gist` over every day it learned from. Days within `near_out` of one a source was out of don't count for that source, unless there
    are no others: a fault that lasts slips through now and then, and one slip must not make the next ones look normal.
    `new` (`accepted`): what such a source did before its day is forgotten, and it has no limits until `accepted_days` days since are learned."""
    got: dict = {}
    since = {s: date.fromisoformat(d).toordinal() for s, d in (new or {}).items()}
    order = np.lexsort((T["day"], T["X"]["n"]))
    key = T["X"]["n"][order] * 1e7 + T["day"][order]
    parts = [k for k in np.split(order, np.flatnonzero(np.diff(key)) + 1) if len(k)]
    G = [(int(T["X"]["n"][k[0]]), int(T["day"][k[0]]), {c: v[k] for c, v in T["X"].items()}) for k in parts]
    out = {(n, d): {s for s in SAID if all(np.isnan(v).all() for c, v in x.items() if source(c) == s and not (n == 0 and c.startswith("h1_")))} for n, d, x in G}
    bad = {s: {d for (_, d), lost in out.items() if s in lost} for s in SAID}
    for n, d, x in G:
        for c, v in gist(x).items():
            if d < max((since.get(s, 0) for s in sources(c)), default=0):
                continue
            doubt = any(abs(d - q) <= cfg()["odd"]["near_out"] and q >= since.get(s, 0) for s in sources(c) for q in bad[s])
            got.setdefault((n, c), ([], []))[doubt].append(v)
    return {k: (min(v or w), max(v or w)) for k, (v, w) in got.items() if len(v) + len(w) >= cfg()["odd"]["accepted_days"] or not since.keys() & set(sources(k[1]))}


def sources(c: str) -> tuple[str, ...]:
    return PAIRS.get(c) or ((source(c.split()[0]), "blend") if " " in c else (source(c),))


def odd(X: dict, n: int, L: dict) -> dict[str, str]:
    """{source: why} for the moment. Of the three pairs of temperatures, a wrong source is in two; where only one pair is off, neither is believed. Rain that is off beside the Blend names
    the source, unless most of them are: then it is the Blend."""
    c, seen_, out = cfg()["odd"], {}, {}
    for k, v in gist(X).items():
        if (n, k) in L:
            a, b = L[n, k]
            room = c["degrees_f"] if k in PAIRS else math.log(c["factor_rain" if " " in k else "factor"])
            if not a - room <= v <= b + room:
                seen_[k] = True
    pairs = [PAIRS[k] for k in seen_ if k in PAIRS]
    twice = {s for p in pairs for s in p if sum(s in q for q in pairs) > 1}
    for s in twice if len(pairs) == 2 else {s for p in pairs for s in p}:
        out[s] = f"{SAID[s]}: its temperatures look wrong"
    beside = [k for k in seen_ if " " in k]
    if len(beside) > len(WATER) / 2:
        out.setdefault("blend", "the Blend: its chance of rain looks wrong")
        beside = []
    for k in [*beside, *[k for k in seen_ if k not in PAIRS and " " not in k]]:
        s = source(k.split()[0])
        out.setdefault(s, f"{SAID[s]}: its numbers look wrong ({k})")
    return out


# ----- one moment ----------------------------------------------------------------------------------------------------------------
def clash(rest: np.ndarray, next3: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """The two chances made to agree (rule 5): at the last moment both are about the same three hours, so they are one number, their mean; before it the shorter never exceeds the longer."""
    if n == len(cfg()["moments"]) - 1:
        m = (rest + next3) / 2
        return m, m
    return rest, np.minimum(next3, rest)


def speak(M: dict, X: dict, P_rows: dict, n: int, day: int, pts: np.ndarray, ground: np.ndarray, gone: dict) -> tuple[dict, dict]:
    """({question: the code's numbers, one row per place it was asked for}, {question: why it says nothing}). `P_rows`: {question: places}. °F and shares."""
    V, why = {}, {}
    for q in KINDS:
        i = P_rows[q]
        V[q] = np.full((len(i), 3) if q == "high" else len(i), np.nan)
        if gone:
            why[q] = "; ".join(f"{SAID[s]}: {w}" if not w.startswith(SAID[s]) else w for s, w in sorted(gone.items()))
        elif q not in M:
            why[q] = "it hasn't been taught this"
        else:
            x = {c: v[i] for c, v in X.items()}
            x |= {c: np.full(len(i), np.nan) for c in M[q]["cols"].tolist() if c not in x}
            ok = np.isfinite(x["b_max"]) & (np.isfinite(x[f"b_{q}_max"]) if q != "high" else True)
            if ok.any():
                V[q][ok] = say(q, M[q], {c: v[ok] for c, v in x.items()}, np.full(int(ok.sum()), day), pts[i][ok])
    return V, why


def sane(v, mid: float) -> bool:
    c = cfg()["odd"]
    return bool(np.isfinite(v).all() and c["spread_f"][0] <= v[2] - v[0] <= c["spread_f"][1] and abs(v[1] - mid) <= c["from_blend_f"])


def his(now: datetime, doc: dict | None, root=None) -> tuple[list[dict], list[str]]:
    """"""
    had, out, bad = (doc or {}).get("places") or [], [], []
    from bb import townlive
    for p in E.his(now, root):
        g = next((q["ground_m"] for q in had if engine._km(p["lat"], p["lon"], q["lat"], q["lon"]) < .05), None)
        try:
            out.append(p | {"ground_m": g or townlive.ground(p["lat"], p["lon"])})
        except Exception as e:  # noqa: BLE001 - one place never costs the others
            bad.append(f"{p['name']}: no ground height ({type(e).__name__})")
    return out, bad


def model(names_: list[str], s, tip) -> dict | None:
    """The newest lesson: {"about", "limits", "stretch", a question: its arrays, "blend <question>": the re-taught Blend's}."""
    files = sorted(n for n in names_ if n.startswith("model/"))
    return opened(s.read(files[-1:], tip)[files[-1]]) if files else None


def opened(b: bytes) -> dict:
    z, out = E.unpack(b), {}
    for k, v in z.items():
        q, _, f = k.partition("|")
        if f:
            out.setdefault(q, {})[f] = v
        else:
            out[q] = json.loads(str(v))
    lim: dict = {}
    for k, v in out["limits"].items():
        a, n, c = k.split("|")
        lim.setdefault(a, {})[int(n), c] = tuple(v)
    out["limits"] = lim
    return out


def closed(M: dict) -> bytes:
    out = {}
    for q, v in M.items():
        if q == "limits":
            out[q] = np.array(json.dumps({f"{a}|{n}|{c}": list(w) for a, L in v.items() for (n, c), w in L.items()}))
        elif q in ("about", "stretch"):
            out[q] = np.array(json.dumps(v))
        else:
            out |= {f"{q}|{k}": w for k, w in v.items()}
    return E.pack(out)


def stale(M: dict | None, day: date) -> str | None:
    c = cfg()["run"]
    if M is None:
        return "it hasn't been taught yet"
    if (day - date.fromisoformat(M["about"]["day"])).days > c["model_days"]:
        return "it was last taught too long ago"
    if (day - date.fromisoformat(M["about"]["newest"])).days > c["taught_within"]:
        return "it has learned nothing new for too long"
    return None


def first_moment(now: datetime) -> int | None:
    """0 in the hour it was taught in, None once that has passed. Before it, the numbers would be about other hours than the test's, and the newest Blend has none for its own hour."""
    a = E._local(now, cfg()["first_from"])
    if now < a:
        raise RuntimeError(f"too early: the first moment starts at {cfg()['first_from']} in New York (python -m bb.samedayrun ready)")
    return 0 if now <= a + timedelta(minutes=int(cfg()["latest_min"])) else None


def ready(clock=lambda: datetime.now(UTC), sleep=time.sleep) -> str:
    """Waits for the first moment's hour, up to `first_wait_min` a call: "ready" or "again"."""
    left = (E._local(clock(), cfg()["first_from"]) - clock()).total_seconds()
    most = 60 * float(cfg()["run"]["first_wait_min"])
    if left > 0:
        sleep(min(left + 1, most))
    return "ready" if left <= most else "again"


def moment(n: int | None = None, now: datetime | None = None, save: bool = True, fronts=None, lessons=None, root=None) -> dict:
    """`now`: a past moment, for practice; nothing posted later is read."""
    t0, practice = time.monotonic(), now is not None
    now = (now or datetime.now(UTC)).replace(second=0, microsecond=0)
    n = samedaybeside.which(now) if n is None else n
    if n == 0:
        n = first_moment(now)
    if n is None:
        return {"done": "not one of the six moments"}
    front, s = fronts or fronts_(), lessons or store()
    d0, tip = now.date(), s.tip()
    there = front.names(f"today/{d0:%Y%m%d}-")
    if save and sameday.name(d0, n) in there:
        return {"done": f"moment {n} of {d0} is already saved"}
    first_ = f"said/{d0:%Y%m%d}-{n}.json"
    if save and tip and first_ in s.names("said/", tip):           # an earlier try saved its inputs and stopped there: the very numbers it made go out now
        b = s.read([first_], tip)[first_]
        front.add({sameday.name(d0, n): b}, f"Today's numbers, moment {n} of {d0:%d %b %Y}")
        return json.loads(b)
    M = model(s.names("model/", tip) if tip else [], s, tip)
    if w := stale(M, d0):
        return {"done": f"nothing made: {w}"}
    modules()
    had = json.loads(front.read(there[-1:])[there[-1]]) if there else None
    mine, bad = his(now, had, root)
    P = Places(mine)
    T, TT = aim(P)
    raw, obs, gone = pull(T, TT, n, now, wait=not practice, clock=(lambda: now) if practice else lambda: datetime.now(UTC))
    if "airports" not in gone and np.isfinite(obs["t"]).sum() < cfg()["run"]["least_airports"] * M["about"]["airports"]:
        gone["airports"] = f"only {int(np.isfinite(obs['t']).sum())} of about {M['about']['airports']} reported"
    X = columns(T, TT, P, raw, obs, n, now)
    pts, ground, strange = np.array(P.pts), ground_of(P.ground["z"], P.ground["valley"]), {}
    if X and not gone:
        for a in ("town", "spot"):
            i = P.rows[a][P.teach[a]]
            strange |= odd({c: v[i] for c, v in X.items()}, n, held(M["limits"][a], M["about"], d0))
        gone |= strange
    rows = {q: np.concatenate([P.rows[SETS[q]], P.mine]) for q in KINDS}
    if not X:
        gone.setdefault("blend", "not posted in time")
        X = {"b_max": np.full(len(pts), np.nan), "n": np.full(len(pts), float(n))}
    V, why = speak({q: M[q] for q in KINDS}, X, rows, n, d0.toordinal(), pts, ground, gone)
    B, _ = speak({q: M[f"blend {q}"] for q in KINDS}, X, rows, n, d0.toordinal(), pts, ground, gone)
    plain = V["high"]
    V["high"] = stretched(plain, ground[rows["high"]], M["stretch"])
    if not {"rest", "next3"} & set(why):
        V["rest"], V["next3"] = clash(V["rest"], V["next3"], n)
    H = {"rest": (now.replace(minute=0) + timedelta(hours=1), datetime(d0.year, d0.month, d0.day, tzinfo=UTC) + timedelta(days=1))}
    H["next3"] = (H["rest"][0], H["rest"][0] + timedelta(hours=3))
    places, k0 = [], {q: len(P.rows[SETS[q]]) for q in KINDS}
    for j, p in enumerate(mine):
        r = {"name": p["name"], "lat": p["lat"], "lon": p["lon"], "ground": GROUND[ground[P.mine[j]]], "ground_m": p["ground_m"]}
        h = V["high"][k0["high"] + j]
        if "high" not in why:
            r |= {"high": [round(float(v), 2) for v in E.K(h)]} if sane(h, X["b_max"][P.mine[j]]) else {"why": {"high": "its own number made no sense"}}
        r |= {q: round(float(v), 4) for q in RAIN if q not in why and 0 <= (v := V[q][k0[q] + j]) <= 1}
        places.append(r)
    t = lambda x: x.strftime("%Y-%m-%dT%H:%M:%SZ")      # noqa: E731
    out = {"v": 1, "day": d0.isoformat(), "moment": n, "at": t(now), "made": t(now if practice else datetime.now(UTC)), "taught": M["about"]["day"], "hours": {q: [t(v) for v in H[q]] for q in RAIN},
           "hrrr_run": int(raw[f"{n}_h_run"]) if f"{n}_h_run" in raw else None, "blend_run": int(raw[f"{n}_b_run"]) if f"{n}_b_run" in raw else None, "missing": {k: v for k, v in gone.items() if k not in strange},
           "wrong": sorted(strange), "why": why, "gaps": bad, "seconds": round(time.monotonic() - t0), "places": places}
    files = {f"rows/{d0:%Y%m%d}-{n}.npz.xz": E.pack(kept(P, X, V, B, plain, k0, n, now.hour, d0, set(strange)))}
    if save:                    # the inputs first: numbers without them could never be scored or learned from, and nobody would notice
        b = json.dumps(out, indent=1).encode()
        s.add(files | {first_: b}, f"Moment {n} of {d0:%d %b %Y}")
        front.add({sameday.name(d0, n): b}, f"Today's numbers, moment {n} of {d0:%d %b %Y}")
    else:
        for name, b in (files | {sameday.name(d0, n): json.dumps(out, indent=1).encode()}).items():
            (E.WORK / "kept" / name).parent.mkdir(parents=True, exist_ok=True)
            (E.WORK / "kept" / name).write_bytes(b)
    return out | {"seconds": round(time.monotonic() - t0)}


def kept(P: Places, X: dict, V: dict, B: dict, plain: np.ndarray, k0: dict, n: int, hour: int, d0: date, wrong: set[str]) -> dict:
    """A moment's rows for later: the inputs where it learns, and what was said where it doesn't. A source called wrong is left out of what is learned."""
    out = {"day": np.array(d0.toordinal()), "n": np.array(n), "hour": np.array(hour)}
    for a in ("town", "spot"):
        i = P.rows[a][P.teach[a]]
        cols = [c for c in sorted(X) if a == "spot" or "_rest_" not in c and "_next3_" not in c]
        v = np.array([np.full(len(i), np.nan) if wrong & {source(c), *(["blend"] if c.startswith("a_a_") and c.endswith(("off", "sofar")) else [])} else np.round(X[c][i], 3) for c in cols], "f4")
        out |= {f"{a}_cols": np.array(cols), f"{a}_X": v}
    town = P.rows["town"][~P.teach["town"]]
    out |= {"mid": np.round(X["b_max"][P.rows["town"]], 2).astype("f4"), "high_plain": np.round(plain[town], 2).astype("f4"), "high_code": np.round(V["high"][town], 2).astype("f4"), "high_blend": np.round(B["high"][town], 2).astype("f4")}
    spot = ~P.teach["spot"]
    for q in RAIN:
        out |= {f"{q}_code": np.round(V[q][:k0[q]][spot], 4).astype("f4"), f"{q}_blend": np.round(B[q][:k0[q]][spot], 4).astype("f4")}
    return out


# ----- what happened ---------------------------------------------------------------------------------------------------------------
def gauge(R: list[dict], first: datetime, hours: int) -> np.ndarray:
    """Inches in each clock hour from `first`, one airport: the fullest report of the hour, as town_table.one reads it."""
    out = np.full(hours, np.nan)
    for r in R:
        e = (r["t"] + timedelta(minutes=9)).replace(minute=0) + timedelta(hours=r["t"].minute < 51)
        i = int((e - first).total_seconds() // 3600)
        if 0 <= i < hours and r["p"] is not None:
            out[i] = np.fmax(out[i], r["p"])
    return out


def rained(hours: np.ndarray, hour: int) -> dict[str, np.ndarray]:
    """0 or 1 for the rest of the day and the next three hours after a moment in this hour. `hours`: place x clock hour, the first ending at 00Z of the day."""
    out = {}
    for q, e in (("rest", 23 - hour), ("next3", 3)):
        w = hours[:, hour + 2:hour + 2 + e]
        out[q] = np.where(np.isfinite(w).sum(1) >= .85 * e, (np.nansum(w, 1) >= .0095).astype(float), np.nan)
    return out


def formula(T, d0: datetime, M: list[datetime], pts: list, G: dict) -> dict[int, np.ndarray]:
    """{moment: the high a question about today would have got from Bluebird's town formula (bb/townlive.py), °F}: the newest American and European members and Blend percentiles out by then."""
    X, kept_, old = T.E, {}, (T.E.PTS, T.E.LEADS)
    X.PTS, X.LEADS = pts, ()
    X.IDX.clear()
    near, X.nearest = X.nearest, everywhere(pts)
    par = json.loads((config.ROOT / "config" / "town_temp_fit.json").read_text())["max"]

    def newest(kind, now, starts, read):
        for h in starts:
            if (kind, h) not in kept_:
                try:
                    kept_[kind, h] = read(h)
                except Exception as e:  # noqa: BLE001 - an older run stands in
                    kept_[kind, h] = (None, f"{type(e).__name__}: {e}")
            t, v = kept_[kind, h]
            if t is not None and t <= now:
                return h, v
        raise LookupError(kind)
    far = datetime(2100, 1, 1, tzinfo=UTC)

    def members(src):
        def read(h):
            init, W = d0 + timedelta(hours=h), {("high", 0): (12 - h, 30 - h)}
            from bb import ens
            if src == "gefs":
                t = X.posted(ens.url("gefs", init, 30 - h, ens._src("gefs")["members"][-1]))
                return t, X.gefs(init, far, W, {}, "x")["x_high_0"]
            t = X.posted(ens.url("ecmwf", init, 30 - h, base=X.P.ECM).replace(".grib2", ".index"))
            was, X.L.ec_posted = X.L.ec_posted, lambda *a: init
            try:
                return t, X.ecmwf(init, far, W)["ec_high_0"]
            finally:
                X.L.ec_posted = was
        return read

    def percent(h):
        r, f = d0 + timedelta(hours=h), 30 - h
        u = f"{X.NBM}/blend.{r:%Y%m%d}/{r:%H}/qmd/blend.t{r:%H}z.qmd.f{f:03d}.co.grib2"
        t, ix = X.posted(u), X.index(u)
        e = {q: next(e for e in ix if e.var == "TMP" and e.forecast.startswith(f"{12 - h}-{f} hour max") and e.extra.startswith(f"{q}% level")) for q in (10, 50, 90)}
        return t, X.many([(q, u, v.range_header()) for q, v in e.items()])
    out = {}
    try:
        for n, now in enumerate(M):
            a, gm = newest("gefs", now, (12, 6, 0, -6), members("gefs"))
            b, em = newest("ec", now, (12, 0, -12), members("ec"))
            _, w = newest("blend", now, (12, 6, 0), percent)
            S = [np.asarray(v, float) for v in (gm, em)]
            mean = np.mean([np.nanmean(m, 0) for m in S], 0)
            var = np.mean([np.nanvar(m, 0) + (np.nanmean(m, 0) - mean) ** 2 for m in S], 0)
            N = len(pts)
            t = {"mbar": mean, "msd": np.sqrt(var), "n50": w[50].astype(float), "nsd": (w[90] - w[10]).astype(float) / 2.563, "rng": np.full(N, 10.), "lead": np.full(N, (12 - max(a, b) + 12) / 24),
                 "doy": np.full(N, float((d0 + timedelta(days=1)).timetuple().tm_yday)), "dz_m": G["dz_m"], "dz_b": G["dz_b"], "valley": np.maximum(G["valley"], 0)}
            D, W_, names_ = towntemp.design(t, "max")
            terms = dict(zip(par["names"], par["par"]))
            mu, _ = towntemp.curve(np.array([terms[k] for k in names_]), D, W_)
            out[n] = E.F(mu)
    finally:
        X.PTS, X.LEADS, X.nearest = old[0], old[1], near
        X.IDX.clear()
    return out


def everywhere(pts):
    """The nearest gridpoint on either kind of grid: the Blend's, or a plain one of latitudes and longitudes (the ensembles')."""
    def at(msg, key):
        import eccodes
        g = eccodes.codes_new_from_message(msg)
        try:
            if eccodes.codes_get(g, "gridType") == "lambert":
                return lambert(msg, pts)
            k = lambda n: eccodes.codes_get(g, n)      # noqa: E731
            if k("gridType") != "regular_ll" or k("iScansNegatively") or k("alternativeRowScanning"):
                raise ValueError("an unknown grid")
            a, nx, ny = np.array(pts, float), k("Ni"), k("Nj")
            j = np.rint((a[:, 0] - k("latitudeOfFirstGridPointInDegrees")) / (k("jDirectionIncrementInDegrees") * (1 if k("jScansPositively") else -1))).astype(int)
            i = np.rint((a[:, 1] - k("longitudeOfFirstGridPointInDegrees")) % 360 / k("iDirectionIncrementInDegrees")).astype(int) % nx
            return np.clip(j, 0, ny - 1) * nx + i
        finally:
            eccodes.codes_release(g)
    return at


def settled(R: dict[int, dict], P: Places, obs: np.ndarray, hours: np.ndarray, now_: dict, form: dict, off: np.ndarray) -> dict:
    """A day's outcomes for its lessons, and everyone's summed misses where the code never learned. `R`: {moment: its saved rows}; `obs`: volunteers' readings, the day and the next;
    `now_`: the Weather Service's grid at each moment; `form`: the town formula's highs; `off`: the towns that write highs on the wrong date."""
    d0 = date.fromordinal(int(next(iter(R.values()))["day"]))
    mid = R[min(R)]["mid"].astype(float)
    town = P.rows["town"]
    pts = np.array(P.pts)[town]
    o = E.outcome(None, "high", obs, d0, d0, (None, None), mid, lambda e: E.strays(e, pts))
    out, g = {"day": np.array(d0.toordinal()), "mid": mid.astype("f4"), "y_high": o["y"].astype("f4"), "floor": o["floor"].astype("f4"), "moments": np.array(sorted(R))}, ground_of(P.ground["z"], P.ground["valley"])
    rest, spot, S = ~P.teach["town"], ~P.teach["spot"], {}
    of_range = (P.role == 1)[rest]
    for n, r in R.items():
        y = rained(hours, int(r["hour"]))
        out |= {f"y_{q}_{n}": v.astype("f4") for q, v in y.items()}
        out[f"range_{n}"] = r["high_plain"][of_range]
        k = ~of_range & ~off[rest]
        hold = lambda v, k=k: np.maximum(v.T, o["floor"][rest][k]).T      # noqa: E731
        w = now_.get(f"{n}_w_max")
        said = {"code": r["high_code"][k], "blend": r["high_blend"][k], "now": E.F(w)[town][rest][k] if w is not None else np.full(int(k.sum()), np.nan), "formula": form[n][town][rest][k] if n in form else np.full(int(k.sum()), np.nan)}
        S[f"high_{n}"] = high_marks({a: hold(v.astype(float)) for a, v in said.items()}, o["y"][rest][k], g[town][rest][k])
        w = now_.get(f"{n}_w_pop")
        for q in RAIN:
            said = {"code": r[f"{q}_code"], "blend": r[f"{q}_blend"]} | ({"now": w[P.rows["spot"]][spot]} if q == "rest" and w is not None else {})
            S[f"{q}_{n}"] = rain_marks({a: v.astype(float) for a, v in said.items()}, y[q][spot], g[P.rows["spot"]][spot])
    return out | {"marks": np.array(json.dumps(S))}


def pinball(v: np.ndarray, y: np.ndarray) -> np.ndarray:
    e = y[:, None] - v
    return np.maximum(QS * e, (QS - 1) * e).mean(1)


def high_marks(said: dict, y: np.ndarray, g: np.ndarray) -> dict:
    """{kind of ground: {n, asked, code and blend (score of the three points), each one's distance in °F, how many inside its range}} where all four spoke."""
    one = lambda v: v if v.ndim == 1 else v[:, 1]          # noqa: E731
    known, all_, out = np.isfinite(y), np.isfinite(y) & np.all([np.isfinite(one(v)) for v in said.values()], 0), {}
    for i, name in enumerate(GROUND):
        k = all_ & (g == i)
        out[name] = {"asked": int((known & (g == i)).sum()), "n": int(k.sum())}
        if k.any():
            out[name] |= {a: round(float(pinball(said[a][k], y[k]).sum()), 3) for a in ("code", "blend")} | {f"{a}_off": round(float(np.abs(one(v)[k] - y[k]).sum()), 2) for a, v in said.items()}
            out[name]["inside"] = int(((y[k] >= said["code"][k, 0]) & (y[k] <= said["code"][k, 2])).sum())
    return out


def rain_marks(said: dict, y: np.ndarray, g: np.ndarray) -> dict:
    known, all_, out = np.isfinite(y), np.isfinite(y) & np.all([np.isfinite(v) for v in said.values()], 0), {}
    for i, name in enumerate(GROUND):
        k = all_ & (g == i)
        out[name] = {"asked": int((known & (g == i)).sum()), "n": int(k.sum())}
        if k.any():
            out[name] |= {a: round(float(((v[k] - y[k]) ** 2).sum()), 4) for a, v in said.items()}
            b = np.minimum((said["code"][k] * 10).astype(int), 9)
            out[name]["said"] = [[int((b == j).sum()), round(float(said["code"][k][b == j].sum()), 3), int(y[k][b == j].sum())] for j in range(10)]
    return out


def settle(now: datetime | None = None, save: bool = True, s=None) -> str:
    """The outcomes of every saved day old enough, a file each. One day failing is tried again tomorrow."""
    now, s = now or datetime.now(UTC), s or store()
    tip = s.tip()
    names_ = s.names("", tip) if tip else []
    old = f"{now.date() - timedelta(days=int(cfg()['run']['settle_days'])):%Y%m%d}"
    due = sorted({n[5:13] for n in names_ if n.startswith("rows/") and n[5:13] <= old and f"taught/{n[5:13]}.npz.xz" not in names_})
    done, bad = [], []
    if due:
        modules()
        P = Places([])
        T, TT = aim(P)
        towns = towntemp.places()
        ids = [towns[i]["id"] for i in P.town]
        off = E.misdated(ids)
    for d in due:
        try:
            files = [n for n in names_ if n.startswith(f"rows/{d}-")]
            R = {int(n[14]): E.unpack(b) for n, b in s.read(files, tip).items()}
            d0 = datetime.strptime(d, "%Y%m%d").replace(tzinfo=UTC)
            M = [before_of(d0, 1), *[before_of(d0, n) for n in range(2, len(cfg()["moments"]) + 1)]]
            got = network(T.E.get, d0 + timedelta(hours=9), d0 + timedelta(hours=24, minutes=10))
            hours = np.array([gauge(reports(TT, got.get(k, [])), d0, 25) for k in P.spots])
            X = settled(R, P, E.readings(ids, d0.date(), d0.date() + timedelta(days=1)), hours, T.official(d0, M), formula(T, d0, M, P.pts, {k: v[:len(P.pts)] for k, v in P.ground.items()}), off)
            b = {f"taught/{d}.npz.xz": E.pack(X)}
            if save:
                s.add(b, f"What happened on {d0:%d %b %Y}")
            else:
                (E.WORK / "kept/taught").mkdir(parents=True, exist_ok=True)
                (E.WORK / "kept" / next(iter(b))).write_bytes(b[f"taught/{d}.npz.xz"])
            done.append(d)
        except Exception as e:  # noqa: BLE001
            bad.append(f"{d}: {type(e).__name__}: {str(e)[:120]}")
    return f"{len(done)} days settled" + (f"; not {'; '.join(bad)}" if bad else "")


# ----- the lesson --------------------------------------------------------------------------------------------------------------------
def lessons(files: dict[str, bytes], day: date) -> tuple[dict, dict, dict]:
    """({"town" and "spot": rows}, {"day", "y", "mid"}: every town's highs so far, the past highs that say how wide a range must be), all from days over `gap_days` before `day`."""
    last, towns, S, R = day.toordinal() - cfg()["run"]["gap_days"], len(towntemp.places()), spots(), roles()
    T, wide_ = {}, []
    z = {n[5:-7]: E.unpack(b) for n, b in files.items() if n.startswith("base/")}
    parts = {a: [{"X": dict(zip(z[a]["cols"].tolist(), z[a]["X"])), **{k: z[a][k] for k in z[a] if k not in ("cols", "X")}}] for a in ("town", "spot")}
    H = {int(d): (z["highs"]["y"][i], z["highs"]["mid"][i]) for i, d in enumerate(z["highs"]["day"])}
    wide_.append({k: z["ranges"][k] for k in ("v", "y", "floor", "ground", "day")})
    of = {"town": np.array(R["teach"]), "spot": np.flatnonzero([s["teach"] for s in S])}
    lots, off = E.lay(towntemp.places()), E.misdated([p["id"] for p in towntemp.places()])
    for n in sorted(files):
        if not n.startswith("taught/"):
            continue
        t, d = E.unpack(files[n]), n[7:15]
        o = int(t["day"])
        y, mid = np.full(towns, np.nan), np.full(towns, np.nan)
        at = np.array([*R["teach"], *R["range"], *R["score"]])
        y[at], mid[at] = t["y_high"], t["mid"]
        H[o] = y, mid
        m = np.isin(at, R["range"]) & ~off[at]
        for k in t["moments"].tolist():
            v = t[f"range_{k}"][~off[R["range"]]]
            wide_.append({"v": v, "y": t["y_high"][m], "floor": t["floor"][m], "ground": ground_of(lots["z"][at[m]], lots["valley"][at[m]]), "day": np.full(len(v), o)})
            r = E.unpack(files[f"rows/{d}-{k}.npz.xz"])
            for a in ("town", "spot"):
                N = len(of[a])
                p = {"X": dict(zip(r[f"{a}_cols"].tolist(), r[f"{a}_X"])), "day": np.full(N, o), "place": of[a]}
                p |= {"y": t["y_high"][:N]} if a == "town" else {f"y_{q}": t[f"y_{q}_{k}"][of[a]] for q in RAIN}
                parts[a].append(p)
    for a, ps in parts.items():
        ps = [{**p, "keep": np.flatnonzero(p["day"] < last)} for p in ps]
        cols = sorted({c for p in ps for c in p["X"]})
        T[a] = {"X": {c: np.concatenate([p["X"][c][p["keep"]] if c in p["X"] else np.full(len(p["keep"]), np.nan, "f4") for p in ps]).astype("f4") for c in cols}}
        T[a] |= {k: np.concatenate([p[k][p["keep"]] for p in ps]) for k in ("day", "place", *(("y",) if a == "town" else ("y_rest", "y_next3")))}
    days = np.arange(min(H), max(H) + 1)
    high, mid = np.full((towns, len(days)), np.nan), np.full((towns, len(days)), np.nan)
    for o, (y, m) in H.items():
        high[:, o - days[0]], mid[:, o - days[0]] = y, m
    W = {k: np.concatenate([w[k] for w in wide_]) for k in ("v", "y", "floor", "ground", "day")}
    k = W["day"] < last
    return T, {"days": days, "high": high, "mid": mid}, {a: v[k] for a, v in W.items()}


def wrong(H: dict, day: date) -> np.ndarray:
    """The towns that seem to write their highs on the wrong date, as known on `day` (bb.enginerun.wrong_dates; rule 3)."""
    none = np.full((len(H["mid"]), 1), np.nan)
    return E.wrong_dates(H["high"], H["mid"], np.hstack([none, H["mid"][:, :-1]]), np.hstack([H["mid"][:, 1:], none]), H["days"], day.toordinal())[0]


def places_of(a: str) -> np.ndarray:
    if a == "town":
        return np.array([(p["lat"], p["lon"]) for p in towntemp.places()])
    T, _ = modules()
    return np.array([T.G["towns"][s["id"]]["town"] for s in spots()])


def lesson(files: dict[str, bytes], day: date) -> dict:
    """The code, taught afresh on everything known by `day`."""
    modules()                  # before `fit` puts study/ on the path: both folders have a pull.py
    T, H, W = lessons(files, day)
    bad = wrong(H, day)
    M: dict = {"limits": {a: limits(t, accepted(day)) for a, t in T.items()}, "stretch": widen(W["v"].astype(float), W["y"].astype(float), W["ground"], W["floor"].astype(float))}
    newest = 0
    for q in KINDS:
        t = T[SETS[q]]
        y = (t["y"] if q == "high" else t[f"y_{q}"]).astype(float)
        ok = np.isfinite(y) & np.isfinite(t["X"]["b_max"]) & (~bad[t["place"]] if q == "high" else np.isfinite(t["X"][f"b_{q}_max"]))
        i = np.flatnonzero(ok)
        newest = max(newest, int(t["day"][i].max()))
        X, p = {c: v[i].astype(float) for c, v in t["X"].items()}, places_of(SETS[q])[t["place"][i]]
        for name, who in ((q, "code"), (f"blend {q}", "blend")):
            M[name] = fit(q, who, X, y[i], t["day"][i], p)
    M["about"] = {"day": day.isoformat(), "newest": date.fromordinal(newest).isoformat(), "days": len(np.unique(T["town"]["day"])), "wrong_dates": int(bad.sum()), "airports": cfg()["run"]["airports"], "accepted": accepted(day)}
    return M


def teach(now: datetime | None = None, again: bool = False, s=None) -> str:
    now, given, s, t0 = now or datetime.now(UTC), s, s or store(), time.monotonic()
    tip = s.tip()
    if tip is None:
        raise SystemExit("nothing to learn from yet (python -m bb.samedayrun first FOLDER)")
    names_ = s.names("", tip)
    had = max((n[6:14] for n in names_ if n.startswith("model/")), default="0")
    if not again and had > f"{now.date() - timedelta(days=int(cfg()['run']['teach_every_days'])):%Y%m%d}":
        return f"taught on {had}, not due"
    if given is None:                       # everything in one download, which a folder that once fetched only names can't do
        from bb.enginestore import Store, aside
        s = Store(aside("sameday-lessons"), branch=cfg()["lessons"])
        tip = s.tip(whole=True)
        names_ = s.names("", tip)
    days = {n[7:15] for n in names_ if n.startswith("taught/")}
    M = lesson(s.read([n for n in names_ if n.startswith(("base/", "taught/")) or n.startswith("rows/") and n[5:13] in days], tip), now.date())
    s.add({f"model/{now:%Y%m%dT%H%M}.npz.xz": closed(M)}, f"Taught {now:%d %b %Y}")
    return f"taught on {M['about']['days']} days in {time.monotonic() - t0:.0f} s; {M['about']['wrong_dates']} towns left out for their dates; ranges {M['stretch']}"


# ----- the score ----------------------------------------------------------------------------------------------------------------------
def total(ms) -> dict:
    t: dict = {}
    for m in ms:
        for k, v in m.items():
            t[k] = v if k not in t else [[a + b for a, b in zip(x, y)] for x, y in zip(t[k], v)] if k == "said" else t[k] + v
    return t


def passmark(files: dict[str, bytes], today: date, made: set[str]) -> dict:
    """The live pass mark (ops/prereg/engine-sameday-live.md) for each question: {passes, days, ...}. `made`: every moment whose numbers went out, "YYYYMMDD-n"; no other counts."""
    c, first_ = cfg()["passmark"], date.fromisoformat(cfg()["passmark"]["from_day"])
    due = [first_ + timedelta(days=i) for i in range((today - timedelta(days=int(cfg()["run"]["settle_days"])) - first_).days + 1)]
    S = {n[7:15]: json.loads(str(E.unpack(b)["marks"])) for n, b in files.items()}
    S = {d: {k: v for k, v in m.items() if f"{d}-{k[-1]}" in made} for d, m in S.items()}
    out: dict = {"left_out": {str(d): "nothing made that day" if not any(m.startswith(f"{d:%Y%m%d}") for m in made) else "not scored yet" for d in due if f"{d:%Y%m%d}" not in S}}
    less = lambda t, a, b: round(100 * (1 - t[a] / t[b]), 1) if t.get(b) else None        # noqa: E731
    by = lambda cells, a, b: {n: less(total(v for k, _, v in cells if k == n), a, b) for n in sorted({k for k, _, _ in cells})}      # noqa: E731
    for q in KINDS:
        per, quiet = {}, []
        for d in due:
            m = {k: v for k, v in S.get(f"{d:%Y%m%d}", {}).items() if k.startswith(f"{q}_") and total(v.values()).get("n")}
            if len(m) >= c["least_moments"]:
                per[d] = m
            elif f"{d:%Y%m%d}" in S:
                quiet.append(str(d))
        r: dict = {"days": len(per), "due": len(due), "silent": quiet, "passes": None}
        cells = [(k[-1], g, v) for m in per.values() for k, x in m.items() for g, v in x.items()]
        if cells:
            t = total(v for _, _, v in cells)
            r |= {"forecasts": t["n"], "spoke_pct": round(100 * t["n"] / t["asked"], 1), "than_blend": less(t, "code", "blend"), "by_moment": by(cells, "code", "blend")}
            ground = {g: total(v for _, h, v in cells if h == g) for g in GROUND}
            r["by_ground"] = {g: less(u, "code", "blend") for g, u in ground.items() if u.get("n")}
            if q == "high":
                r |= {"than_day_list": less(t, "code_off", "now_off"), "than_formula": less(t, "code_off", "formula_off"),
                      "by_moment_day_list": by(cells, "code_off", "now_off"), "by_moment_formula": by(cells, "code_off", "formula_off"), "off_f": {a: round(t[f"{a}_off"] / t["n"], 2) for a in ("code", "blend", "now", "formula")},
                      "inside": round(t["inside"] / t["n"], 3), "inside_by_ground": {g: round(u["inside"] / u["n"], 3) for g, u in ground.items() if u.get("n")}}
                a, b = c["valley_inside"], r["inside_by_ground"].get("valley")
                ok = min(r["than_day_list"], r["than_formula"], r["than_blend"]) >= c["less_pct"] and c["inside"][0] <= r["inside"] <= c["inside"][1] and (b is None or a[0] <= b <= a[1])
            else:
                r["said"] = [[n, round(p / n, 3), round(y / n, 3)] for n, p, y in t["said"] if n]
                r |= {"than_day_list": less(t, "code", "now"), "by_moment_day_list": by(cells, "code", "now")} if "now" in t else {}
                ok = r["than_blend"] >= c["less_pct"] and all(abs(p - y) <= .05 for n, p, y in r["said"] if n >= 200)
            r["passes"] = bool(ok) if len(per) >= c["least_days"] else None
        out[q] = r
    return out


def mark(now: datetime, s=None, front=None) -> dict:
    s, front = s or store(), front or fronts_()
    tip = s.tip()
    names_, made = s.names("taught/", tip) if tip else [], {n[6:-5] for n in front.names("today/")}
    since = cfg()["passmark"]["from_day"].replace("-", "")
    return passmark(s.read(names_, tip) if names_ else {}, now.date(), made) | {"lost": sorted(m for m in made - {n[5:-7] for n in s.names("rows/", tip)} if m >= since) if tip else []}


def verdicts(now: datetime, s=None, front=None) -> list[str]:
    """Saves the first answer for each question, which nothing later changes."""
    front = front or fronts_()
    r, have, new = mark(now, s, front), front.names("verdict/"), {}
    for q in KINDS:
        if (n := f"verdict/sameday-{q}.json") not in have and r[q]["passes"] is not None:
            new[n] = json.dumps({"read": f"{now:%Y-%m-%dT%H:%M:%SZ}", **r[q], "left_out": r["left_out"], "lost": r["lost"]}, indent=1).encode()
    if new:
        front.add(new, f"First same-day verdict, {now:%d %b %Y}")
    return sorted(new)


def score(now: datetime | None = None) -> str:
    r, c = mark(now or datetime.now(UTC)), cfg()["passmark"]
    out = [f"Same-day numbers at places the code never learned from, days from {c['from_day']}. The mark is {c['less_pct']}% over at least {c['least_days']} days."]
    for q, name in (("high", "Today's high"), ("rest", "Rain, rest of the day"), ("next3", "Rain, next three hours")):
        x = r[q]
        if not x["days"]:
            out.append(f"- {name}: no scored days yet, of {x['due']}.")
            continue
        out.append(f"- {name}: {'too early to say' if x['passes'] is None else 'PASSES' if x['passes'] else 'DOES NOT PASS'}. {x['than_blend']:+.1f}% on the re-taught Blend"
                   + (f", {x['than_day_list']:+.1f}% on the day list" if x.get("than_day_list") is not None else "") + (f", {x['than_formula']:+.1f}% on the town formula. Off by {x['off_f']} °F; {x['inside']:.0%} inside its range {x['inside_by_ground']}" if q == "high" else f". Said and happened: {x['said']}")
                   + f". {x['days']} of {x['due']} days, {x['forecasts']} forecasts, spoke on {x['spoke_pct']}%. By moment on the Blend {x['by_moment']}; by ground {x['by_ground']}.")
        if m := x.get("by_moment_day_list"):
            out.append(f"  - By moment on the day list {m}" + (f"; on the town formula {(f := x['by_moment_formula'])}. **At 6:15 am, the one a morning briefing uses: {pct(m.get('0'))} on the day list, {pct(f.get('0'))} on the town formula.** Say this with the verdict" if q == "high" else "") + ".")
        if q != "high":
            out.append("  - Hardly any of these places lie in valleys, so this says nothing about valleys.")
    return "\n".join(out + [f"- Left out: {d}, {w}." for d, w in r["left_out"].items()] + ([f"- Numbers went out but their inputs were never saved, so they can't be scored: {', '.join(r['lost'])}."] if r["lost"] else []))


def pct(v: float | None) -> str:
    return "unknown" if v is None else f"{v:+.1f}%"


def first(folder) -> str:
    from pathlib import Path
    files = {f"base/{f.name}": f.read_bytes() for f in sorted(Path(folder).glob("*.npz.xz"))}
    store().add(files, "The past days the same-day code learns from")
    return f"{len(files)} files, {sum(map(len, files.values())) / 1e6:.0f} MB"


def morning(front=None, s=None) -> str:
    """The first moment, then what happened, then the lesson when it is due"""
    given = s
    front, s, out, failed = front or fronts_(), s or store(), [], []
    for name, fn in (("moment", lambda: brief(moment(0, fronts=front, lessons=s))), ("settled", lambda: settle(s=s)), ("lesson", lambda: teach(s=given)), ("verdicts", lambda: ", ".join(verdicts(datetime.now(UTC), s, front)) or "none due")):
        try:
            out.append(f"{name}: {fn()}")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            failed.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
            out.append(f"FAILED {failed[-1]}")
    try:
        now = datetime.now(UTC)
        front.add({f"sameday/{now:%Y%m%dT%H%M%S}.json": json.dumps(record(now, failed, s, front), indent=1).encode()}, f"Same-day morning of {now:%d %b %Y}")
    except Exception as e:  # noqa: BLE001
        out.append(f"FAILED record: {type(e).__name__}: {str(e)[:200]}")
    return "\n".join(out)


def record(now: datetime, failed: list[str], s, front) -> dict:
    """"""
    tip = s.tip()
    names_ = s.names("", tip) if tip else []
    late = f"{now.date() - timedelta(days=int(cfg()['run']['settle_days']) + 2):%Y%m%d}"
    have = {n[7:15] for n in names_ if n.startswith("taught/")}
    r = mark(now, s, front)
    return {"made": f"{now:%Y-%m-%dT%H:%M:%SZ}", "failed": failed, "lost": r["lost"], "owed": sorted({n[5:13] for n in names_ if n.startswith("rows/")} - have - {d for d in (n[5:13] for n in names_ if n.startswith("rows/")) if d > late}),
            "taught": max((n[6:14] for n in names_ if n.startswith("model/")), default=None), "score": {q: {"days": r[q]["days"], "than_blend": r[q].get("than_blend")} for q in KINDS}}


def brief(r: dict) -> str:
    return r.get("done") or json.dumps({k: r[k] for k in ("day", "moment", "made", "hrrr_run", "blend_run", "missing", "wrong", "why", "gaps", "seconds")} | {"places": len(r["places"]), "numbers": sum(q in p for p in r["places"] for q in KINDS)})


def main(argv: list[str]) -> int:
    E.threads()
    job, rest = argv[0] if argv else "", argv[1:]
    if job == "moment":
        at = next((datetime.strptime(a, "%Y%m%dT%H%M").replace(tzinfo=UTC) for a in rest if a[:2] == "20"), None)
        print(brief(moment(0 if "--first" in rest else None, at, save="--dry" not in rest and at is None)))
    elif job == "ready":
        print(ready())
    elif job == "morning":
        print(morning())
    elif job == "settle":
        print(settle(save="--dry" not in rest))
    elif job == "teach":
        print(teach(again="--now" in rest))
    elif job == "score":
        print(score())
    elif job == "first":
        print(first(rest[0]))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
