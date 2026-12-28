"""The forecasting engine's morning job (config/engine.yaml; what reads it: bb.engine). Code only, no Claude; steps: ops/run-steps/engine.md.

    uv run --frozen python -m bb.enginerun ready                                  wait for the morning's last file
    uv run --frozen --with scikit-learn==1.10.0 python -m bb.enginerun morning     pull, check, make the numbers, save them on the engine's branch
    ... python -m bb.enginerun settle                                             what happened eight days ago, for learning and for the score
    ... python -m bb.enginerun score                                              the last 90 days against the Blend, in plain lines
    ... python -m bb.enginerun towns                                              the pass mark for towns (ops/prereg/engine-towns-live.md)
    ... python -m bb.enginerun dates TABLE                                         (once) which towns write their highs on the wrong date
    ... python -m bb.enginerun first FILE                                         (once) put the past mornings on its branch of lessons

The recipe is the one the town test passed (ops/prereg/engine-towns.md, code B): `data/town/engine_pull.py` reads the files and `engine_score.py`
makes the inputs, both used here as they stand. It learns afresh every morning, from volunteer towns, on mornings more than five days old. At the
study's sixty airports it is the airport version (`bb/beside.py`, also as it stands), run beside in a process of its own.

A source that is late, missing, short of members or in odd units is left out by name, and every number that would have read it is handed over
to the simpler one. The code never guesses around a hole: it wasn't tested with one.
"""

from __future__ import annotations

import io
import json
import lzma
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import warnings
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import config, engine, townlive, towntemp, usmap

WORK = config.ROOT / "out" / "engine"
WRONG = config.ROOT / "data" / "town" / "wrong_dates.json"
KINDS, TEMPS = engine.KINDS, ("high", "low")
GROUND = ("z", "dz_m", "dz_b", "valley")
SAID = {"gefs_prev": "the American ensemble's run before", "gefs": "the American ensemble", "ec": "the European ensemble", "hrrr": "the HRRR", "gfs": "the American model",
        "w_gfs": "the American model", "aifs": "the European AI model", "blend": "the Blend", "nws": "the Weather Service's grid"}
PULLS = ("blend", "percentiles", "nws", "gefs", "gefs_prev", "ec", "gfs", "aifs", "hrrr")
STILL = ("lat", "lon", "season_s", "season_c", "days", *GROUND)             # inputs no file brings
F = lambda k: (np.asarray(k, float) - 273.15) * 1.8 + 32                    # noqa: E731
K = lambda f: (np.asarray(f, float) - 32) / 1.8 + 273.15                    # noqa: E731


def cfg() -> dict:
    return config.load("engine")


def threads() -> None:
    """Learners that wait politely: four spinning threads beside the airport version's four once turned 40 seconds of learning into five minutes."""
    for k, v in {"OMP_NUM_THREADS": str(cfg()["run"]["threads"]), "OMP_WAIT_POLICY": "PASSIVE"}.items():
        os.environ[k] = v


def recipe(pts: list[tuple[float, float]] | None = None):
    """The town test's own two modules, aimed at these points."""
    d = str(config.ROOT / "data" / "town")
    if d not in sys.path:
        sys.path.insert(0, d)
    import engine_pull as E
    import engine_score as Q
    if pts is not None:
        E.PTS = Q.PTS = pts
        Q.N = len(pts)
        E.IDX.clear()
        E.LEADS = Q.LEADS = tuple(cfg()["leads"])
        E.WORK = WORK / f"grids-{abs(hash(tuple(pts))):x}"
        E.WORK.mkdir(parents=True, exist_ok=True)
    return E, Q


def pack(d: dict) -> bytes:
    b = io.BytesIO()
    np.savez(b, **d)
    return lzma.compress(b.getvalue(), preset=6)


def unpack(b: bytes) -> dict:
    with np.load(io.BytesIO(lzma.decompress(b))) as z:
        return {k: z[k] for k in z.files}


def source(col: str) -> str:
    """Which source an input comes from; "" for the ones no file brings."""
    return "" if col in STILL else next(s for s in ("gefs_prev", "gefs", "ec", "hrrr", "w_gfs", "gfs", "aifs", "blend", "nws") if col.startswith(s)).replace("w_gfs", "gfs")


# ----- the places --------------------------------------------------------------------------------------------------------------
def teaches(kind: str, i) -> bool:
    """Whether the town with this number in bb.towntemp's list teaches this kind."""
    return i % cfg()["run"]["teach_share"][kind] == 0


def shares() -> tuple[list[int], list[int]]:
    """Which volunteer towns teach something, and which others are only scored: always the same ones."""
    c, n = cfg()["run"], len(towntemp.places())
    teach = [i for i in range(n) if any(teaches(k, i) for k in KINDS)]
    rest = sorted(set(range(n)) - set(teach))
    return teach, rest[::c["score_share"]]


def his(now: datetime, root: Path | None = None) -> list[dict]:
    """"""
    from bb import localcast
    c, got = cfg()["run"], []
    try:
        got += localcast.places(now, root)
    except Exception as e:  # noqa: BLE001 - one unreadable list never hides the others
        print(f"his places: {type(e).__name__}: {e}", file=sys.stderr)
    for h in config.load("whereabouts")["home_bases"]:
        m = h.get("minute") or {}
        got.append({"name": m.get("place"), "lat": m.get("lat"), "lon": m.get("lon")})
    since = now - timedelta(days=int(c["ask_days"]))
    for f in sorted((Path(root or config.ROOT) / "cases").glob("*/question.json"), reverse=True):
        try:
            q = json.loads(f.read_text())
            asked = engine._t(q.get("asked_utc") or q["events"][0]["window"]["start_utc"])
            got += [e["place"] for e in q["events"] if asked >= since and e["place"].get("lat") is not None]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            continue
    out: list[dict] = []
    for p in got:
        if p.get("lat") is None or townlive.kville(p["lat"], p["lon"]) or usmap.state(p["lat"], p["lon"]) is None:
            continue
        if all(engine._km(p["lat"], p["lon"], q["lat"], q["lon"]) > 0.3 for q in out):
            out.append({"name": p.get("name") or "", "lat": round(float(p["lat"]), 4), "lon": round(float(p["lon"]), 4)})
    return out[:int(c["places_max"])]


def heights(places: list[dict]) -> tuple[list[dict], list[str]]:
    """Each place's ground, as the towns' was measured; one that can't be read is left out by name."""
    from concurrent.futures import ThreadPoolExecutor

    def one(p):
        try:
            return p | {"ground": townlive.ground(p["lat"], p["lon"])}
        except Exception as e:  # noqa: BLE001
            return f"{p['name']}: no ground height ({type(e).__name__})"
    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(one, places))
    return [g for g in got if isinstance(g, dict)], [g for g in got if isinstance(g, str)]


def lay(G: list[dict]) -> dict:
    """The four ground numbers of data/town/engine_score.py, a column each."""
    col = lambda k: np.array([g[k] for g in G], float)      # noqa: E731
    z = col("z")
    return {"z": z, "dz_m": (col("gefs") + col("ecmwf")) / 2 - z, "dz_b": col("blend") - z, "valley": np.maximum(col("around") - z, 0)}


# ----- the pull ----------------------------------------------------------------------------------------------------------------
def lessons():
    from bb.enginestore import Store
    return Store(branch=cfg()["lessons"])


def readers(E, d0: datetime) -> dict:
    W = E.windows(None)
    L = E.LEADS
    return {"blend": E.core, "percentiles": E.percentiles, "nws": E.official,
            "gefs": lambda now: E.gefs(d0, now, W, {d: (24 * d + 12, 24 * d + 24) for d in L}, "gefs"),
            "gefs_prev": lambda now: E.gefs(d0 - timedelta(hours=12), now, {("high", 1): (48, 66)}, {1: (48, 60)}, "prev"),
            "ec": lambda now: E.ecmwf(d0, now, W),
            "gfs": lambda now: {f"gfs_{k}_{h}": v for (k, h), v in E.swapped(E.P.gfs, d0 + timedelta(hours=6), now).items()},
            "aifs": lambda now: {f"aifs_{k}_{h}": v for (k, h), v in E.swapped(E.P.aifs, d0, now).items()},
            "hrrr": lambda now: E.hrrr(d0, now)}


def pull(read: dict, until: datetime, clock=lambda: datetime.now(UTC), sleep=time.sleep) -> tuple[dict, dict]:
    """(every array that came, {source: why it didn't}). One not posted yet is asked for again until `until`; any other fault gets one more try."""
    raw, why, left, broke = {}, {}, list(read), {}
    while left:
        again = []
        for s in left:
            try:
                got = read[s](clock().replace(second=0, microsecond=0))       # the readers count whole minutes from midnight
                if not got:
                    raise LookupError(s)
                raw |= got
                why.pop(s, None)
            except Exception as e:  # noqa: BLE001 - one source failing never costs the others
                late = type(e).__name__ == "Late" or getattr(e, "code", 0) in (403, 404) or isinstance(e, LookupError)
                why[s] = "not posted in time" if late else f"couldn't be read ({type(e).__name__})"
                broke[s] = broke.get(s, 0) + (not late)
                if broke[s] < 2:
                    again.append(s)
        left = again
        if left:
            if clock() + timedelta(seconds=cfg()["run"]["wait_s"]) > until:
                break
            sleep(cfg()["run"]["wait_s"])
    return raw, why


def short(raw: dict) -> dict:
    """{ensemble: why} for one with too few whole members; and members with nothing are dropped, because a hole must never count as a dry one."""
    out = {}
    for k in [k for k in raw if k.startswith(("gefs_", "prev_", "ec_"))]:
        there = ~np.isnan(raw[k]).all(1)
        s = {"prev": "gefs_prev"}.get(k.split("_")[0], k.split("_")[0])
        if there.mean() < cfg()["run"]["least_members"]:
            out[s] = f"only {int(there.sum())} of its {len(there)} members came"
        raw[k] = raw[k][there] if there.any() else raw[k]
    return out


def blank(raw: dict, n: int, leads) -> dict:
    """Arrays of "unknown" for what didn't come, so that the inputs can still be laid out."""
    none, out = np.full(n, np.nan, "f4"), {}
    out |= {f"gfs_{k}_{h}": none for k in "tuvp" for h in range(6, 67, 6)} | {f"aifs_{k}_{h}": none for k in "tuvpc" for h in range(6, 133, 6)}
    out |= {f"hrrr_{k}": np.full((49, n), np.nan, "f4") for k in "tp"}
    for d in leads:
        out |= {f"{s}_{w}_{d}": none[None] for s in ("gefs", "ec") for w in ("high", "low", "night", "nightw", "rain")}
        out |= {f"{k}_{d}": none for k in ("blend_new", "blend_water", "heavy", "high_mid", "high_sd", "low_mid", "low_sd")} | {f"{k}_{q}_{d}": none for k in TEMPS for q in (10, 25, 50, 75, 90)}
    out |= {f"high_50_{d}": none for d in range(5)}
    return {k: v for k, v in out.items() if k not in raw}


def table(Q, raw: dict, G: dict, now: datetime, gone: set[str]) -> dict:
    """{kind: {"X": inputs, "days", "now" (what Bluebird's rules say today)}}, one row per place and number of days ahead."""
    west = np.array([usmap.state(*p) in towntemp.WEST for p in Q.PTS])
    fit = json.loads((config.ROOT / "config" / "town_temp_fit.json").read_text())
    par = {w: {"terms": dict(zip(fit[w]["names"], fit[w]["par"]))} for w in ("max", "min")}
    raw, out = blank(raw, Q.N, Q.LEADS) | raw, {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)          # the mean of nothing is "unknown", which is meant
        for kind in KINDS:
            X, D, old = [], [], []
            for d in Q.leads(kind):
                x = Q.inputs(raw, kind, d, now) | {k: G[k] for k in GROUND}
                X.append({c: np.full(Q.N, np.nan) if source(c) in gone else np.asarray(v, float) for c, v in x.items()})
                D.append(np.full(Q.N, d))
                if kind in TEMPS:
                    old.append(Q.curve(raw, kind, d, now, G, west, par))
                else:
                    x = X[-1]
                    votes = (x["gefs_wet"] + x["ec_wet"]) / 2 if kind == "rain" else (x["gefs_quarter"] + x["ec_quarter"]) / 2
                    old.append(votes / 2 + x["blend_new"] / 2)
            cols = sorted({c for x in X for c in x})
            out[kind] = {"X": {c: np.concatenate([x.get(c, np.full(Q.N, np.nan)) for x in X]) for c in cols}, "days": np.concatenate(D), "now": np.concatenate(old), "place": np.tile(np.arange(Q.N), len(X))}
    return out


# ----- odd inputs --------------------------------------------------------------------------------------------------------------
AMOUNTS = ("gfs", "hrrr", "blend_water", "gefs_mean", "ec_mean", "aifs")     # inches in the same twelve hours, by six sources


BY_GEFS = "(blend_07_50)"                                                    # the one thing about the Blend that is judged by another source


def gist(X: dict, kind: str, rows: np.ndarray) -> dict:
    """One number per input for a whole morning: a temperature's average distance from the Blend, or the logarithm of an amount's average size.
    Rain amounts also beside each other, because a wrong unit can pass for a very dry or a very wet day but not for one only that source sees."""
    out, wet = {}, kind not in TEMPS
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for c, v in X.items():
            if source(c):
                far = not wet and not c.startswith(("aifs_", "blend_sd"))
                ref = X["gefs_50"] if c == "blend_07_50" else X.get("blend_07_50")
                out[c] = float(np.nanmean(v[rows] - ref[rows])) if far else float(np.log(np.nanmean(np.abs(v[rows])) + 1e-3))
        if wet:
            m = {c: float(np.nanmean(X[c][rows])) for c in AMOUNTS if c in X}
            m = {c: v for c, v in m.items() if math.isfinite(v)}
            for c, v in m.items():
                rest = [u for k, u in m.items() if k != c]
                if len(rest) >= 2:
                    out[f"{c} beside the others"] = math.log((v + 1e-3) / (float(np.median(rest)) + 1e-3))
    return out


def without(new: dict, wrong: set[str]) -> None:
    """Takes a source called wrong out of the whole morning, every kind and day ahead: its numbers are neither used nor saved, so what they did
    is never learned as normal. What Bluebird's rules made of them that morning isn't scored either."""
    for T in new.values() if wrong else ():
        for c in T["X"]:
            if source(c) in wrong:
                T["X"][c] = np.full(len(T["days"]), np.nan)
        if wrong & {"gefs", "ec", "blend"}:
            T["now"] = np.full(len(T["days"]), np.nan)


def accepted(day: int | None = None) -> dict[str, int]:
    """{source: the first morning its new numbers count as normal}, for a source that truly changed (config `odd.accepted`; ops/runbook.md R12)."""
    got = {s: date.fromisoformat(str(d)).toordinal() for s, d in (cfg()["odd"].get("accepted") or {}).items()}
    if unknown := set(got) - set(SAID) | set(got) & {"w_gfs"}:
        raise ValueError(f"config/engine.yaml, odd.accepted: no source is called {', '.join(sorted(unknown))}")
    return {s: d for s, d in got.items() if day is None or d <= day}


def limits(B: dict, kind: str, day: int | None = None) -> dict:
    """{(days ahead, input): (lowest, highest)} of `gist` over every morning the code has learned from. Mornings within `near_out` days of one a source was
    out of don't count for that source: a fault that lasts slips through now and then, and one slip must not make the next ones look normal.
    A source accepted by `day` (this morning) after a true change has no limits until a morning since then is learned; from there on, only being out after it casts doubt."""
    T, seen, near, new = B[kind], {}, int(cfg()["odd"]["near_out"]), accepted(day)
    fresh = set()
    out = blanks(T)
    for d in np.unique(T["days"]):
        of = np.flatnonzero(T["days"] == d)
        of = of[np.argsort(T["day"][of], kind="stable")]
        for rows in np.split(of, np.flatnonzero(np.diff(T["day"][of])) + 1):
            q0 = int(T["day"][rows[0]])
            for c, v in gist(T["X"], kind, rows).items():
                if math.isfinite(v):
                    since = new.get(source(c), math.inf)
                    if q0 >= since:
                        fresh.add((int(d), c))
                    doubt = any(abs(q0 - q) <= near for q in out.get(source(c), ()) if q0 < since or q >= since)
                    seen.setdefault((int(d), c), ([], []))[doubt].append(v)
    return {k: (min(v or w), max(v or w)) for k, (v, w) in seen.items() if source(k[1]) not in new or k in fresh}


def blanks(T: dict) -> dict[str, list[int]]:
    """{source: the mornings it was out}: late, short of members or called wrong, all of which leave every one of its inputs unknown."""
    days, at = np.unique(T["day"], return_inverse=True)
    came: dict = {}
    for c, v in T["X"].items():
        if s := source(c):
            came[s] = came.get(s, 0) + np.bincount(at, ~np.isnan(v), len(days))
    return {s: [int(d) for d in days[n == 0]] for s, n in came.items() if (n == 0).any()}


def room(kind: str, name: str) -> float:
    """How far past every earlier morning a `gist` may go before it is called wrong."""
    c = cfg()["odd"]
    return c["degrees_f"] if kind in TEMPS and not name.startswith(("aifs_", "blend_sd")) else math.log(c["factor"])


def odd(X: dict, kind: str, days: np.ndarray, L: dict) -> dict:
    """{(days ahead, source): why}: a source whose average is somewhere it never was, as when a file changes from meters to millimeters."""
    out = {}
    for d in np.unique(days):
        for name, v in gist(X, kind, np.flatnonzero(days == d)).items():
            if not math.isfinite(v) or (int(d), name) not in L:
                continue
            a, b = L[int(d), name]
            if not a - room(kind, name) <= v <= b + room(kind, name) and not (name == "blend_07_50" and (int(d), "blend") in out):      # its own fault says more
                out[int(d), source(name)] = f"{SAID[source(name)]}'s numbers look wrong ({name})"
    return out


def blamed(seen: dict[str, dict[str, str]]) -> dict[str, str]:
    """{source: why} for the morning, out of {kind: {source: why}}. Temperatures are judged by their distance from the Blend, so a wrong Blend makes every
    other source look wrong: when it is odd itself and so are most of the others, it alone is named for the temperatures. Its own middle number is judged by
    the American ensemble, so when only that ensemble looks odd with it, and nothing else about the Blend does, the ensemble alone is named."""
    out, temps = {}, {s for k in TEMPS for s in seen.get(k, {})}
    beside = all(S["blend"].endswith(BY_GEFS) for k in TEMPS if "blend" in (S := seen.get(k, {})))
    for kind, S in seen.items():
        if kind in TEMPS and "blend" in temps and 2 * len(temps - {"blend"}) > len({*SAID} - {"blend", "w_gfs"}):
            S = {s: w for s, w in S.items() if s == "blend"}
        elif kind in TEMPS and "gefs" in temps and beside and temps <= {"blend", "gefs", "gefs_prev"}:
            S = {s: w for s, w in S.items() if s != "blend"}
        for s, w in S.items():
            out.setdefault(s, w)
    return out


# ----- the code ----------------------------------------------------------------------------------------------------------------
def learn(files: dict[str, bytes]) -> dict:
    """What the code learns from: the first mornings and every settled one since. {kind: {"X": {input: values}, "y", "cap", "days", "day", "place"}}"""
    whole = [unpack(b) for n, b in files.items() if n.startswith("base/")]
    for n in sorted(files):
        if n.startswith("taught/") and (r := n.replace("taught/", "rows/")) in files:
            whole.append(unpack(files[r]) | unpack(files[n]))
    out = {}
    for kind in KINDS:
        parts = [p for p in whole if f"{kind}_cols" in p]
        cols = sorted({c for p in parts for c in p[f"{kind}_cols"].tolist()})
        X = {c: [] for c in cols}
        for p in parts:
            have = {c: i for i, c in enumerate(p[f"{kind}_cols"].tolist())}
            for c in cols:
                X[c].append(p[f"{kind}_X"][have[c]].astype(float) if c in have else np.full(p[f"{kind}_X"].shape[1], np.nan))
        out[kind] = {"X": {c: np.concatenate(v) for c, v in X.items()}} | {k: np.concatenate([p[f"{kind}_{k}"] for p in parts]) for k in ("y", "days", "day", "place")}
        out[kind]["cap"] = np.concatenate([p.get(f"{kind}_cap", np.full(p[f"{kind}_X"].shape[1], np.inf)) for p in parts])
    return out


def says(Q, kind: str, T: dict, new: dict, day: int) -> np.ndarray:
    """The code's numbers for this morning's rows, learned afresh from the mornings before."""
    R, wet = Q.R, kind not in TEMPS
    n, m = len(T["y"]), len(new["days"])
    X = {c: np.concatenate([T["X"][c], new["X"].get(c, np.full(m, np.nan))]) for c in T["X"]}
    one = {"X": X, "y": np.concatenate([T["y"], np.full(m, np.nan)]), "days": np.concatenate([T["days"], new["days"]]), "place": np.full(n + m, "any"), "line": {"rain": .01, "heavy": .25}.get(kind)}
    C = R.columns(one, True, False, R.kept(kind))
    R.airports = lambda t: Q.with_ground(t, C)
    ok = ~np.isnan(T["y"]) & ~np.isnan(T["X"]["blend_new" if wet else "blend_07_50"]) & (T["day"] < day - cfg()["run"]["gap_days"])
    if kind == "low":
        ok &= T["cap"] > T["X"]["blend_07_90"] + 1
    tr, te = np.flatnonzero(ok), np.arange(n, n + m)
    line, trees = (Q.rain_line, R.rain_trees) if wet else (R.temp_line, R.temp_trees)
    v = (line(one, C, tr, te) + trees(one, C, tr, te)) / 2
    return v if wet else np.sort(v, 1)


def handed(kind: str, T: dict, new: dict, gone: dict, wrong: dict) -> list[str | None]:
    """Why each row is handed over to the simpler number; None where the code may speak. An input it nearly always had while learning must be there."""
    out: list = [None] * len(new["days"])
    for d in np.unique(new["days"]):
        was, rows = T["days"] == d, np.flatnonzero(new["days"] == d)
        if not was.any():
            for i in rows:
                out[i] = "not taught that far ahead"
            continue
        for c, v in T["X"].items():
            if not source(c) or np.isnan(v[was]).mean() > .5:
                continue
            s, x = source(c), new["X"].get(c, np.full(len(out), np.nan))
            for i in rows:
                if out[i] is None and s in wrong:
                    out[i] = wrong[s]
                elif out[i] is None and np.isnan(x[i]):
                    out[i] = f"{SAID[s]}: {gone.get(s) or 'nothing at this place'}"
    return out


def sane(kind: str, v, x_mid: float) -> str | None:
    """A last look at the number itself."""
    c = cfg()["odd"]
    if kind not in TEMPS:
        return None if 0 <= v <= 1 else "its own number made no sense"
    ok = np.isfinite(v).all() and c["spread_f"][0] <= v[2] - v[0] <= c["spread_f"][1] and abs(v[1] - x_mid) <= c["from_blend_f"]
    return None if ok else "its own number made no sense"


def numbers(Q, B: dict, new: dict, gone: dict, day: int) -> tuple[dict, dict, list[str], dict]:
    """({kind: the code's numbers}, {kind: why not, row by row}, what looked odd, {source called wrong: why}). A source caught once, for any kind
    or day ahead, is out of `new` afterwards."""
    V, why, found = {}, {}, {kind: odd(new[kind]["X"], kind, new[kind]["days"], limits(B, kind, day)) for kind in KINDS}
    by: dict = {kind: {} for kind in KINDS}
    for kind, got in found.items():
        for (_, s), w in got.items():
            if by[kind].get(s, BY_GEFS).endswith(BY_GEFS):       # the Blend's own fault, where any day ahead shows one
                by[kind][s] = w
    wrong = blamed(by)
    seen = [f"{kind}, {d} days ahead: {w}" for kind, got in found.items() for (d, s), w in got.items() if s in wrong]
    without(new, set(wrong))
    for kind in KINDS:
        why[kind] = handed(kind, B[kind], new[kind], gone, wrong)
        old = day - int(np.max(B[kind]["day"][~np.isnan(B[kind]["y"])], initial=0)) - cfg()["run"]["gap_days"]
        if old > cfg()["run"]["taught_within"]["temps" if kind in TEMPS else "rain"]:
            why[kind] = [f"it has learned nothing new for {old} days"] * len(why[kind])
        V[kind] = np.full((len(why[kind]), 3) if kind in TEMPS else len(why[kind]), np.nan)
        ok = np.flatnonzero([w is None for w in why[kind]])
        if len(ok):
            V[kind][ok] = says(Q, kind, B[kind], {"X": {c: v[ok] for c, v in new[kind]["X"].items()}, "days": new[kind]["days"][ok]}, day)
            mid = new[kind]["X"]["blend_07_50"] if kind in TEMPS else np.zeros(len(why[kind]))
            for i in ok:
                why[kind][i] = sane(kind, V[kind][i], mid[i])
    return V, why, seen, wrong


# ----- the morning -------------------------------------------------------------------------------------------------------------
def rival(kind: str, x: dict) -> dict:
    """What the code is scored beside: the Blend it had, the Blend's newest middle number, the Weather Service."""
    if kind not in TEMPS:
        return {"blend": x["blend_new"]} | ({"nws": x["nws"]} if "nws" in x else {})
    return {"blend": np.column_stack([x[f"blend_07_{q}"] for q in (10, 50, 90)]), "blend_mid": x["blend_mid_new"], "nws": x["nws"]}


def keep(new: dict, V: dict, towns: list[int], score: int, day: date) -> dict:
    """The morning's rows for later: the teaching towns' inputs, and what everyone said in the towns that are scored."""
    out, teach, ids = {"day": np.array([day.toordinal()])}, len(towns), np.array(towns)
    for kind, T in new.items():
        a, b = T["place"] < teach, (T["place"] >= teach) & (T["place"] < teach + score)
        a[a] = teaches(kind, ids[T["place"][a]])
        cols = sorted(T["X"])
        out |= {f"{kind}_X": np.array([np.round(T["X"][c][a], 3) for c in cols], "f4"), f"{kind}_cols": np.array(cols), f"{kind}_days": T["days"][a].astype("i1"),
                f"{kind}_day": np.full(int(a.sum()), day.toordinal()), f"{kind}_place": T["place"][a].astype("i2")}
        said = {"code": V[kind], "now": T["now"]} | rival(kind, T["X"])
        out |= {f"{kind}_said_{k}": np.round(v[b], 3).astype("f4") for k, v in said.items()} | {f"{kind}_at": T["place"][b].astype("i2") - teach, f"{kind}_ahead": T["days"][b].astype("i1")}
    return out


def scored(new: dict, V: dict, teach: int, score: int, day: date) -> dict:
    """The inputs where the code is scored, and what it said, in `keep`'s order: what a second version needs to speak for the same towns (bb/enginewn3.py)."""
    out = {"day": np.array([day.toordinal()])}
    for kind, T in new.items():
        b, cols = (T["place"] >= teach) & (T["place"] < teach + score), sorted(T["X"])
        out |= {f"{kind}_X": np.array([np.round(T["X"][c][b], 3) for c in cols], "f4"), f"{kind}_cols": np.array(cols), f"{kind}_ahead": T["days"][b].astype("i1"),
                f"{kind}_at": T["place"][b].astype("i2") - teach, f"{kind}_code": np.round(V[kind][b], 3).astype("f4")}
    return out


def second(r: dict, b: bytes | None) -> dict:
    """A morning's rows with the second version's numbers among what is scored, where it spoke for the same rows."""
    z = unpack(b) if b else {}
    return r | {f"{k}_said_wn3": z[f"{k}_said_wn3"] for k in KINDS if len(z.get(f"{k}_said_wn3", ())) == len(r[f"{k}_ahead"]) > 0}


def place_rows(places: list[dict], first: int, new: dict, V: dict, why: dict) -> list[dict]:
    """"""
    out = []
    for i, p in enumerate(places):
        r = {"name": p["name"], "lat": p["lat"], "lon": p["lon"], "version": "town", "days": {}, "why": {}}
        for kind in KINDS:
            for j in np.flatnonzero(new[kind]["place"] == first + i):
                d, v = str(int(new[kind]["days"][j])), V[kind][j]
                if why[kind][j]:
                    r["why"].setdefault(d, {})[kind] = why[kind][j]
                else:
                    r["days"].setdefault(d, {})[kind] = [round(float(q), 2) for q in K(v)] if kind in TEMPS else round(float(v), 4)
        out.append(r)
    return out


def airports_in(places: list[dict], doc: dict | None, why: str | None) -> None:
    """At one of the study's airports the airport version's numbers stand in place of the town version's, or nothing does."""
    from bb import beside
    for p in places:
        a = min(beside.study().places.PLACES, key=lambda a: engine._km(p["lat"], p["lon"], a[2], a[3]))
        if engine._km(p["lat"], p["lon"], a[2], a[3]) > float(cfg()["airports"]["near_km"]):
            continue
        p |= {"version": "airport", "station": a[0], "days": {}, "why": {}}
        for d in cfg()["leads"]:
            for kind in KINDS:
                x = next((x for x in doc["rows"] if (x["place"], x["kind"], x["days"]) == (a[0], kind, d)), None) if doc else None
                if x and x.get("code") is not None:
                    p["days"].setdefault(str(d), {})[kind] = x["code"] if kind not in TEMPS else [round(float(q), 2) for q in K(x["code"])]
                else:
                    p["why"].setdefault(str(d), {})[kind] = why or "the airport version wasn't tested that far ahead"


def air(st: str) -> dict:
    """The airport version's morning, by bb.beside's own steps, at this run's own cut-off."""
    import pickle

    from bb import beside
    S = beside.study()
    now = S.lib.when(st)
    S.pull.pull({"stamp": st, "kind": "live", "places": []})
    raw = pickle.loads((beside.WORK / "raw" / f"{st}.pkl").read_bytes())
    B, D, Y = beside.held(), {d["stamp"][:8]: d for d in beside.days()}, beside.truth()
    s = lessons()
    t = s.tip(whole=True)
    for n, b in s.read(s.names("air/", t), t).items() if t else ():
        if n.startswith("air/days/"):
            d = json.loads(lzma.decompress(b))
            D.setdefault(d["stamp"][:8], d)
        else:
            for k, v in json.loads(b).items():
                Y.setdefault(k, {}).update(v)
    D = [d for k, d in sorted(D.items()) if k < st[:8]]
    doc = {"stamp": st, "made": f"{now:%Y-%m-%dT%H:%M:%SZ}", "scored": True, "rows": beside.rows_of(raw, S, beside.reports(S, now - timedelta(hours=14), now), json.loads((beside.HOME / "ground.json").read_text()), now)}
    E = beside.misses(B, D, Y, now, S.figures.window)
    for x in doc["rows"]:
        if x["kind"] in TEMPS:
            x["x"]["recent_miss"] = E.get((x["place"], x["kind"]))
    C = beside.forecast(S, B, [*D, doc], Y, st)
    for x in doc["rows"]:
        x["code"] = C.get(f"{x['place']} {x['kind']} {x['days']}")
    return doc


def _local(now: datetime, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return now.astimezone(ZoneInfo(cfg()["display_tz"])).replace(hour=h, minute=m, second=0, microsecond=0).astimezone(UTC)


def hold(d0: datetime, files: dict[str, bytes]) -> None:
    """Keeps a morning's lessons on this machine until they are saved, so that a rerun can still send them (`waiting`)."""
    for n, b in files.items():
        f = WORK / "waiting" / f"{d0:%Y%m%d}" / n
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b)
    (WORK / "waiting" / f"{d0:%Y%m%d}" / "whole").touch()


def waiting(d0: datetime) -> dict[str, bytes]:
    d = WORK / "waiting" / f"{d0:%Y%m%d}"
    return {str(f.relative_to(d)): f.read_bytes() for f in sorted(d.rglob("*.xz"))} if (d / "whole").exists() else {}


def morning(now: datetime | None = None, save: bool = True) -> dict:
    """`now`: a past morning's own cut-off, for practice; nothing posted later is read."""
    from bb.enginestore import Store
    clock = (lambda t=now: t) if now else (lambda: datetime.now(UTC))
    now = now or datetime.now(UTC)
    st, d0, t0 = f"{now:%Y%m%dT%H%M}", now.replace(hour=0, minute=0, second=0, microsecond=0), time.monotonic()
    s, front = lessons(), Store()
    tip = s.tip(whole=True)
    if tip is None:
        raise SystemExit("the engine has nothing to learn from yet (python -m bb.enginerun first FOLDER)")
    names, there = s.names("", tip), front.names("days/")
    if f"days/{d0:%Y%m%d}.json" in there and save:
        done = f"the morning of {d0:%d %b} is already saved; a saved morning is never changed"
        if f"rows/{d0:%Y%m%d}.npz.xz" in names:
            return {"done": done}
        late = waiting(d0)                                       # its lessons didn't go out the first time: the same ones, never made again from later files
        if not late:
            return {"done": f"{done}. Its lessons were never saved and are no longer on this machine, so it can't be learned from or scored"}
        s.add(late, f"Morning of {d0:%d %b %Y}")
        return {"done": f"{done}. Its lessons, which hadn't been saved, are now"}
    until = min(max(_local(now, cfg()["run"]["wait_until"]), now), now + timedelta(minutes=cfg()["run"]["wait_min"]))
    WORK.mkdir(parents=True, exist_ok=True)
    threads()
    side = subprocess.Popen([sys.executable, "-m", "bb.enginerun", "air", st], cwd=config.ROOT, stdout=subprocess.DEVNULL, stderr=(WORK / f"air_{st}.log").open("w"))
    B = learn(s.read([n for n in names if n.startswith(("base/", "rows/", "taught/"))], tip))
    towns = towntemp.places()
    teach, score = shares()
    places, bad = heights(his(now))
    G = [towns[i] for i in (*teach, *score)] + [p["ground"] for p in places]
    pts = [(towns[i]["lat"], towns[i]["lon"]) for i in (*teach, *score)] + [(p["lat"], p["lon"]) for p in places]
    E, Q = recipe(pts)
    raw, gone = pull(readers(E, d0), until, clock)
    gone |= short(raw)
    if "percentiles" in gone:
        gone["blend"] = gone["percentiles"]
    new = table(Q, raw, lay(G), now, set(gone))
    V, why, strange, wrong = numbers(Q, B, new, gone, d0.date().toordinal())
    pulled = time.monotonic() - t0
    rows = place_rows(places, len(teach) + len(score), new, V, why)
    try:
        side.wait(timeout=max((_local(now, cfg()["run"]["wait_until"]) - datetime.now(UTC)).total_seconds(), 150))
        f = WORK / f"air_{st}.json"
        doc, miss = (json.loads(f.read_text()), None) if side.returncode == 0 and f.exists() else (None, "the airport version failed this morning")
    except subprocess.TimeoutExpired:
        side.kill()
        side.wait()
        doc, miss = None, "the airport version wasn't ready in time"
    if wrong:                                                    # the airport version reads the same sources and has no such check of its own
        doc, miss = None, "; ".join(wrong.values())
    airports_in(rows, doc, miss)
    out = {"v": 1, "day": d0.date().isoformat(), "cut": st, "made": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "missing": {k: v for k, v in gone.items()}, "odd": sorted(set(strange)), "wrong": sorted(wrong), "gaps": bad + ([miss] if miss else []),
           "retired": retired(standing(s.read([n for n in names if n.startswith("taught/")], tip), d0.date())), "seconds": round(time.monotonic() - t0), "places": rows}
    say, files = {f"days/{d0:%Y%m%d}.json": json.dumps(out, indent=1).encode()}, {f"rows/{d0:%Y%m%d}.npz.xz": pack(keep(new, V, teach, len(score), d0.date())), f"scored/{d0:%Y%m%d}.npz.xz": pack(scored(new, V, len(teach), len(score), d0.date()))}
    if doc:
        files[f"air/days/{st}.json.xz"] = lzma.compress(json.dumps(doc, separators=(",", ":")).encode(), preset=6)
    if save:
        hold(d0, files)
        front.add(say, f"Morning of {d0:%d %b %Y}")
        s.add(files, f"Morning of {d0:%d %b %Y}")
    else:
        for n, b in (say | files).items():
            (WORK / "kept" / n).parent.mkdir(parents=True, exist_ok=True)
            (WORK / "kept" / n).write_bytes(b)
    return out | {"seconds": round(time.monotonic() - t0), "pulled_s": round(pulled)}


# ----- what happened -----------------------------------------------------------------------------------------------------------
def readings(ids: list[str], first: date, last: date) -> np.ndarray:
    """Every volunteer's high, low, temperature when read, and rain, by the date it was read (5 to 9 am): place x date x 4."""
    n = (last - first).days + 1
    out, at = np.full((len(ids), n, 4), np.nan), {k: i for i, k in enumerate(ids)}
    for a in range(0, len(ids), 200):
        q = {"sids": ids[a:a + 200], "sdate": str(first), "edate": str(last), "meta": "sids", "elems": [{"name": e, "interval": "dly", "duration": "dly", "add": "t"} for e in ("maxt", "mint", "obst", "pcpn")]}
        for k in range(4):
            try:
                r = urllib.request.Request("https://data.rcc-acis.org/MultiStnData", json.dumps(q).encode(), {"Content-Type": "application/json"})
                got = json.load(urllib.request.urlopen(r, timeout=120))
                break
            except OSError:
                if k == 3:
                    raise
                time.sleep(3 * k + 2)
        if "data" not in got:
            raise OSError(f"ACIS: {got.get('error')}")
        for s in got["data"]:
            i = next((at[x.split()[0]] for x in s["meta"]["sids"] if x.split()[0] in at), None)
            for j, d in enumerate(s["data"] if i is not None else ()):
                v = [towntemp.reading(d[k]) for k in range(3)] + [0.0 if d[3][0] == "T" and d[3][1] in (5, 6, 7, 8, 9) else towntemp.reading(d[3])]
                out[i, j] = [np.nan if x is None else x for x in v]
    return out


def outcome(Q, kind: str, obs: np.ndarray, first: date, day: date, wet: tuple, mid: np.ndarray, near) -> dict:
    """What each volunteer measured for one date, lined up with the hours it covers as data/town/engine_score.py's table() does it.
    y; for a low, `cap`: the temperature it was reset at the morning before, which it can't read above; for a high, `floor`."""
    i = (day - first).days + (kind != "low")
    o, before = obs[:, i], obs[:, i - 1, 2]
    none = np.full(len(obs), np.nan)
    if kind in ("rain", "heavy"):
        return {"y": Q.rain_truth(o[:, 3], *wet)}
    v = o[:, 0 if kind == "high" else 1].copy()
    v[near(v - mid)] = np.nan
    if kind == "low":
        cap = np.where(np.isnan(before), np.nan, np.maximum(before, v))
        return {"y": np.where(np.isnan(cap), np.nan, v), "cap": cap}
    known = ~np.isnan(before) & ~np.isnan(o[:, 2])
    return {"y": np.where(known, v, np.nan), "floor": np.where(known, np.minimum(np.maximum(before, o[:, 2]), v), none)}


def strays(err: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """D2's rule for a bad reading (engine_score.odd): over 27 °F from the Blend and from the middle of its neighbors' errors within 150 km."""
    bad = np.zeros(len(err), bool)
    for i in np.flatnonzero(np.abs(err) > 27):
        km = np.hypot(pts[:, 0] - pts[i, 0], (pts[:, 1] - pts[i, 1]) * math.cos(math.radians(pts[i, 0]))) * 111.2
        n = err[(km < 150) & (np.arange(len(err)) != i) & ~np.isnan(err)]
        bad[i] = len(n) > 0 and abs(err[i] - np.median(n)) > 27
    return bad


def wrong_dates(high: np.ndarray, mid: np.ndarray, before: np.ndarray, after: np.ndarray, days: np.ndarray, day: int) -> tuple[np.ndarray, np.ndarray]:
    """(the volunteers who seem to write their highs on the wrong date, those with days enough to say), a value a place, as known on `day`.
    place x date: `high`, what was reported for the date; `mid`, the Blend's middle number for it; `before` and `after`, the Blend's for the day before and the
    day after. `days`: the dates, as ordinals; only those over `gap_days` before `day` are read. A town is one when its highs fit a neighboring day's
    forecasts better than their own day's, on average, each comparison without its usual error. No code's misses are looked at."""
    c = cfg()["run"]
    past = np.asarray(days) < day - c["gap_days"]

    def off(v):
        e = np.where(past & ~np.isnan(high), high - v, np.nan)
        n = (~np.isnan(e)).sum(1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            return np.where(n >= c["date_days"], np.nanmean(np.abs(e - np.nanmedian(e, 1, keepdims=True)), 1), np.nan)
    own, other = off(mid), np.fmin(off(before), off(after))
    return other < own, ~np.isnan(own) & ~np.isnan(other)


def dates(table_: Path) -> str:
    """Judges every town once, on the town test's past mornings, and keeps the list (`WRONG`): the live score is also printed without them."""
    z, ids = np.load(table_), [t["id"] for t in towntemp.places()]
    k = (z["days"] == 1) & (z["place"] < len(ids))
    at, day, X = z["place"][k], z["day"][k], z["X"][z["cols"].tolist().index("blend_07_50")][k]
    days = np.arange(day.min(), day.max() + 1)
    high, mid = np.full((2, len(ids), len(days)), np.nan)
    high[at, day - days[0]], mid[at, day - days[0]] = z["y"][k], X
    none = np.full((len(ids), 1), np.nan)
    bad, judged = wrong_dates(high, mid, np.hstack([none, mid[:, :-1]]), np.hstack([mid[:, 1:], none]), days, int(days[-1]) + cfg()["run"]["gap_days"] + 1)
    of = lambda d: f"{date.fromordinal(int(d) + 1)}"      # noqa: E731 - the date forecast, a day after the morning
    WRONG.write_text(json.dumps({"rule": "bb.enginerun.wrong_dates", "first": of(days[0]), "last": of(days[-1]), "judged": int(judged.sum()), "towns": [i for i, b in zip(ids, bad) if b]}, indent=1) + "\n")
    return f"{int(bad.sum())} of {int(judged.sum())} towns seem to write their highs on the wrong date"


def misdated(ids: list[str]) -> np.ndarray:
    """Which of these towns are on that list."""
    on = set(json.loads(WRONG.read_text())["towns"])
    return np.array([i in on for i in ids], bool)


def fell(E, days: list[date]) -> dict:
    """{date: (inches from 12Z to 00Z, from 12Z to 12Z)} by the radar and gauge analysis, at E's places."""
    import gzip
    base, out = "https://noaa-mrms-pds.s3.amazonaws.com/CONUS/MultiSensor_QPE_{h}H_Pass2_00.00/{t:%Y%m%d}/MRMS_MultiSensor_QPE_{h}H_Pass2_00.00_{t:%Y%m%d-%H%M%S}.grib2.gz", {}
    for d in days:
        got = []
        for h in (12, 24):
            try:
                v = E.at(gzip.decompress(E.get(base.format(h=h, t=datetime(d.year, d.month, d.day) + timedelta(hours=24 if h == 12 else 36)))))
                got.append(np.where(v < 0, np.nan, v / 25.4))
            except urllib.error.HTTPError:
                got.append(np.full(len(E.PTS), np.nan))
        out[d] = tuple(got)
    return out


def taught(Q, r: dict, obs, first: date, wet: dict, pts: np.ndarray, teach: int, off: np.ndarray | None = None) -> dict:
    """One morning's outcomes, in the order of its saved rows, and each forecaster's summed misses where it is scored. `off`: the places on the list of wrong
    dates; highs are summed once more without them (`dated_`), which decides nothing."""
    day, out = date.fromordinal(int(r["day"][0])), {}
    for kind in KINDS:
        cols = r[f"{kind}_cols"].tolist()
        ys, caps, S = np.full(len(r[f"{kind}_days"]), np.nan), np.full(len(r[f"{kind}_days"]), np.inf), {}
        for d in np.unique(r[f"{kind}_days"]):
            on, a, b = day + timedelta(days=int(d)), r[f"{kind}_days"] == d, r[f"{kind}_ahead"] == d
            mid = np.full(len(obs), np.nan)
            if kind in TEMPS:
                mid[r[f"{kind}_place"][a]] = r[f"{kind}_X"][cols.index("blend_07_50")][a]
                mid[teach + r[f"{kind}_at"][b]] = r[f"{kind}_said_blend"][b][:, 1]
            o = outcome(Q, kind, obs, first, on, wet[on], mid, lambda e: strays(e, pts))
            ys[a] = o["y"][r[f"{kind}_place"][a]]
            if "cap" in o:
                caps[a] = o["cap"][r[f"{kind}_place"][a]]
            i = teach + r[f"{kind}_at"][b]
            said = {k[len(f"{kind}_said_"):]: v[b].astype(float) for k, v in r.items() if k.startswith(f"{kind}_said_")}
            hold = [o[k][i] if k in o else None for k in ("cap", "floor")]
            S[int(d)] = marks(Q, kind, said, o["y"][i], *hold)
            if kind == "high" and off is not None:
                out[f"dated_{int(d)}"] = np.array(json.dumps(marks(Q, kind, said, np.where(off[i], np.nan, o["y"][i]), *hold)))
            if kind == "rain":                      # beside the main score: the radar and gauge analysis alone, without the volunteers' gauges
                out[f"radar_{int(d)}"] = np.array(json.dumps(marks(Q, kind, said, np.where(np.isnan(o["y"][i]), np.nan, wet[on][0][i]), None, None)))
        out |= {f"{kind}_y": ys.astype("f4") if kind in TEMPS else ys, f"{kind}_cap": caps.astype("f4")} | {f"{kind}_marks_{d}": np.array(json.dumps(m)) for d, m in S.items()}
    return out


def marks(Q, kind: str, said: dict, y: np.ndarray, cap, floor) -> dict:
    """{who: summed miss} over the places where the code, Bluebird's rules and the Blend all spoke. `_off`: the middle number's distance in °F."""
    wet = kind not in TEMPS
    hold = lambda v: np.maximum(np.minimum(v.T, np.inf if cap is None else cap), -np.inf if floor is None else floor).T       # noqa: E731
    said = said if wet else {k: hold(v) for k, v in said.items()}
    one = lambda v: v if v.ndim == 1 else v[:, 1]          # noqa: E731
    ok = ~np.isnan(y) & np.all([~np.isnan(one(said[k])) for k in ("code", "now", "blend")], 0)
    out = {"n": int(ok.sum()), "asked": int((~np.isnan(y)).sum())}      # asked: every forecast with an outcome, also where a wrong source silenced all three
    if not ok.any():
        return out
    for k, v in said.items():
        if v.ndim == 2 or wet:
            out[k] = round(float(np.nansum(Q.miss(v[ok], y[ok], wet, {"rain": .01, "heavy": .25}.get(kind)))), 4)
        if not wet:
            out[f"{k}_off"] = round(float(np.nansum(np.abs(one(v)[ok] - y[ok]))), 3)
    return out


def settle(now: datetime | None = None, save: bool = True) -> str:
    """The outcomes of every saved morning old enough, a file each; and the airports' by bb.beside's own settling."""
    from bb.enginestore import Store
    now = now or datetime.now(UTC)
    s = lessons()
    tip = s.tip()
    names = s.names("", tip) if tip else []
    old = now.date() - timedelta(days=int(cfg()["run"]["settle_days"]))
    due = [n for n in names if n.startswith("rows/") and n.replace("rows/", "taught/") not in names and datetime.strptime(n[5:13], "%Y%m%d").date() <= old]
    files = {}
    if due:
        every_town = towntemp.places()
        teach, scored_ = shares()
        T = [every_town[i] for i in (*teach, *scored_)]
        pts = [(t["lat"], t["lon"]) for t in T]
        E, Q = recipe(pts)
        also = s.read([q for n in due if (q := n.replace("rows/", "second/")) in names], tip)
        R = {n: second(unpack(b), also.get(n.replace("rows/", "second/"))) for n, b in s.read(due, tip).items()}
        days = sorted({date.fromordinal(int(r["day"][0])) + timedelta(days=d) for r in R.values() for d in cfg()["leads"]})
        first = days[0] - timedelta(days=1)
        obs, wet = readings([t["id"] for t in T], first, days[-1] + timedelta(days=1)), fell(E, days)
        files = {n.replace("rows/", "taught/"): pack(taught(Q, r, obs, first, wet, np.array(pts), len(teach), misdated([t["id"] for t in T]))) for n, r in R.items()}
    a = air_settle(s, names, tip, now)
    if save and (files or a):
        s.add(files | a, f"What happened, up to {old:%d %b %Y}")
    if save:
        every = sorted({*names, *files})
        since = now.date() - timedelta(days=int(cfg()["standing"]["days"]))
        last = [n for n in every if n.startswith("taught/") and datetime.strptime(n[7:15], "%Y%m%d").date() >= since]
        front = Store()
        said = health({**s.read([n for n in last if n not in files], tip), **{n: files[n] for n in last if n in files}}, every, now, front.names("days/"))
        front.add({f"settled/{now:%Y%m%dT%H%M}.json": json.dumps(said, indent=1).encode()}, f"Settled {now:%d %b %Y}")
        try:
            verdicts(now)
        except Exception as e:  # noqa: BLE001 - tomorrow's run reads them again
            print(f"the pass marks: {type(e).__name__}: {e}", file=sys.stderr)
    if save and now.astimezone(ZoneInfo(cfg()["display_tz"])).weekday() == 6:
        Store().add({f"score/{now:%Y%m%d}.md": (score(now) + "\n\n" + towns(now) + "\n").encode()}, f"Scored {now:%d %b %Y}")
    return f"{len(files)} mornings settled, {len(a)} airport files"


def newest_scored(marks_: dict[str, bytes], n: int) -> dict[str, dict[str, bytes]]:
    """{kind: its `n` newest settled mornings that have a score}. A silent morning in between is passed over, so it can't hide the ones round it."""
    out: dict = {k: {} for k in KINDS}
    for name in sorted(marks_, reverse=True):
        if all(len(v) >= n for v in out.values()):
            break
        z = unpack(marks_[name])
        for k, v in out.items():
            if len(v) < n and any(json.loads(str(z[q])).get("n") for q in z if q.startswith(f"{k}_marks_")):
                v[name] = marks_[name]
    return out


def health(marks_: dict[str, bytes], names: list[str], now: datetime, front: list[str] | tuple = ()) -> dict:
    """"""
    c = cfg()["watch"]
    late = now.date() - timedelta(days=int(cfg()["run"]["settle_days"]) + int(c["late_days"]))
    owed = [n[5:13] for n in names if n.startswith("rows/") and n.replace("rows/", "taught/") not in names and datetime.strptime(n[5:13], "%Y%m%d").date() <= late]
    few = dict(sorted(marks_.items())[-int(c["empty"]):])
    S = {k: t[k] for k, v in newest_scored(marks_, int(c["mornings"])).items() if k in (t := standing(v, now.date()))}
    seen = standing(few, now.date())
    lost = [n[5:13] for n in front if n.replace("days/", "rows/").replace(".json", ".npz.xz") not in names and datetime.strptime(n[5:13], "%Y%m%d").date() >= now.date() - timedelta(days=1)]
    return {"made": f"{now:%Y-%m-%dT%H:%M:%SZ}", "owed": sorted(owed), "lost": sorted(lost), "settled": sum(n.startswith("taught/") for n in names), "mornings": len(marks_),
            "scored": spoke(marks_), "second": spoke(marks_, "wn3"),
            "than_blend": {k: {"pct": v["than_blend"], "mornings": v["mornings"]} for k, v in S.items() if k != "heavy"},      # too rare for two weeks to say
            "empty": [k for k in KINDS if k != "heavy" and len(few) == int(c["empty"]) and k not in seen]}


def spoke(marks_: dict[str, bytes], who: str = "code") -> dict[str, list[str]]:
    """{"rain" and "temps" """
    out: dict = {"rain": [], "temps": []}
    for n, b in sorted(marks_.items()):
        z = unpack(b)
        for k, kinds in (("rain", ("rain",)), ("temps", TEMPS)):
            m = [json.loads(str(z[q])) for q in z if q.startswith(tuple(f"{x}_marks_" for x in kinds))]
            if any(x.get("n") and who in x for x in m):
                out[k].append(n[7:15])
    return out


def air_settle(s, names: list[str], tip: str | None, now: datetime) -> dict:
    """The airports' outcomes, by bb.beside.settle as it stands, on a copy of the engine's own mornings."""
    from bb import beside
    docs = [n for n in names if n.startswith("air/days/")]
    if not docs:
        return {}
    home, was = WORK / "air", beside.HOME
    (home / "days").mkdir(parents=True, exist_ok=True)
    Y: dict = {}
    for n, b in s.read([n for n in names if n.startswith("air/")], tip).items():
        if n in docs:
            (home / "days" / Path(n).name).write_bytes(lzma.compress(json.dumps(json.loads(lzma.decompress(b)) | {"scored": False}).encode()))     # not scored there: no later Blend is fetched
        else:
            for k, v in json.loads(b).items():
                Y.setdefault(k, {}).update(v)
    (home / "truth.json").write_text(json.dumps(Y))
    beside.HOME = home
    try:
        beside.settle(now)
        got = beside.truth()
    finally:
        beside.HOME = was
    new = {k: {q: v for q, v in d.items() if q not in Y.get(k, {})} for k, d in got.items()}
    new = {k: d for k, d in new.items() if d}
    return {f"air/truth/{now:%Y%m%dT%H%M}.json": json.dumps(new, separators=(",", ":")).encode()} if new else {}


# ----- is it still worth having ------------------------------------------------------------------------------------------------
def standing(files: dict[str, bytes], today: date) -> dict:
    """{kind: {mornings, how much smaller the code's miss is than the Blend's and than Bluebird's rules, in percent}} over the last 90 days.
    Against the Blend, a high or low is judged by the middle number of the newest one, the hardest to beat."""
    since, out = today - timedelta(days=int(cfg()["standing"]["days"])), {}
    tot: dict = {}
    for n, b in files.items():
        if datetime.strptime(n[7:15], "%Y%m%d").date() < since:
            continue
        z = unpack(b)
        for kind in KINDS:
            t = tot.setdefault(kind, {"mornings": 0})
            m = [json.loads(str(v)) for k, v in z.items() if k.startswith(f"{kind}_marks_")]
            t["mornings"] += any(x["n"] for x in m)
            for x in m:
                for k, v in x.items():
                    t[k] = t.get(k, 0) + v
    pc = lambda a, b: round(100 * (1 - a / b), 1) if b else None      # noqa: E731
    for kind, t in tot.items():
        if t.get("n"):
            a, b = ("code_off", "blend_mid_off") if kind in TEMPS else ("code", "blend")
            out[kind] = {"mornings": t["mornings"], "forecasts": t["n"], "than_blend": pc(t[a], t[b]), "than_today": pc(t["code"], t["now"])} | ({"off_f": round(t["code_off"] / t["n"], 2), "blend_off_f": round(t["blend_mid_off"] / t["n"], 2)} if kind in TEMPS else {})
    return out


def retired(S: dict) -> dict:
    """{kind: why}: a kind whose lead over the Blend is gone. A quarter inch goes with any rain."""
    c = cfg()["standing"]
    out = {k: f"no better than the Blend over {v['mornings']} mornings" for k, v in S.items() if k != "heavy" and v["mornings"] >= c["least"] and v["than_blend"] <= 0}
    return out | ({"heavy": out["rain"]} if "rain" in out else {})


def score(now: datetime | None = None) -> str:
    s, now = lessons(), now or datetime.now(UTC)
    tip = s.tip(whole=True)
    S = standing(s.read(s.names("taught/", tip), tip), now.date()) if tip else {}
    if not S:
        return "The engine has no settled mornings yet: the first is scored eight days after it was made."
    name = {"rain": "Any rain", "heavy": "A quarter inch", "high": "Highs", "low": "Lows"}
    out = [f"The engine in towns it never learned from, last {cfg()['standing']['days']} days (positive: it misses by less):"]
    out += [f"- {name[k]}: {v['than_blend']:+.1f}% on the Blend, {v['than_today']:+.1f}% on Bluebird's rules, {v['mornings']} mornings" + (f"; off by {v['off_f']} °F, the newest Blend by {v['blend_off_f']}" if "off_f" in v else "") for k, v in S.items()]
    return "\n".join(out + [f"- Handed over, its lead gone: {name[k]} ({w})" for k, w in retired(S).items()])


def due(first_: date, files: dict[str, bytes], today: date) -> list[date]:
    """Every date from the first that counts to the newest that should be settled by now (or is), whether anything was made that morning or not."""
    last = max([today - timedelta(days=int(cfg()["run"]["settle_days"])), *(d for n in files if (d := _of(n)) < today)])
    return [first_ + timedelta(days=i) for i in range((last - first_).days + 1)]


def _of(name: str) -> date:
    return datetime.strptime(name[7:15], "%Y%m%d").date()


def passmark(files: dict[str, bytes], made: dict[date, datetime], today: date, rows: set[date] | None = None) -> dict:
    """The pass mark for towns (ops/prereg/engine-towns-live.md). {"rain" and "temps": {passes, mornings, than_today, than_blend, ...}, "left_out": {morning: why}}
    `made`: when each morning's numbers were saved; `rows`: the mornings whose lessons were. passes: True, False, or None while too few mornings are in.
    `due`: how many mornings there could have been. `silent`: made in time, but the engine gave no number of this kind; its forecasts count in `spoke_pct`."""
    c = cfg()["passmark"]
    days, left, every = {}, {}, due(date.fromisoformat(str(c["from_day"])), files, today)
    of = {_of(n): b for n, b in files.items()}
    for d in every:
        noon = datetime(d.year, d.month, d.day, 12, tzinfo=ZoneInfo(cfg()["display_tz"]))
        if d not in made or made[d] > _local(noon, c["saved_by"]):
            left[d] = "no numbers saved that morning" if d not in made else f"saved after {c['saved_by']}"
            continue
        if d not in of:
            left[d] = "its lessons were never saved, so it can't be scored" if rows is not None and d not in rows else "not scored yet"
            continue
        z = unpack(of[d])
        read = lambda k, z=z: {int(q[len(k):]): json.loads(str(z[q])) for q in z if q.startswith(k)}       # noqa: E731
        days[d] = {"rain": read("rain_marks_"), "high": read("high_marks_"), "low": read("low_marks_"), "radar": read("radar_"), "dated": read("dated_")}

    def total(ms) -> dict:
        t: dict = {}
        for m in ms:
            for k, v in m.items():
                t[k] = t.get(k, 0) + v
        return t
    less = lambda t, a, b: round(100 * (1 - t[a] / t[b]), 1) if t.get(b) else None        # noqa: E731
    out: dict = {"left_out": {f"{d}": w for d, w in left.items()}}
    for name, kinds in (("rain", ("rain",)), ("temps", TEMPS)):
        all_ = {d: total(x for k in kinds for x in m[k].values()) for d, m in days.items()}
        per = {d: t for d, t in all_.items() if t.get("n")}
        t = total(per.values())
        r = {"mornings": len(per), "passes": None, "due": len(every), "silent": [str(d) for d in all_ if d not in per]}
        if per:
            r |= {"forecasts": t["n"], "spoke_pct": round(100 * t["n"] / sum(u.get("asked", 0) for u in all_.values()), 1), "than_today": less(t, "code", "now"), "than_blend": less(t, "code", "blend"),
                  "days": {n: [less(u, "code", "now"), less(u, "code", "blend")] for n in cfg()["leads"] if (u := total(days[d][k][n] for d in per for k in kinds if n in days[d][k])).get("n")}}
            ok = t["code"] <= (1 - c["less_pct"] / 100) * min(t["now"], t["blend"])
            if name == "temps":
                r |= {"off_f": round(t["code_off"] / t["n"], 2), "blend_off_f": round(t["blend_mid_off"] / t["n"], 2)}
                ok = ok and t["code_off"] < t["blend_mid_off"]
                u, h = (total(x for d in per if days[d]["dated"] for x in days[d][k].values()) for k in ("dated", "high"))      # the same mornings, with and without
                r["dated"] = {w: {"than_today": less(x, "code", "now"), "than_blend": less(x, "code", "blend"), "off_f": round(x["code_off"] / x["n"], 2)} for w, x in (("without", u), ("all", h))} if u.get("n") else None
            else:
                u = total(x for d in per for x in days[d]["radar"].values())
                r["radar_only"] = [less(u, "code", "now"), less(u, "code", "blend")] if u.get("n") else None
            if len(per) > 1:                                  # how much one morning decides
                one = [total(v for k, v in per.items() if k != d) for d in per]
                r["one_left_out"] = {o: [min(v), max(v)] for o, w in (("than_today", "now"), ("than_blend", "blend")) if (v := [less(x, "code", w) for x in one])}
            r["passes"] = bool(ok) if len(per) >= c["least"] else None
        out[name] = r
    return out


def towns_mark(now: datetime) -> dict:
    """`passmark` from the engine's own two branches."""
    from bb.enginestore import Store
    s, f = lessons(), Store()
    tip, ftip = s.tip(whole=True), f.tip(whole=True)
    made = {date.fromisoformat(d["day"]): engine._t(d["made"]) for d in (json.loads(b) for b in f.read(f.names("days/", ftip), ftip).values())} if ftip else {}
    names = s.names("", tip) if tip else []
    return passmark(s.read([n for n in names if n.startswith("taught/")], tip), made, now.date(), {datetime.strptime(n[5:13], "%Y%m%d").date() for n in names if n.startswith("rows/")})


def verdicts(now: datetime) -> list[str]:
    """Reads both pass marks and saves the first answer of each, `verdict/<which>.json`, which nothing later changes: the town mark from `verdict_from` on,
    the second version's (bb/enginewn3.py) as soon as it has its mornings."""
    from bb import enginewn3
    from bb.enginestore import Store
    f = Store()
    have, new = f.names("verdict/"), {}
    read = {"second": enginewn3.mark} | ({"towns": towns_mark} if now.date() >= date.fromisoformat(str(cfg()["passmark"]["verdict_from"])) else {})
    for who, how in read.items():
        try:
            r = how(now)
        except Exception as e:  # noqa: BLE001
            print(f"the pass mark, {who}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        for k in ("rain", "temps"):
            n = f"verdict/{who}-{k}.json"
            if n not in have and r.get(k, {}).get("passes") is not None:
                new[n] = json.dumps({"read": f"{now:%Y-%m-%dT%H:%M:%SZ}", **r[k], "left_out": r["left_out"]}, indent=1).encode()
    if new:
        f.add(new, f"First verdict: {', '.join(sorted(n[8:-5] for n in new))}, {now:%d %b %Y}")
    return sorted(new)


def told(who: str, kind: str) -> str:
    """The first verdict as a line, "" while there is none. It stands whatever later mornings say."""
    from bb.enginestore import Store
    f, n = Store(), f"verdict/{who}-{kind}.json"
    tip = f.tip()
    if not tip or n not in f.names("verdict/", tip):
        return ""
    v = json.loads(f.read([n], tip)[n])
    quiet = f"; the engine gave no number on {len(v['silent'])}: {', '.join(v['silent'])}" if v.get("silent") else ""
    return f"  THE VERDICT, read {engine._t(v['read']):%d %b %Y} over {v['mornings']} mornings{quiet}: {'PASSES' if v['passes'] else 'DOES NOT PASS'}. It stands; the line above is today's score."


def towns(now: datetime | None = None) -> str:
    """The pass mark for towns, in plain lines, from the engine's own two branches."""
    now = now or datetime.now(UTC)
    r, c = towns_mark(now), cfg()["passmark"]
    out = [f"Towns the engine never learned from, mornings from {c['from_day']}. The mark: {c['less_pct']}% better than both Bluebird's rules and the plain Blend, over at least {c['least']} mornings."]
    for k, name in (("rain", "Any rain"), ("temps", "Highs and lows")):
        x = r[k]
        if not x["mornings"]:
            out.append(f"- {name}: no scored mornings yet, of {x['due']}." + (f" Silent: {', '.join(x['silent'])}." if x["silent"] else ""))
            continue
        out.append(f"- {name}: {'too early to say' if x['passes'] is None else 'PASSES' if x['passes'] else 'DOES NOT PASS'}. {x['than_today']:+.1f}% on Bluebird's rules, {x['than_blend']:+.1f}% on the Blend; {x['mornings']} of {x['due']} mornings, {x['forecasts']} forecasts, spoke on {x['spoke_pct']}%."
                   + (f" Middle number off by {x['off_f']} °F, the newest Blend's by {x['blend_off_f']}." if "off_f" in x else ""))
        out += [f"  Silent, so not counted: {', '.join(x['silent'])}."] if x["silent"] else []
        out += [v] if (v := told("towns", k)) else []
        out.append("  By days ahead (rules, Blend): " + "; ".join(f"{n}: {a:+.1f}%, {b:+.1f}%" for n, (a, b) in x["days"].items()) + ".")
        if "one_left_out" in x:
            o = x["one_left_out"]
            out.append(f"  Leaving out any one morning: {o['than_today'][0]:+.1f} to {o['than_today'][1]:+.1f}% on the rules, {o['than_blend'][0]:+.1f} to {o['than_blend'][1]:+.1f}% on the Blend.")
        if x.get("dated"):
            a, b = x["dated"]["without"], x["dated"]["all"]
            out.append(f"  Highs alone, without the towns that seem to write them on the wrong date: {a['than_today']:+.1f}% on the rules, {a['than_blend']:+.1f}% on the Blend, off by {a['off_f']} °F (with them {b['than_today']:+.1f}%, {b['than_blend']:+.1f}%, {b['off_f']} °F). It decides nothing.")
        if x.get("radar_only"):
            out.append(f"  By radar alone, without the gauges: {x['radar_only'][0]:+.1f}% on the rules, {x['radar_only'][1]:+.1f}% on the Blend.")
    return "\n".join(out + [f"- Left out: {d}, {w}." for d, w in r["left_out"].items()])


def first(folder: Path) -> str:
    """The past mornings, one kind a file (GitHub takes no file over 100 MB)."""
    files = {f"base/{f.name}": f.read_bytes() for f in sorted(folder.glob("*.npz.xz"))}
    lessons().add(files, "The past mornings the engine learns from")
    return f"{len(files)} files, {sum(map(len, files.values())) / 1e6:.0f} MB"


def ready() -> str:
    """Waits for the last file of the morning (the American model's 06Z run), up to `wait_min` a call: "ready", "again", or "late" once waiting is over."""
    now = datetime.now(UTC)
    end, start = _local(now, cfg()["run"]["wait_until"]), time.monotonic()
    u = f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{now:%Y%m%d}/06/atmos/gfs.t06z.pgrb2.0p25.f066.idx"
    while True:
        try:
            urllib.request.urlopen(urllib.request.Request(u, method="HEAD"), timeout=30).close()
            return "ready"
        except OSError:
            pass
        if datetime.now(UTC) >= end:
            return "late"
        if time.monotonic() - start > 60 * cfg()["run"]["wait_min"]:
            return "again"
        time.sleep(cfg()["run"]["wait_s"])


def main(argv: list[str]) -> int:
    job = argv[0] if argv else ""
    threads()
    if job == "morning":
        r = morning(save="--dry" not in argv)
        print(r.get("done") or json.dumps({k: r[k] for k in ("day", "cut", "made", "missing", "odd", "gaps", "retired", "pulled_s", "seconds")} | {"places": len(r["places"]), "numbers": sum(len(d) for p in r["places"] for d in p["days"].values())}))
    elif job == "ready":
        print(ready())
    elif job == "air":
        WORK.mkdir(parents=True, exist_ok=True)
        (WORK / f"air_{argv[1]}.json").write_text(json.dumps(air(argv[1])))
    elif job == "settle":
        print(settle())
    elif job == "score":
        print(score())
    elif job == "towns":
        print(towns())
    elif job == "dates":
        print(dates(Path(argv[1])))
    elif job == "first":
        print(first(Path(argv[1])))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
