"""Year-round archive pulls for level 4.4a (ops/prereg/4.4a-yearround.md, amendment 1; JC-138).

`wn3`: WeatherNext 3 hourly temperature_2m p10/p50/p90 at the 0.1 deg cell containing KBOS and
KRDU, from the free BigQuery sandbox (the same series the live desk reads for a case event), for
the run each source would have had at the 15:00 local issue time: the newest main run whose
arrival time (config/wn3.yaml cycles.arrival_after_init_s.main) is at or before 15:00, else the
main run before it. Hours 1..N on the native hourly axis, N reaching the end of day 2 (local
midnight). Nothing is interpolated, fitted or scored here.

Issue days are the thinned frame (bb.yrframe.days(thin=True)): amendment 1 invoked the prereg's
size-only thinning rule. Each run writes data/yearround/wn3/<RUN>.jsonl (run-unique; the union is
the archive), is time-boxed and resumable, and stops between queries.

`members`: GEFS and ECMWF ENS members (bb.ens, as live: native 3-hour instants and in-window
period minima, every member) and NBM qmd window percentiles (bb.nbmwin, as the live snapshot),
for days 1-2 after each thinned issue day at KBOS and KRDU. Each message is fetched once and read
at both stations. Runs that were not posted fall back one cycle (prereg amendment 1, point 4).

Historical WeatherNext data (older than 1 hour) is CC BY 4.0, so these numbers may live on main.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, ens, grib, net, nbmwin, wn3bq, yrframe

WN3_SCHEMA = "yrpull_wn3.v1"
STATS = ("p10", "p50", "p90")


def _yr() -> dict:
    return config.load("yearround")


def _wn3() -> dict:
    return config.load("wn3")


def out_dir() -> Path:
    return config.ROOT / _yr()["pull"]["wn3_dir"]


def issue_utc(day: date, station: str, cfg: dict | None = None) -> datetime:
    c = cfg or _yr()
    hh, mm = map(int, c["issue_local"].split(":"))
    return datetime.combine(day, dtime(hh, mm), ZoneInfo(c["tz"][station])).astimezone(timezone.utc)


def end_of_day2_utc(day: date, station: str, cfg: dict | None = None) -> datetime:
    c = cfg or _yr()
    last = max(c["leads_days"])
    return datetime.combine(day + timedelta(days=last + 1), dtime(0, 0), ZoneInfo(c["tz"][station])).astimezone(timezone.utc)


def wn3_inits(issue: datetime, wcfg: dict | None = None) -> list[datetime]:
    """[newest main run arrived by `issue`, the main run before it]."""
    w = wcfg or _wn3()
    hours = sorted(w["cycles"]["main_hours_utc"])
    arrive = timedelta(seconds=int(w["cycles"]["arrival_after_init_s"]["main"]))
    t = issue.replace(minute=0, second=0, microsecond=0)
    while not (t.hour in hours and t + arrive <= issue):
        t -= timedelta(hours=1)
    prev = t - timedelta(hours=1)
    while prev.hour not in hours:
        prev -= timedelta(hours=1)
    return [t, prev]


def _key(station: str, day: date) -> str:
    return f"{station}:{day.isoformat()}"


def done(d: Path | None = None) -> dict[str, dict]:
    d = d or out_dir()
    out: dict[str, dict] = {}
    for p in sorted(d.glob("*.jsonl")) if d.exists() else []:
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            # a "missing" from before the 8 km pre-filter fix (JC-141) is retried
            near = int(_wn3()["bigquery"]["near_m"])
            if r.get("schema") == WN3_SCHEMA and (r.get("status") == "ok" or
                                                  (r.get("status") == "missing" and r.get("near_m") == near)):
                out[_key(r["station"], date.fromisoformat(r["issue_day"]))] = r
    return out


def pull_one(station: str, day: date, session, cfg: dict | None = None, wcfg: dict | None = None) -> dict:
    c, w = cfg or _yr(), wcfg or _wn3()
    bq = w["bigquery"]
    p = config.load("places")["places"][station.lower()]
    cols = [w["summary"]["stat_name"].format(var="temperature_2m", stat=s) for s in STATS]
    issue = issue_utc(day, station, c)
    end = end_of_day2_utc(day, station, c)
    billed_total = 0
    for i, init in enumerate(wn3_inits(issue, w)):
        maxh = math.ceil((end - init).total_seconds() / 3600)
        sql = wn3bq.point_sql("surface", p["lat"], p["lon"], init, cols, max_hours=maxh, cfg=bq)
        est = wn3bq.run_query(session, sql, dry_run=True, cfg=bq)["bytes_processed"]
        if est > int(bq["sandbox_estimate_max"]):
            raise RuntimeError(f"estimate {est / 1e9:.0f} GB is over the sandbox limit")
        r = wn3bq.run_query(session, sql, cfg=bq, max_bytes=min(int(bq["max_bytes_billed"]), int(est * 1.05) + 100_000_000))
        billed = r["bytes_billed"] or r["bytes_processed"]
        billed_total += billed
        if billed > int(bq["query_stop_billed"]):
            raise RuntimeError(f"billed {billed / 1e9:.2f} GB, above the 1 GB stop")
        rows = {int(row["hours"]): row for row in r["rows"]}
        if not rows:
            continue
        hours = sorted(rows)
        if hours != list(range(1, len(hours) + 1)) or hours[-1] < maxh:
            return {"status": "error", "error": f"hours not 1..{maxh} hourly", "billed_bytes": billed_total}
        vals = {s: [round(float(rows[h][col]), 2) for h in hours] for s, col in zip(STATS, cols)}
        if any(not (a <= b + 1e-3 <= cc + 2e-3) for a, b, cc in zip(*vals.values())):
            return {"status": "error", "error": "percentiles out of order", "billed_bytes": billed_total}
        first = next(iter(rows.values()))
        return {"status": "ok", "init": init.strftime("%Y-%m-%dT%HZ"), "fallback": i > 0,
                "issue_utc": issue.strftime("%Y-%m-%dT%H:%MZ"), "cell": [float(first["cell_lat"]), float(first["cell_lon"])],
                "hours": [1, hours[-1]], "billed_bytes": billed_total, **vals}
    return {"status": "missing", "billed_bytes": billed_total}


def run_wn3(run_id: str, *, max_seconds: float = 900, session=None, out: Path | None = None,
            clock=time.monotonic, thin: bool | None = None) -> dict:
    c = _yr()
    out = out or out_dir()
    thin = c["pull"]["thin"] if thin is None else thin
    session = session or net.Session(run_id=None, use_cache=False)
    have = done(out)
    todo = [(s, d) for d in yrframe.days(thin=thin, cfg=c) for s in c["stations"] if _key(s, d) not in have]
    path = out / f"{run_id}.jsonl"
    counts, billed, t0 = {"ok": 0, "missing": 0, "error": 0}, 0, clock()
    first_error = None
    for s, d in todo:
        if clock() - t0 > max_seconds:
            break
        try:
            rec = pull_one(s, d, session, c)
        except (OSError, ValueError, RuntimeError, wn3bq.GoogleError) as exc:
            rec = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}
        rec.update({"schema": WN3_SCHEMA, "run": run_id, "station": s, "issue_day": d.isoformat(),
                    "near_m": int(_wn3()["bigquery"]["near_m"])})
        billed += rec.get("billed_bytes", 0)
        counts[rec["status"]] += 1
        first_error = first_error or rec.get("error")
        out.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        print(f"{rec['status']:7s} {s} {d} {rec.get('init', '')}", flush=True)
        if rec["status"] == "error" and ("1 GB stop" in rec["error"] or "quota" in rec["error"].lower()):
            break
    total = len(yrframe.days(thin=thin, cfg=c)) * len(c["stations"])
    remaining = total - len(done(out))
    left = f"{remaining} station-days left" if remaining else (
        "year-round wn3 pull complete" if sum(counts.values()) else
        "year-round wn3 pull complete (an earlier run finished it; nothing to pull this run)")
    rel = (str(path.relative_to(config.ROOT)) if path.is_relative_to(config.ROOT) else str(path)) if path.exists() else None
    return {"run": run_id, **counts, "remaining": remaining, "billed_gb": round(billed / 1e9, 3),
            "seconds": round(clock() - t0, 1), "file": rel, "result": left, "first_error": first_error}


MEM_SCHEMA = "yrpull_members.v1"
NBM_SCHEMA = "yrpull_nbm.v1"


def _rel(path: Path) -> str | None:
    if not path.exists():
        return None
    return str(path.relative_to(config.ROOT)) if path.is_relative_to(config.ROOT) else str(path)


def _done_keys(d: Path, schema: str) -> set[str]:
    out = set()
    for p in sorted(d.glob("*.jsonl")) if d.exists() else []:
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("schema") == schema and r.get("status") in ("ok", "missing"):
                out.add(f"{r.get('source', 'nbm')}:{r['issue_day']}")
    return out


def window_utc(day: date, cfg: dict | None = None) -> tuple[datetime, datetime]:
    """Day 1 start to day 2 end, local (the stations share America/New_York)."""
    c = cfg or _yr()
    tz = ZoneInfo(c["tz"][c["stations"][0]])
    a = datetime.combine(day + timedelta(days=min(c["leads_days"])), dtime(0, 0), tz)
    b = datetime.combine(day + timedelta(days=max(c["leads_days"]) + 1), dtime(0, 0), tz)
    return a.astimezone(timezone.utc), b.astimezone(timezone.utc)


def members_one(source: str, day: date, getter=grib.http_get, decode=grib.point_value,
                cfg: dict | None = None, maxima_only: bool = False) -> dict:
    """Both stations from one fetch of each message"""
    pick = {"maxima": True, "instants": False, "minima": False} if maxima_only else {}
    c = cfg or _yr()
    st0 = c["stations"][0]
    issue = issue_utc(day, st0, c)
    start, end = window_utc(day, c)
    s = ens._src(source)
    every = 24 // len(s["cycles"])
    init0 = ens.plan_cycle(source, issue, end)
    if init0 is None:
        return {"status": "missing", "error": "no cycle available at 15:00 reaches day 2"}
    places = {st: config.place(st.lower()) for st in c["stations"]}
    last, all404 = None, True
    for k in range(int(c["members"]["fallback_runs"]) + 1):
        init = init0 - timedelta(hours=every * k)
        bases = ens.mirror_bases(source, init, issue + timedelta(days=3650))   # archive: never the 4-day mirror
        # Archive pulls read Google's full-history mirror only: the AWS mirror throttles and is not
        # on example-models's allowlist. A 404 there means the run isn't archived (0.25 deg ENS
        # starts Feb 2024), so the day is "missing" and G uses GEFS alone (JC-137).
        bases = [b for b in bases if "storage.googleapis.com" in b] or bases
        g = ens.with_mirrors(getter, bases)
        fhours = ens.night_fhours(init, start, end, s["step_h"])
        try:
            if source == "gefs":
                keys = [(m, f) for m in s["members"] for f in fhours]
                texts = dict(zip(keys, grib.fetch_text_many([ens.url("gefs", init, f, m) + ".idx" for m, f in keys], 16, g)))
                jobs = ens.gefs_jobs(init, fhours, start, end, texts, **pick)
            else:
                texts = dict(zip(fhours, grib.fetch_text_many(
                    [ens.url("ecmwf", init, f, base=bases[0]).replace(".grib2", ".index") for f in fhours], 8, g)))
                jobs = ens.ecmwf_jobs(init, fhours, start, end, texts, base=bases[0], **pick)
            msgs = grib.fetch_messages([(u, e) for *_, u, e in jobs], workers=16, getter=g)
        except (OSError, LookupError, KeyError, ValueError) as exc:
            last = f"{type(exc).__name__}: {exc}"[:160]
            all404 = all404 and (getattr(exc, "code", None) == 404 or isinstance(exc, FileNotFoundError))
            continue
        by = {}
        for st, pl in places.items():
            windows: dict = {}
            wmax: dict = {}
            inst, _ = ens.collect(jobs, msgs, pl, decode, windows, wmax)
            by[st] = {"period_max_end": wmax} if maxima_only else {"inst": inst, "period_min_end": windows}
        return {"status": "ok", "init": ens.utc_text(init), "fallback": k > 0, "native_step_h": s["step_h"],
                "members": len({j[0] for j in jobs}), "bytes": sum(len(m) for m in msgs), "by_station": by}
    if last and all404:
        return {"status": "missing", "error": f"not in the archive ({last})"}
    return {"status": "error", "error": last or "no run"}


def nbm_one(day: date, getter=grib.http_get, cfg: dict | None = None) -> dict:
    c = cfg or _yr()
    issue = issue_utc(day, c["stations"][0], c)
    places = [{"id": st, **config.place(st.lower())} for st in c["stations"]]
    r = nbmwin.pull(places, issue, getter=getter)
    if not r.get("cycle_utc"):
        return {"status": "error", "error": "; ".join(r.get("gaps", []))[:200]}
    start, end = window_utc(day, c)
    keep = {st: [w for w in rows if w["kind"] in ("temp_max", "temp_min")
                 and start <= datetime.fromisoformat(w["end_utc"].replace("Z", "+00:00")) <= end + timedelta(hours=18)]
            for st, rows in r["by_place"].items()}
    return {"status": "ok", "cycle_utc": r["cycle_utc"], "by_station": keep, "skipped": r.get("skipped", [])}


def run_members(run_id: str, *, max_seconds: float = 900, getter=grib.http_get, out: Path | None = None,
                nbm_out: Path | None = None, clock=time.monotonic, thin: bool | None = None,
                sources: list[str] | None = None, decode=grib.point_value) -> dict:
    c = _yr()
    out = out or config.ROOT / c["members"]["dir"]
    nbm_out = nbm_out or config.ROOT / c["nbm_dir"]
    thin = c["pull"]["thin"] if thin is None else thin
    sources = sources or c["members"]["sources"]
    ds = yrframe.days(thin=thin, cfg=c)
    have, have_n = _done_keys(out, MEM_SCHEMA), _done_keys(nbm_out, NBM_SCHEMA)
    todo = [(s, d) for d in ds for s in ["nbm", *sources]
            if f"{s}:{d}" not in (have_n if s == "nbm" else have)]       # interleaved: every source moves
    path, npath = out / f"{run_id}.jsonl", nbm_out / f"{run_id}.jsonl"
    counts, t0, gb = {"ok": 0, "missing": 0, "error": 0}, clock(), 0
    first_error = None
    from concurrent.futures import ThreadPoolExecutor

    def fetch(item):
        src, d = item
        try:
            return nbm_one(d, getter, c) if src == "nbm" else members_one(src, d, getter, decode, c)
        except Exception as exc:  # noqa: BLE001 - one day must not stop the pull
            return {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}

    par = int(c["members"].get("parallel_days", 1)) * (len(sources) + 1)
    strikes: dict[str, int] = {}                 # a source that errors 3 times in a row is skipped this run
    stop_after = int(c["members"].get("skip_after_errors", 3))
    with ThreadPoolExecutor(max_workers=par) as pool:
        for i in range(0, len(todo), par):
            if clock() - t0 > max_seconds:
                break
            batch = [t for t in todo[i:i + par] if strikes.get(t[0], 0) < stop_after]
            if not batch:
                continue
            for (src, d), rec in zip(batch, pool.map(fetch, batch)):
                strikes[src] = strikes.get(src, 0) + 1 if rec["status"] == "error" else 0
                rec.update({"schema": NBM_SCHEMA if src == "nbm" else MEM_SCHEMA, "run": run_id,
                            "issue_day": d.isoformat()})
                if src != "nbm":
                    rec["source"] = src
                gb += rec.get("bytes", 0)
                counts[rec["status"]] += 1
                first_error = first_error or (f"{src} {d}: {rec['error']}" if rec.get("error") else None)
                p = npath if src == "nbm" else path
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("a") as f:
                    f.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
                print(f"{rec['status']:7s} {src:5s} {d} {rec.get('init', rec.get('cycle_utc', ''))}", flush=True)
    total = len(ds) * (len(sources) + 1)
    remaining = total - len(_done_keys(out, MEM_SCHEMA)) - len(_done_keys(nbm_out, NBM_SCHEMA))
    files = [f for f in (_rel(path), _rel(npath)) if f]
    return {"run": run_id, **counts, "remaining": remaining, "downloaded_gb": round(gb / 1e9, 2),
            "seconds": round(clock() - t0, 1), "files": files, "first_error": first_error,
            "skipped_sources": sorted(k for k, v in strikes.items() if v >= stop_after),
            "result": f"{remaining} source-days left" if remaining else "year-round members pull complete"}


MAX_SCHEMA = "yrpull_maxima.v1"


def maxima_days(every: int, cfg: dict | None = None) -> list[date]:
    """Every `every`-th thinned issue day (all seasons): the F3 before/after subsample."""
    return yrframe.days(thin=True, cfg=cfg or _yr())[::every]


def run_maxima(run_id: str, *, every: int = 3, max_seconds: float = 900, getter=grib.http_get,
               out: Path | None = None, clock=time.monotonic, decode=grib.point_value,
               parallel: int = 6) -> dict:
    """"""
    c = _yr()
    out = out or config.ROOT / c["maxima"]["dir"]
    sources = c["members"]["sources"]
    have = _done_keys(out, MAX_SCHEMA)
    ds = maxima_days(every, c)
    todo = [(s, d) for d in ds for s in sources if f"{s}:{d}" not in have]
    path = out / f"{run_id}.jsonl"
    counts, t0 = {"ok": 0, "missing": 0, "error": 0}, clock()
    from concurrent.futures import ThreadPoolExecutor

    def fetch(item):
        src, d = item
        try:
            return members_one(src, d, getter, decode, c, maxima_only=True)
        except Exception as exc:  # noqa: BLE001 - one day must not stop the pull
            return {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}

    with ThreadPoolExecutor(max_workers=parallel) as pool:
        for i in range(0, len(todo), parallel):
            if clock() - t0 > max_seconds:
                break
            batch = todo[i:i + parallel]
            for (src, d), rec in zip(batch, pool.map(fetch, batch)):
                rec.update({"schema": MAX_SCHEMA, "run": run_id, "issue_day": d.isoformat(), "source": src})
                counts[rec["status"]] += 1
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a") as f:
                    f.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
                print(f"{rec['status']:7s} {src:5s} {d} {rec.get('init', '')}", flush=True)
    remaining = len({f"{s}:{d}" for d in ds for s in sources} - _done_keys(out, MAX_SCHEMA))
    return {"run": run_id, **counts, "remaining": remaining, "seconds": round(clock() - t0, 1),
            "files": [f for f in (_rel(path),) if f],
            "result": f"{remaining} source-days left" if remaining else "maxima pull complete"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.yrpull")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wn3")
    w.add_argument("--run", required=True)
    w.add_argument("--max-seconds", type=float, default=900)
    m = sub.add_parser("members")
    m.add_argument("--run", required=True)
    m.add_argument("--max-seconds", type=float, default=900)
    x = sub.add_parser("maxima")
    x.add_argument("--run", required=True)
    x.add_argument("--max-seconds", type=float, default=900)
    x.add_argument("--every", type=int, default=3)
    x.add_argument("--parallel", type=int, default=6)
    a = ap.parse_args(argv)
    net.reset_default(net.Session(None, use_cache=False))      # an archive pull never caches to disk
    if a.cmd == "wn3":
        rep = run_wn3(a.run, max_seconds=a.max_seconds)
    elif a.cmd == "maxima":
        rep = run_maxima(a.run, every=a.every, max_seconds=a.max_seconds, parallel=a.parallel)
    else:
        rep = run_members(a.run, max_seconds=a.max_seconds)
    print(json.dumps(rep, indent=1))
    return 0 if rep["error"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
