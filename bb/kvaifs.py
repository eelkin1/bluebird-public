"""Would Europe's AI model (AIFS) make K-ville's odds better? A test, never live (ops/prereg/kville-aifs.md).

    python -m bb.kvaifs pull [--ens]    # past AIFS runs at KRDU, each one really posted by 4:22 pm (build only)
    python -m bb.kvaifs score [--write] # new formula against the live one, winter against winter"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import archive, backtest, btfit, btholdout, btleadfit, btscore, btstack, btwn3, btwn3lead, config, ens, grib

UTC = timezone.utc
ISS, CP = "16:22", "s"
LEADS = range(1, 8)
GOOGLE = "https://storage.googleapis.com/ecmwf-open-data"


def cfg() -> dict:
    return config.load("kvaifs")


def _tz() -> str:
    return config.load("climo")["night"]["tz"]


# ----- the nights and the run that was really out ----------------------------------------------------------------------
def standard_time(night: date) -> bool:
    """False from the March clock change on: K-ville is over by then."""
    march8 = date(night.year, 3, 8)
    return night.month > 6 or night < march8 + timedelta(days=(6 - march8.weekday()) % 7)


def nights() -> list[date]:
    out = []
    for f in (None, "holdout"):
        with btholdout.frame(f):
            out += [d for d in backtest.night_dates() if backtest.winter_of(d) in cfg()["winters"] and standard_time(d)]
    return sorted(set(out))


def valids(night: date) -> list[datetime]:
    """The native times of a night at or before shift start."""
    end = backtest.checkpoint_utc(night, backtest.shift_start(night), _tz())
    start = backtest.checkpoint_utc(night, "18:00", _tz())
    t0 = datetime(night.year, night.month, night.day, tzinfo=UTC)
    ts = [t0 + timedelta(days=d, hours=h) for d in (0, 1) for h in cfg()["valid_utc"]]
    return [t for t in ts if start <= t <= end]


def runs(issued: datetime) -> list[datetime]:
    """00, 06 and 12Z runs before `issued`, newest first (18Z can't be out by 4:22 pm)."""
    t = issued.replace(minute=0, second=0, microsecond=0)
    return [t - timedelta(hours=k) for k in range(int(cfg()["runs_back_h"]) + 1) if (t - timedelta(hours=k)).hour in (0, 6, 12)]


def posted(xml: str) -> dict[str, datetime]:
    """{key: posting time} from one bucket listing."""
    return {k: datetime.strptime(t[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
            for k, t in re.findall(r"<Key>(.*?)</Key><LastModified>(.*?)</LastModified>", xml)}


def choose(issued: datetime, want: list[datetime], listing) -> tuple[datetime, str, datetime] | None:
    """(run, folder, last posting time): the newest run whose every needed file was up before `issued`."""
    c = cfg()
    for t in runs(issued):
        for folder in c["folders"]:
            up = listing(f"{t:%Y%m%d}/{t:%H}z/{folder}/")
            keys = [c["file"].format(t=t, folder=folder, f=int((v - t).total_seconds() // 3600)) + x for v in want for x in (".grib2", ".index")]
            if all(k in up and up[k] < issued for k in keys):
                return t, folder, max(up[k] for k in keys)
    return None


# ----- pull (build only) -----------------------------------------------------------------------------------------------
_AWS = threading.Semaphore(3)     # AWS answers 503 to everyone much of the time: few at once, and patient


def _aws(path: str, rng: str | None = None) -> bytes:   # pragma: no cover - network
    end = time.time() + 540
    while True:
        try:
            with _AWS:
                return grib.raw_get(f"{cfg()['bucket']}/{path}", rng, timeout=60)
        except OSError as e:
            if getattr(e, "code", None) == 404 or time.time() > end:
                raise
        time.sleep(random.uniform(1, 6))


def _get(path: str, rng: str | None = None) -> bytes:   # pragma: no cover - network
    """One file or range: Google's copy, then AWS (the bytes are the same)."""
    for k in range(4):
        try:
            return grib.raw_get(f"{GOOGLE}/{path}", rng, timeout=60)
        except OSError as e:
            if getattr(e, "code", None) == 404:
                break
            time.sleep(1.5 ** k)
    return _aws(path, rng)


def _google_times(prefix: str) -> dict[str, datetime]:   # pragma: no cover - network
    for k in range(4):
        try:
            d = json.loads(grib.raw_get(f"{GOOGLE.replace('ecmwf-open-data', 'storage/v1/b/ecmwf-open-data/o')}?maxResults=1000&fields=items(name,timeCreated)&prefix={prefix}", None, 60))
            return {x["name"]: datetime.strptime(x["timeCreated"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC) for x in d.get("items", [])}
        except OSError:
            time.sleep(1.5 ** k)
    return {}


def _listing(prefix: str) -> dict[str, datetime]:   # pragma: no cover - network
    """{key: when it was posted}, by AWS's clock. Google's copy is made afterwards, so its time is asked first, being
    quicker to read: where even the copy was in time, so was the file."""
    day, hour = prefix[:8], int(prefix[9:11])
    g = _google_times(prefix)
    if hour == 12 and g and max(g.values()) < datetime.strptime(day + "2100", "%Y%m%d%H%M").replace(tzinfo=UTC):
        return g
    return posted(_aws(f"?list-type=2&max-keys=1000&prefix={prefix}").decode())


def _temps(path: str, numbers: int | None = None) -> dict[int, float]:   # pragma: no cover - network
    """{member (0 = the single run): K at KRDU} of one step's file."""
    p = config.place(cfg()["point"])
    out = {}
    for r in ens.parse_ecmwf_index(_get(path + ".index").decode()):
        n = int(r.get("number") or 0)
        if r.get("levtype") == "sfc" and r["param"] == "2t" and (numbers is None or 1 <= n <= numbers):
            a = int(r["_offset"])
            out[n] = round(grib.point_value(_get(path + ".grib2", f"bytes={a}-{a + int(r['_length']) - 1}"), p["lat"], p["lon"]).value, 2)
    return out


def _copy():   # pragma: no cover - network
    """dynamical.org's open copy of the same forecasts (AWS refuses most reads of January and February 2025, which Google's
    copy lacks). The same numbers to 0.06 K wherever both read the same folder, which is never the experimental one.
    uv run --with icechunk --with xarray --with zarr python -m bb.kvaifs pull --copy"""
    import icechunk
    import xarray as xr
    s = icechunk.s3_storage(bucket="dynamical-ecmwf-aifs-single", prefix="ecmwf-aifs-single-forecast/v0.1.0.icechunk", region="us-west-2", anonymous=True)
    p = config.place(cfg()["point"])
    ds = xr.open_zarr(icechunk.Repository.open(s).readonly_session("main").store, chunks=None)
    series = ds["temperature_2m"].sel(latitude=p["lat"], longitude=p["lon"], method="nearest")

    def read(t: datetime, vs: list[datetime]) -> dict[str, float]:
        a = series.sel(init_time=np.datetime64(f"{t:%Y-%m-%dT%H:%M}")).load()
        return {ens.utc_text(v): round(float(a.sel(lead_time=np.timedelta64(v - t))) + 273.15, 2) for v in vs}
    return read


def pull(ensemble: bool = False, workers: int = 24, copy: bool = False) -> None:   # pragma: no cover - network
    c = cfg()
    out = config.ROOT / c["data"] / ("ens.jsonl" if ensemble else "single.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    have = {json.loads(x)["issued"] for x in out.read_text().splitlines()} if out.exists() else set()
    copy_read = _copy() if copy else None
    want = defaultdict(list)
    for n in nights():
        if not ensemble or backtest.winter_of(n) == max(c["winters"]):
            for d in LEADS:
                want[n - timedelta(days=d - 1)].append(n)

    def one(day: date) -> dict:
        issued = archive.issuance_utc(day, c["issued_local"], _tz())
        vs = sorted({v for n in want[day] for v in valids(n)})
        if ensemble:
            t = next(t for t in runs(issued))
            path = lambda v: c["ens_file"].format(t=t, f=int((v - t).total_seconds() // 3600))
            up = _listing(path(vs[0]).rsplit("/", 1)[0] + "/")
            late = [v for v in vs if path(v) + ".grib2" not in up or up[path(v) + ".grib2"] >= issued]
            if late:
                return {"issued": day.isoformat(), "gap": f"{len(late)} files late or missing"}
            return {"issued": day.isoformat(), "init": f"{t:%Y-%m-%dT%HZ}", "t": {ens.utc_text(v): _temps(path(v), c["ens_members"]) for v in vs}}
        got = choose(issued, vs, _listing)
        if got is None:
            return {"issued": day.isoformat(), "gap": "no run posted in time"}
        t, folder, last = got
        if copy_read:
            if "experimental" in folder:
                raise OSError(f"{day}: {folder} isn't what the copy holds")
            return {"issued": day.isoformat(), "init": f"{t:%Y-%m-%dT%HZ}", "folder": folder, "posted": ens.utc_text(last), "read_from": "dynamical.org",
                    "t": copy_read(t, vs)}
        return {"issued": day.isoformat(), "init": f"{t:%Y-%m-%dT%HZ}", "folder": folder, "posted": ens.utc_text(last),
                "t": {ens.utc_text(v): _temps(c["file"].format(t=t, folder=folder, f=int((v - t).total_seconds() // 3600)))[0] for v in vs}}

    days = [d for d in sorted(want, reverse=True) if d.isoformat() not in have]
    with ThreadPoolExecutor(workers) as pool, open(out, "a") as f:
        for x in as_completed([pool.submit(one, d) for d in days]):
            try:
                r = x.result()
            except OSError as e:       # asked for again next time
                print(f"not read: {e}")
                continue
            f.write(json.dumps(r) + "\n")
            f.flush()
    print(f"{len(days)} days asked for, to {out.relative_to(config.ROOT)}")


def load(name: str = "single") -> dict[str, dict]:
    p = config.ROOT / cfg()["data"] / f"{name}.jsonl"
    return {r["issued"]: r for r in map(json.loads, p.read_text().splitlines()) if "gap" not in r}


# ----- the input -------------------------------------------------------------------------------------------------------
def lowest(rec: dict | None, night: date) -> float | None:
    if not rec:
        return None
    v = [rec["t"].get(ens.utc_text(t)) for t in valids(night)]
    return None if not v or any(x is None for x in v) else min(v)


def aifs_x(t_k: float, lead: int, lines: dict, w32: float) -> float:
    s = cfg()["spread_k"]
    s = s["night1"] + s["per_night"] * (lead - 1)
    p = w32 * btwn3._phi((lines["h32"] - t_k) / s) + (1 - w32) * btwn3._phi((lines["h31"] - t_k) / s)
    return btfit.L(p, tuple(config.load("backtest")["fit"]["logit_clip"]))


# ----- the live formulas, refitted without some winters ----------------------------------------------------------------
class Data:
    """Both slices' stored inputs, held once so they can be recomputed at any line."""

    def __init__(self):
        self.raw, self.lead, self.grid, self.rec = {}, {}, {}, load()
        for f in (None, "holdout"):
            with btholdout.frame(f):
                self.raw[f] = btwn3.WN3Raw(btscore.Raw(), btwn3.load_station(None))
                self.lead[f], self.grid[f] = btleadfit.load_raw(), btwn3lead.load_grid(None)

    def rows(self, line_k: float | None = None) -> tuple[dict, dict]:
        """({slice: night-1 rows}, {slice: nights 2-7 rows}); at a single line the label is recomputed there."""
        lines = None if line_k is None else {"h32": line_k, "h31": line_k}
        w = None if line_k is None else 1.0
        w32 = float(config.load("kville")["threshold"]["w32"]) if w is None else w
        one, many = {}, {}
        for f in (None, "holdout"):
            with btholdout.frame(f):
                a = [r for r in self.raw[f].table(lines, w) if r["issuance"] == ISS]
                b = btwn3lead.add_wn3(btleadfit.table(self.lead[f], lines), self.grid[f], CP, lines, w32)
            for r in a + b:
                n = date.fromisoformat(r["night"])
                r["lead"], r["slice"] = r.get("lead", 1), f or "main"
                if line_k is not None:
                    m = r[f"krdu_min_{CP}_k"]
                    r[f"y_{CP}"] = None if m is None else float(m < line_k - 1e-9)
                t = lowest(self.rec.get((n - timedelta(days=r["lead"] - 1)).isoformat()), n) if standard_time(n) else None
                r["x_aifs"] = None if t is None else aifs_x(t, r["lead"], lines or backtest.lines_k(), w32)
            one[f], many[f] = a, b
        return one, many


def live_logit(kind: str, rows: dict, drop: set[int], w: int) -> list[dict]:
    """Winter w's usable nights in both slices, with the shipped formula's logit, fitted on slice J without `drop`."""
    test = [r for f in rows for r in rows[f] if r["winter"] == w and r["x_aifs"] is not None]
    train = [r for r in rows[None] if r["winter"] not in drop]
    if kind == "night1":
        names = btfit.inputs("S", ISS)
        test = btfit.usable(test, names, CP)
        lg = btstack.Stacked().fit(train, ISS, CP).logit(btfit.matrix(test, names, CP))
    else:
        test = btleadfit.usable(test, CP, btwn3lead.C_IN)
        m = btleadfit.Pooled(inputs=btwn3lead.C_IN).fit(btleadfit.usable(train, CP, btwn3lead.C_IN), CP)
        lg = m._design(test) @ m.beta
    return [{"night": r["night"], "lead": r["lead"], "winter": w, "week": date.fromisoformat(r["night"]).isocalendar()[1], "slice": r["slice"],
             "y": r[f"y_{CP}"], "x": r["x_aifs"], "live": float(g)} for r, g in zip(test, lg)]


# ----- the added vote --------------------------------------------------------------------------------------------------
def design(rows: list[dict], form: str) -> tuple[np.ndarray, np.ndarray]:
    """(columns, prior SDs). new: a + (b + b1 (night - 2)) (x - live'); control: a; stack: a + b x (reported only)."""
    p, one = cfg()["prior_sd"], np.ones(len(rows))
    if form == "control":
        return one[:, None], np.array([p["a"]])
    if form == "stack":
        return np.column_stack([one, [r["x"] / 2.5 for r in rows]]), np.array([1.5, 1.0])
    clip = btfit.L(1.0)
    d = np.array([r["x"] - min(max(r["live"], -clip), clip) for r in rows])
    t = np.array([r["lead"] - 2 for r in rows], float)
    if all(r["lead"] == 1 for r in rows):
        return np.column_stack([one, d]), np.array([p["a"], p["b"]])
    return np.column_stack([one, d, t * d]), np.array([p["a"], p["b"], p["b_lead"]])


def solve(X: np.ndarray, y: np.ndarray, sd: np.ndarray, off: np.ndarray) -> np.ndarray:
    """btfit.fit_map's answer, with each step halved until it helps. Two of the 72 fits ran away without that."""
    def loss(b):
        e = off + X @ b
        return float(np.sum(np.logaddexp(0, e) - y * e) + 0.5 * np.sum((b / sd) ** 2))
    b = np.zeros(X.shape[1])
    for _ in range(200):
        p = _sig(off + X @ b)
        step = np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]) + np.diag(1 / sd ** 2), X.T @ (y - p) - b / sd ** 2)
        k, now = 1.0, loss(b)
        while k > 1e-9 and loss(b + k * step) > now + 1e-12:
            k /= 2
        b = b + k * step
        if np.max(np.abs(k * step)) < 1e-9:
            break
    return b


def _sig(e):
    return 1 / (1 + np.exp(-np.clip(e, -700, 700)))


def fit(rows: list[dict], form: str = "new") -> np.ndarray:
    X, sd = design(rows, form)
    return solve(X, np.array([r["y"] for r in rows]), sd, np.array([r["live"] for r in rows]))


def predict(beta: np.ndarray, rows: list[dict], form: str = "new") -> np.ndarray:
    return _sig(np.array([r["live"] for r in rows]) + design(rows, form)[0] @ beta)


def crossed(kind: str, rows: dict) -> list[dict]:
    """Each winter predicted by the other: rows with p_live, p_new, p_control, p_stack, p_aifs."""
    ws, out = cfg()["winters"], []
    for w in ws:
        test = live_logit(kind, rows, {w}, w)
        train = [r for v in ws if v != w for r in live_logit(kind, rows, {w, v}, v)]
        ps = {k: predict(fit(train, k), test, k) for k in ("new", "control", "stack")}
        ps["half"] = predict(np.array([0.0, 0.5, 0.0][:2 if kind == "night1" else 3]), test)       # after the fact: half and half, nothing learned
        for i, r in enumerate(test):
            out.append(r | {f"p_{k}": float(v[i]) for k, v in ps.items()} | {"p_live": 1 / (1 + math.exp(-r["live"])), "p_aifs": 1 / (1 + math.exp(-r["x"]))})
    return out


# ----- the silent run --------------------------------------------------------------------------------------------------
def logged(root: Path, day: date) -> dict[int, float]:
    """{nights ahead: the cold odds K-ville shipped} at that day's 4:22 pm run, from the ledger."""
    out = {}
    for p in sorted((root / "ledger" / f"{day:%Y/%m/%d}").glob("a*.jsonl")):
        for r in map(json.loads, filter(None, p.read_text().splitlines())):
            if str(r.get("issuer", "")).startswith("kville_q_") and r.get("shipped") and r.get("status") == "ok":
                out[int(r["lead"])] = float(r["p_raw"])
    return out


def beside(day: date, temps: dict[str, float], q: dict[int, float]) -> list[dict]:
    """One row a night: K-ville's own number, AIFS alone, the registered form and half and half, all frozen."""
    w, rows = cfg()["silent"]["weights"], []
    for lead in LEADS:
        n = day + timedelta(days=lead - 1)
        t = lowest({"t": temps}, n)
        if t is None or lead not in q:
            continue
        r = {"night": n.isoformat(), "lead": lead, "x": aifs_x(t, lead, backtest.lines_k(), float(config.load("kville")["threshold"]["w32"])),
             "live": btfit.L(q[lead], (1e-4, 1 - 1e-4))}
        half = [0.0, 0.5] if lead == 1 else [0.0, 0.5, 0.0]
        rows.append({"night": r["night"], "lead": lead, "t_k": t, "p_live": q[lead], "p_aifs": round(float(_sig(r["x"])), 4),
                     "p_registered": round(float(predict(np.array(w["night1" if lead == 1 else "nights2_7"]), [r])[0]), 4),
                     "p_half": round(float(predict(np.array(half), [r])[0]), 4)})
    return rows


def daily(root: Path, now: datetime, run: str, get=grib.http_get, decode=grib.point_value) -> list[Path]:
    """Each of the last days' 12Z runs not saved yet, once K-ville's 4:22 pm run of that day is over."""
    c, out = cfg()["silent"], []
    d, p, today = root / c["dir"], config.place(cfg()["point"]), now.astimezone(ZoneInfo(_tz())).date()
    for back in range(int(c["days_back"]), 0, -1):
        day = today - timedelta(days=back)
        if not c["first"] <= day <= c["last"] or list(d.glob(f"{day}-*.json")):
            continue
        t, temps = datetime(day.year, day.month, day.day, 12, tzinfo=UTC), {}
        for v in sorted({v for lead in LEADS for v in valids(day + timedelta(days=lead - 1))}):
            u = f"{c['base']}/" + cfg()["file"].format(t=t, folder=cfg()["folders"][0], f=int((v - t).total_seconds() // 3600))
            r = next(x for x in ens.parse_ecmwf_index(get(u + ".index", None).decode()) if x["param"] == "2t" and x["levtype"] == "sfc")
            a = int(r["_offset"])
            temps[ens.utc_text(v)] = round(decode(get(u + ".grib2", f"bytes={a}-{a + int(r['_length']) - 1}"), p["lat"], p["lon"]).value, 2)
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{day}-{run}.json"
        f.write_text(json.dumps({"issued": day.isoformat(), "init": f"{t:%Y-%m-%dT%HZ}", "run": run, "t": temps, "nights": beside(day, temps, logged(root, day))}) + "\n")
        out.append(f)
    return out


# ----- scores ----------------------------------------------------------------------------------------------------------
def brier(rows: list[dict], k: str) -> float:
    return float(np.mean([(r[f"p_{k}"] - r["y"]) ** 2 for r in rows]))


def gain_range(rows: list[dict], k: str = "new") -> list[float]:
    """90% range of (live's Brier - k's), whole weeks redrawn."""
    p, by = cfg()["pass"], defaultdict(list)
    for r in rows:
        by[r["winter"], r["week"]].append((r["p_live"] - r["y"]) ** 2 - (r[f"p_{k}"] - r["y"]) ** 2)
    s = np.array([[sum(v), len(v)] for _, v in sorted(by.items())])
    d = s[np.random.default_rng(p["seed"]).integers(0, len(s), (p["draws"], len(s)))].sum(axis=1)
    return [round(float(q), 5) for q in np.quantile(d[:, 0] / d[:, 1], [(1 - p["level"]) / 2, (1 + p["level"]) / 2])]


def in_season(r: dict) -> bool:
    a, b = cfg()["season"]
    return a <= r["night"][5:] <= b


def verdict(rows: list[dict], lines_live: float, lines_new: float) -> dict:
    b = {k: brier(rows, k) for k in ("live", "new", "control")}
    lo, hi = gain_range(rows)
    sea = [r for r in rows if in_season(r)]
    ws = {w: [r for r in rows if r["winter"] == w] for w in sorted({r["winter"] for r in rows})}
    t = {"1 gain of 3% or more": 1 - b["new"] / b["live"] >= cfg()["pass"]["gain_share"], "2 range above zero": lo > 0,
         "3 better in each winter": all(brier(v, "new") < brier(v, "live") for v in ws.values()),
         "4 better over 28-36 F": lines_new < lines_live, "5 better than the control": b["new"] < b["control"],
         "6 not worse in tenting season": brier(sea, "new") <= brier(sea, "live")}
    return {"tests": t, "verdict": "clear win" if all(t.values()) else ("clear loss" if hi < 0 else "unclear"),
            "gain_pct": round(100 * (1 - b["new"] / b["live"]), 1), "gain_range": [lo, hi], "gain_range_pct": [round(100 * x / b["live"], 1) for x in (lo, hi)]}


def table(rows: list[dict]) -> dict:
    ks = ("live", "new", "control", "stack", "aifs", "half")
    return {"n": len(rows), "events": round(sum(r["y"] for r in rows), 1)} | {k: round(brier(rows, k), 5) for k in ks}


def evaluate() -> dict:
    data = Data()
    base = dict(zip(("night1", "nights2_7"), data.rows()))
    cr = {k: crossed(k, v) for k, v in base.items()}
    keep = {k: {(r["night"], r["lead"]) for r in v} for k, v in cr.items()}
    tib: dict = {k: defaultdict(list) for k in cr}
    for f in config.load("backtest")["score"]["tib_lines_f"]:
        for k, v in zip(cr, data.rows((f - 32) * 5 / 9 + 273.15)):
            got = [r for r in crossed(k, v) if (r["night"], r["lead"]) in keep[k]]
            for m in ("live", "new", "control", "half"):
                tib[k][m].append(brier(got, m))
    out: dict = {"prereg": "ops/prereg/kville-aifs.md"}
    for k, rows in cr.items():
        lines = {m: round(float(np.mean(v)), 5) for m, v in tib[k].items()}
        full = [r for w in cfg()["winters"] for r in live_logit(k, base[k], {w}, w)]
        big = [r for r in rows if abs(r["p_new"] - r["p_live"]) >= 0.10]
        after = verdict([r | {"p_new": r["p_half"]} for r in rows], lines["live"], lines["half"])
        out[k] = verdict(rows, lines["live"], lines["new"]) | {"half_after_the_fact": after,
            "brier": table(rows), "lines_28_36": lines, "by_winter": {str(w): table([r for r in rows if r["winter"] == w]) for w in cfg()["winters"]},
            "season": table([r for r in rows if in_season(r)]), "by_lead": {str(d): table(s) for d in LEADS if (s := [r for r in rows if r["lead"] == d])},
            "mean": {m: round(float(np.mean([r[f"p_{m}"] for r in rows])), 4) for m in ("live", "new", "aifs", "half")} | {"happened": round(float(np.mean([r["y"] for r in rows])), 4)},
            "weights_by_test_winter": {str(w): fit([r for v in cfg()["winters"] if v != w for r in live_logit(k, base[k], {w, v}, v)]).round(4).tolist() for w in cfg()["winters"]},
            "weights_both_winters": fit(full).round(6).tolist(),
            "moved_10_points": {"n": len(big), "new_closer": sum(abs(r["p_new"] - r["y"]) < abs(r["p_live"] - r["y"]) for r in big),
                                "nights": [[r["night"], r["lead"], round(r["p_live"], 2), round(r["p_new"], 2), r["y"]] for r in big]}}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvaifs")
    ap.add_argument("cmd", choices=["pull", "score"])
    ap.add_argument("--ens", action="store_true")
    ap.add_argument("--copy", action="store_true")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "pull":
        pull(a.ens, copy=a.copy)
        return 0
    res = evaluate()
    print(json.dumps(res, indent=1))
    if a.write:
        (config.ROOT / "reports" / "kville_aifs.json").write_text(json.dumps(res, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
