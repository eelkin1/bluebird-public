"""`bb wn3 fetch`: the wn3-fetch task's whole job (Product Document section 24; side level WN3).

Runs only in the `example-models` environment (BLUEBIRD_ROLE=wn3). Each run:

6. writes one guidance-history record (system "wn3") per live case event it can score into
   ledger/guidance/<yyyy>/<mm>/<dd>/<RUN>.jsonl, which the run step commits to main with
   bb.commit (segment 5), so `bb trend` treats WN3 like any other system.

The only thing for main is that guidance file; the code never commits anything else.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import config, events, guidance, net, wn3, wn3bq

DIR_RE = re.compile(r"^(\d{8}T\d{2}Z)/([a-z0-9_]+)_(station|surface)\.npz$")
STATUS = "status.npz"


def _cfg() -> dict:
    return config.load("wn3")


# ----- which run, which hours ------------------------------------------------------------------
def newest_landed(getter, now: datetime, cfg: dict, lookback_h: int = 36) -> datetime | None:
    """Newest main-cycle init whose store's metadata exists (404 = not landed yet)."""
    t = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    t -= timedelta(hours=t.hour % 6)
    for _ in range(lookback_h // 6 + 1):
        if now - t >= timedelta(seconds=int(cfg["cycles"]["arrival_after_init_s"]["main"]) - 3600):
            try:
                getter(wn3.store_url(t, cfg) + "/zarr.json", None)
                return t
            except FileNotFoundError:
                pass
        t -= timedelta(hours=6)
    return None


def night_for(init: datetime, landed: datetime, tz: str, cfg: dict) -> tuple[date, datetime, datetime]:
    """The night a run serves: the first night whose end (07:00 local) is after the run landed.
    Returns (night date, window start UTC, window end UTC)."""
    f = cfg["fetch"]
    zone = ZoneInfo(tz)
    sh, sm = map(int, f["night_start"].split(":"))
    eh, em = map(int, f["night_end"].split(":"))
    d = landed.astimezone(zone).date() - timedelta(days=1)
    while True:
        end = datetime(d.year, d.month, d.day, eh, em, tzinfo=zone) + timedelta(days=1)
        if end > landed:
            start = datetime(d.year, d.month, d.day, sh, sm, tzinfo=zone)
            return d, start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        d += timedelta(days=1)


def window_leads(init: datetime, start: datetime, end: datetime) -> list[int]:
    """Whole lead hours from start to end inclusive (lead 0 does not exist in the store)."""
    first = int((start - init).total_seconds() // 3600)
    last = int((end - init).total_seconds() // 3600)
    return [h for h in range(max(first, 1), last + 1)]


# ----- case events WN3 can score --------------------------------------------------------------
def case_events(now: datetime, cfg: dict, root: Path | None = None) -> list[tuple[str, events.Event, str]]:
    """(case, event, fetch place) for every temperature event not yet over at a fetch place."""
    root = root or config.ROOT / "cases"
    places = config.load("places")["places"]
    near = float(cfg["fetch"]["event_near_deg"])
    out = []
    for qpath in sorted(root.glob("*/question.json")):
        try:
            q = json.loads(qpath.read_text())
        except (OSError, ValueError):
            continue
        for ej in q.get("events", []):
            try:
                ev = events.parse(ej)
            except (events.EventError, KeyError, TypeError, ValueError):
                continue
            if ev.kind not in ("temp_min", "temp_max") or ev.end <= now:
                continue
            for name in cfg["fetch"]["places"]:
                p = places[name]
                if abs(p["lat"] - ev.lat) <= near and abs(p["lon"] - ev.lon) <= near:
                    out.append((q.get("case", qpath.parent.name), ev, name))
                    break
    return out


def event_leads(init: datetime, ev: events.Event) -> list[int]:
    return window_leads(init, ev.start, ev.end - timedelta(hours=1)) if ev.end > ev.start else []


def event_record(series: wn3.PointSeries, case_id: str, ev: events.Event, run: str, now: datetime,
                 cfg: dict) -> dict | None:
    """WN3's chance for one event from the hourly percentiles: the largest hourly chance of
    crossing the line over the window (the pre-registered K-ville form, single threshold), and
    the window extreme of p10/p50/p90. None unless every hour of the window is in the series."""
    var = cfg["variables"]["station"][0]
    k = cfg["kville"]
    pos = {int(h): n for n, h in enumerate(series.lead_h)}
    hours = event_leads(series.init, ev)
    if not hours or any(h not in pos for h in hours):
        return None
    idx = [pos[h] for h in hours]
    p10, p50, p90 = (series.values[f"{var}_{s}"][idx] for s in ("p10", "p50", "p90"))
    probs = []
    for a, b, c in zip(p10, p50, p90):
        sigma = max((c - a) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
        below = wn3._phi((ev.threshold - b) / sigma)
        probs.append(below if ev.kind == "temp_min" else 1 - below)
    ext = np.min if ev.kind == "temp_min" else np.max
    return {"schema": guidance.SCHEMA, "sig": guidance.signature(ev), "case": case_id, "event": ev.id,
            "kind": ev.kind, "place": ev.place, "run": run,
            "recorded_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "system": "wn3", "cycle_utc": series.init.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "p": round(float(max(probs)), 4), "p_method": "max_hourly", "members": None,
            "pcts": {"10": round(float(ext(p10)), 3), "50": round(float(ext(p50)), 3),
                     "90": round(float(ext(p90)), 3)}}


# ----- reads -----------------------------------------------------------------------------------
def station_series(group, place: str, leads: list[int], cfg: dict) -> wn3.PointSeries:
    return station_series_many(group, [place], leads, cfg)[place]


def station_series_many(group, places: list[str], leads: list[int], cfg: dict) -> dict[str, wn3.PointSeries]:
    return wn3.open_points(group, places, cfg["variables"]["station"][:1], cfg=cfg, leads=leads,
                           stats=cfg["fetch"]["station_stats"])


def surface_series(session, place: str, init: datetime, cfg: dict, log: list,
                   quota: dict | None = None) -> wn3.PointSeries:
    bq = cfg["bigquery"]
    p = config.load("places")["places"][place]
    stats = cfg["fetch"]["surface_stats"]
    merged: dict[int, dict] = {}
    cell = None
    for var in cfg["variables"]["surface"]:
        limit = quota_room(quota, bq)
        cols = [cfg["summary"]["stat_name"].format(var=var, stat=s) for s in stats]
        sql = wn3bq.point_sql("surface", p["lat"], p["lon"], init, cols, cfg=bq)
        est = wn3bq.run_query(session, sql, dry_run=True, cfg=bq)["bytes_processed"]
        groups = [cols] if est <= limit else [[c] for c in cols]
        for g in groups:
            if len(groups) > 1:
                sql = wn3bq.point_sql("surface", p["lat"], p["lon"], init, g, cfg=bq)
                est = wn3bq.run_query(session, sql, dry_run=True, cfg=bq)["bytes_processed"]
            if est > limit:
                if quota is not None and limit < int(bq["sandbox_estimate_max"]):
                    raise QuotaLow(f"{g[0]}: estimate {est / 1e9:.0f} GB, but only {limit / 1e9:.0f} GB "
                                   "of this month's free BigQuery quota is left")
                raise RuntimeError(f"{g[0]}: estimate {est / 1e9:.0f} GB is over the sandbox limit")
            r = wn3bq.run_query(session, sql, cfg=bq,
                                max_bytes=min(int(bq["max_bytes_billed"]), int(est * 1.05) + 100_000_000))
            billed = r["bytes_billed"] or r["bytes_processed"]
            if quota is not None:
                quota["billed"] += int(billed)
            log.append({"query": var, "columns": len(g), "estimate_gb": round(est / 1e9, 1),
                        "billed_gb": round(billed / 1e9, 3)})
            if billed > int(bq["query_stop_billed"]):
                raise RuntimeError(f"{var}: billed {billed / 1e9:.2f} GB, above the 1 GB stop")
            for row in r["rows"]:
                merged.setdefault(int(row["hours"]), {}).update(row)
                cell = cell or (float(row["cell_lat"]), float(row["cell_lon"]))
    hours = sorted(merged)
    if not hours:
        raise LookupError(f"BigQuery has no surface rows for {init:%Y-%m-%dT%HZ} at {place}")
    if np.any(np.diff(hours) != 1):
        raise ValueError("surface hours are not a continuous 1-hour axis")
    s = wn3.PointSeries(place, init, np.array(hours, dtype=int), partial_stats=True)
    s.cells["surface"] = cell
    for var in cfg["variables"]["surface"]:
        for st in stats:
            key = cfg["summary"]["stat_name"].format(var=var, stat=st)
            s.values[key] = np.array([float(merged[h][key]) if merged[h].get(key) is not None
                                      else np.nan for h in hours])
    return s


# ----- the cache branch ------------------------------------------------------------------------
def _git(args: list[str], cwd: Path, env: dict | None = None, data: bytes | None = None) -> bytes:
    r = subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True,
                       env={**os.environ, **(env or {})})
    if r.returncode:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.decode(errors='replace')[:300]}")
    return r.stdout


def read_cache(repo: Path, branch: str, remote: str = "origin") -> dict[str, bytes]:
    """Every file on the cache branch (empty if it does not exist yet)."""
    try:
        _git(["fetch", "--depth", "1", remote, f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"], repo)
    except RuntimeError as exc:
        if "couldn't find remote ref" in str(exc) or "not found" in str(exc):
            return {}
        raise
    ref = f"refs/remotes/{remote}/{branch}"
    names = _git(["ls-tree", "-r", "--name-only", ref], repo).decode().split("\n")
    return {n: _git(["show", f"{ref}:{n}"], repo) for n in names if n}


def write_cache(repo: Path, branch: str, files: dict[str, bytes], message: str, remote: str = "origin",
                push: bool = True) -> str:
    """Replace the branch with ONE orphan commit holding `files` (the one force push Bluebird
    allows: the branch is disposable by design and never holds history)."""
    with tempfile.TemporaryDirectory() as td:
        env = {"GIT_INDEX_FILE": str(Path(td) / "index"), "GIT_AUTHOR_NAME": "example-models",
               "GIT_AUTHOR_EMAIL": "wn3@bluebird.invalid", "GIT_COMMITTER_NAME": "example-models",
               "GIT_COMMITTER_EMAIL": "wn3@bluebird.invalid"}
        for name, data in sorted(files.items()):
            sha = _git(["hash-object", "-w", "--stdin"], repo, env, data).decode().strip()
            _git(["update-index", "--add", "--cacheinfo", f"100644,{sha},{name}"], repo, env)
        tree = _git(["write-tree"], repo, env).decode().strip()
        commit = _git(["commit-tree", tree, "-m", message], repo, env).decode().strip()
    if push:
        _git(["push", "--force", remote, f"{commit}:refs/heads/{branch}"], repo)
    return commit


def prune(files: dict[str, bytes], now: datetime, cfg: dict) -> dict[str, bytes]:
    """Keep products whose run is within keep_h hours; drop anything not matching the layout."""
    keep = timedelta(hours=int(cfg["cache"]["keep_h"]))
    out = {}
    for name, data in files.items():
        m = DIR_RE.match(name)
        if m and now - datetime.strptime(m.group(1), "%Y%m%dT%HZ").replace(tzinfo=timezone.utc) <= keep:
            out[name] = data
    return out


def status_product(init: datetime, fetched: datetime, late: bool, night: date) -> bytes:
    arrays = {"wn3__init_unix_s": np.array([int(init.timestamp())], dtype="i8"),
              "wn3__fetched_unix_s": np.array([int(fetched.timestamp())], dtype="i8"),
              "wn3__late": np.array([int(late)], dtype="i8"),
              "wn3__night_ymd": np.array([int(night.strftime("%Y%m%d"))], dtype="i8")}
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def read_status(data: bytes) -> dict:
    with np.load(io.BytesIO(data), allow_pickle=False) as z:
        for k in z.files:
            if not wn3._KEY.match(k) or z[k].dtype != np.dtype("i8"):
                raise ValueError(f"unexpected status field {k[:40]!r}")
        v = {k[len("wn3__"):]: int(z[k][0]) for k in z.files}
    return {"init": datetime.fromtimestamp(v["init_unix_s"], tz=timezone.utc),
            "fetched": datetime.fromtimestamp(v["fetched_unix_s"], tz=timezone.utc),
            "late": bool(v["late"]), "night_ymd": v["night_ymd"]}


def status_line(st: dict) -> str:
    return f"WN3 cycle {st['init']:%HZ} {'late' if st['late'] else '✓'}"


# ----- numbers-only side products: arrivals and quota -------------------------------------------
ARRIVALS = "arrivals.npz"
QUOTA = "quota.npz"
SIDE = (STATUS, ARRIVALS, QUOTA)


class QuotaLow(RuntimeError):
    """The month's remaining free bytes are below what a query's estimate needs."""


def _npz(arrays: dict[str, list[int]]) -> bytes:
    buf = io.BytesIO()
    np.savez_compressed(buf, **{f"wn3__{k}": np.array(v, dtype="i8") for k, v in arrays.items()})
    return buf.getvalue()


def _read_npz(data: bytes) -> dict[str, np.ndarray]:
    with np.load(io.BytesIO(data), allow_pickle=False) as z:
        for k in z.files:
            if not wn3._KEY.match(k) or z[k].dtype != np.dtype("i8"):
                raise ValueError(f"unexpected field {k[:40]!r}")
        return {k[len("wn3__"):]: z[k].copy() for k in z.files}


def read_arrivals(data: bytes | None) -> dict[int, list[int]]:
    """{init unix s: [first seen in files unix s, first seen in BigQuery unix s or 0]}."""
    if not data:
        return {}
    v = _read_npz(data)
    return {int(i): [int(f), int(b)] for i, f, b in zip(v["init_unix_s"], v["files_seen_unix_s"],
                                                        v["bq_seen_unix_s"])}


def arrivals_product(arr: dict[int, list[int]], now: datetime, cfg: dict) -> bytes:
    keep = int(cfg["cache"]["arrivals_keep_days"]) * 86400
    rows = sorted((i, f, b) for i, (f, b) in arr.items() if now.timestamp() - i <= keep)
    return _npz({"init_unix_s": [r[0] for r in rows], "files_seen_unix_s": [r[1] for r in rows],
                 "bq_seen_unix_s": [r[2] for r in rows]})


def arrival_summary(arr: dict[int, list[int]]) -> dict:
    """Median minutes after init at which runs were first seen, per cycle hour, for the files and
    for BigQuery, and BigQuery's median lag behind the files (an upper bound: hourly checks)."""
    out: dict = {}
    for hour in (0, 6, 12, 18):
        rows = [(i, f, b) for i, (f, b) in arr.items()
                if datetime.fromtimestamp(i, tz=timezone.utc).hour == hour]
        if not rows:
            continue
        files = [(f - i) / 60 for i, f, _ in rows]
        both = [(i, f, b) for i, f, b in rows if b]
        out[f"{hour:02d}Z"] = {
            "runs": len(rows), "files_median_min": round(float(np.median(files))),
            "bq_median_min": round(float(np.median([(b - i) / 60 for i, _, b in both]))) if both else None,
            "bq_after_files_median_min": round(float(np.median([(b - f) / 60 for _, f, b in both]))) if both else None}
    return out


def read_quota(data: bytes | None, now: datetime) -> dict:
    """{"ym": yyyymm, "billed": bytes billed by wn3 fetches this month} (resets each month)."""
    ym = int(now.strftime("%Y%m"))
    if data:
        v = _read_npz(data)
        if int(v["month_ym"][0]) == ym:
            return {"ym": ym, "billed": int(v["billed_bytes"][0])}
    return {"ym": ym, "billed": 0}


def quota_product(q: dict) -> bytes:
    return _npz({"month_ym": [q["ym"]], "billed_bytes": [q["billed"]]})


def quota_room(q: dict | None, bq: dict) -> int:
    """Bytes a query's estimate may reach: the sandbox's own ceiling, or the month's remaining free
    bytes less a reserve (other sessions also use the quota), whichever is lower."""
    limit = int(bq["sandbox_estimate_max"])
    if q is None:
        return limit
    left = int(bq["monthly_free_bytes"]) - int(bq["quota_reserve_bytes"]) - int(q["billed"])
    return max(0, min(limit, left))


# ----- the run ---------------------------------------------------------------------------------
def target_runs(getter, newest: datetime, now: datetime, cfg: dict) -> list[datetime]:
    """"""
    k = cfg["kville"]
    hours = [int(k["run_hour_utc"]), *[int(h) for h in k["fallback_run_hours_utc"]]]
    out = [newest]
    t = newest
    while now - t <= timedelta(hours=int(cfg["fetch"]["backfill_h"])):
        t -= timedelta(hours=6)
        if t.hour in hours and now - t <= timedelta(hours=int(cfg["fetch"]["backfill_h"])):
            try:
                getter(wn3.store_url(t, cfg) + "/zarr.json", None)
                out.append(t)
            except FileNotFoundError:
                pass
    return out


def still_landing(probs: list[str], init: datetime, now: datetime, cfg: dict) -> bool:
    """True if every problem is a gap inside the forecast and the run is not yet late (expected
    arrival + late allowance): Google writes a store's lead chunks over a while, so an early read
    can see holes, or no values at all, that fill in. After that, a gap is a real fault and the fetch fails loudly."""
    c = cfg["cycles"]
    due = int(c["arrival_after_init_s"]["main"]) + int(c["late_after_s"])
    unwritten = ("gaps inside the forecast", "no values")
    return bool(probs) and all(p.endswith(unwritten) for p in probs) \
        and (now - init).total_seconds() <= due


def run(now: datetime | None = None, *, repo: Path | None = None, dry_run: bool = False,
        session=None, run_id: str | None = None, cases_root: Path | None = None) -> dict:
    cfg = _cfg()
    now = now or datetime.now(timezone.utc)
    repo = repo or config.ROOT
    session = session or net.Session(run_id=None, use_cache=False)
    getter = wn3.make_getter(session, cfg)
    t0 = time.monotonic()
    run_id = run_id or now.strftime("w%Y%m%dT%H%M%SZ")
    rep: dict = {"now": now.strftime("%Y-%m-%dT%H:%MZ"), "run": run_id}
    newest = newest_landed(getter, now, cfg)
    if newest is None:
        rep["result"] = "nothing landed in the last 36 h"
        return rep
    rep["init"] = newest.strftime("%Y-%m-%dT%HZ")
    branch = cfg["cache"]["branch"]
    existing = read_cache(repo, branch) if not dry_run else {}
    places = cfg["fetch"]["places"]
    runs = target_runs(getter, newest, now, cfg)

    def has(init: datetime, place: str, kind: str) -> bool:
        return f"{init:%Y%m%dT%HZ}/{place}_{kind}.npz" in existing

    todo = [i for i in runs if not all(has(i, p, k) for p in places for k in ("station", "surface"))]
    if not todo:
        rep["result"] = "already cached"
        return rep
    arrivals = read_arrivals(existing.get(ARRIVALS))
    quota = read_quota(existing.get(QUOTA), now)
    nows = int(now.timestamp())
    products: dict[str, bytes] = {}
    log: list = []
    evs = case_events(now, cfg, cases_root)
    recs: list[dict] = []
    gaps: list[str] = []
    waiting: list[str] = []
    cap = int(cfg["fetch"]["max_station_leads"])
    for init in todo:
        tag = f"{init:%Y%m%dT%HZ}"
        seen = arrivals.setdefault(int(init.timestamp()), [nows, 0])
        group = None
        # Plan every place's station leads first, then read each global chunk once for all of
        # them (level 4.4a segment 3, JC-139): four places cost what one did.
        plan: dict[str, tuple[list[int], list]] = {}
        for place in places:
            tz = config.load("places")["places"][place]["tz"]
            night, start, end = night_for(init, now, tz, cfg)
            rep.setdefault("places", {}).setdefault(place, {}).setdefault(tag, {"night": night.isoformat()})
            if has(init, place, "station"):
                continue
            leads = set(window_leads(init, start, end))
            mine = [(c, e) for c, e, p in evs if p == place] if init == newest else []
            for c, e in mine:
                want = set(event_leads(init, e))
                if want and len(leads | want) <= cap:
                    leads |= want
                else:
                    gaps.append(f"{c}/{e.id}: window needs more lead hours than the {cap}-hour cap")
            plan[place] = (sorted(h for h in leads if h <= int(cfg["fetch"]["max_lead_h"])), mine)
        read: dict[str, wn3.PointSeries] = {}
        if plan:
            group = wn3.open_store(wn3.store_url(init, cfg), getter)
            union = sorted({h for leads, _ in plan.values() for h in leads})
            read = station_series_many(group, list(plan), union, cfg)
        for place in places:
            info = rep["places"][place][tag]
            if place in plan:
                leads, mine = plan[place]
                st = wn3.subset_leads(read[place], leads)
                probs = wn3.validate(st, cfg)
                if probs and still_landing(probs, init, now, cfg):
                    waiting.append(f"{tag} station: store still landing ({probs[0]}); next run retries")
                    continue
                if probs:
                    raise ValueError(f"{place} {tag} station: {probs[:3]}")
                for c, e in mine:
                    r = event_record(st, c, e, run_id, now, cfg)
                    if r:
                        recs.append(r)
                products[f"{tag}/{place}_station.npz"] = wn3.encode_product(st, cfg)
                info["station_leads"] = [leads[0], leads[-1]]
            if not has(init, place, "surface"):
                try:
                    su = surface_series(session, place, init, cfg, log, quota)
                except LookupError:
                    waiting.append(f"{tag} surface: BigQuery has no rows yet; next run retries")
                    continue
                except QuotaLow as exc:
                    waiting.append(f"{tag} surface: {exc}")
                    continue
                probs = wn3.validate(su, cfg)
                if probs and still_landing(probs, init, now, cfg):
                    waiting.append(f"{tag} surface: BigQuery still filling ({probs[0]}); next run retries")
                    continue
                if probs:
                    raise ValueError(f"{place} {tag} surface: {probs[:3]}")
                products[f"{tag}/{place}_surface.npz"] = wn3.encode_product(su, cfg)
                info["surface_hours"] = int(su.lead_h.size)
                if not seen[1]:
                    seen[1] = nows
    rep.update({"queries": log, "runs": [f"{i:%Y%m%dT%HZ}" for i in todo]})
    if waiting:
        rep["waiting"] = waiting
    if gaps:
        rep["gaps"] = gaps
    if not products:
        rep.update({"result": f"waiting: {waiting[0]}" if waiting else "nothing new",
                    "seconds": round(time.monotonic() - t0, 1)})
        # still record the first sighting in the files, so the lag measurement is honest
        if not dry_run and existing.get(ARRIVALS) != arrivals_product(arrivals, now, cfg):
            files = dict(existing)
            files[ARRIVALS] = arrivals_product(arrivals, now, cfg)
            files[QUOTA] = quota_product(quota)
            rep["commit"] = write_cache(repo, branch, files, f"wn3-cache arrivals {newest:%Y%m%dT%HZ}")
        return rep
    files = prune({**existing, **products}, now, cfg)
    # the heartbeat names the newest run with a station product (what night 1 reads)
    newest_st = max((datetime.strptime(m.group(1), "%Y%m%dT%HZ").replace(tzinfo=timezone.utc)
                     for m in map(DIR_RE.match, files) if m and m.group(3) == "station"), default=newest)
    late = (now - newest_st).total_seconds() > (int(cfg["cycles"]["arrival_after_init_s"]["main"])
                                                + int(cfg["cycles"]["late_after_s"]))
    tz0 = config.load("places")["places"][places[0]]["tz"]
    files[STATUS] = status_product(newest_st, now, late, night_for(newest_st, now, tz0, cfg)[0])
    files[ARRIVALS] = arrivals_product(arrivals, now, cfg)
    files[QUOTA] = quota_product(quota)
    size = sum(len(v) for v in files.values())
    if size > int(cfg["cache"]["max_bytes"]):
        raise RuntimeError(f"cache would be {size} bytes, over {cfg['cache']['max_bytes']}")
    rep.update({"cache_bytes": size, "files": len(files), "late": late,
                "quota_billed_gb": round(quota["billed"] / 1e9, 2)})
    if not dry_run:
        rep["commit"] = write_cache(repo, branch, files, f"wn3-cache {newest_st:%Y%m%dT%HZ}")
        if recs:
            path = guidance.history_path(run_id, now)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as f:
                for r in recs:
                    f.write(json.dumps(r, sort_keys=True) + "\n")
            rep["guidance"] = str(path.relative_to(config.ROOT))
    rep["guidance_records"] = len(recs)
    rep["seconds"] = round(time.monotonic() - t0, 1)
    rep["result"] = status_line({"init": newest_st, "late": late}) + (" (surface waiting)" if waiting else "")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb wn3 fetch")
    ap.add_argument("--dry-run", action="store_true", help="read and validate, write nothing")
    ap.add_argument("--now", help="pretend time (UTC, ISO 8601), for tests and replays")
    ap.add_argument("--run", help="run id wYYYYMMDDTHHMMSSZ (default: from the clock)")
    ap.add_argument("--arrivals", action="store_true",
                    help="print when runs first reached the files and BigQuery (median minutes after init)")
    a = ap.parse_args(argv)
    if a.run and not re.fullmatch(r"w\d{8}T\d{6}Z", a.run):
        print("--run must look like w20261208T000000Z", file=sys.stderr)
        return 2
    if _cfg().get("purged"):
        print("WeatherNext data was purged (config wn3 purged: true); the fetch does not run", file=sys.stderr)
        return 2
    if os.environ.get("BLUEBIRD_ROLE") != "wn3":
        print("bb wn3 fetch runs only in the example-models environment (BLUEBIRD_ROLE=wn3)", file=sys.stderr)
        return 2
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None
    if a.arrivals:
        files = read_cache(config.ROOT, _cfg()["cache"]["branch"])
        print(json.dumps(arrival_summary(read_arrivals(files.get(ARRIVALS))), indent=1))
        return 0
    rep = run(now, dry_run=a.dry_run, run_id=a.run)
    print(json.dumps(rep, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
