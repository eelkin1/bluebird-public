"""WeatherNext 3 archive pull for the pre-registered entry test (side level WN3, segment 6).

Historical WeatherNext data (older than 1 hour) is CC BY 4.0, so these numbers may live on main.
Nothing here reads the K-ville truth or fits anything (segment 7 does, per the prereg).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, net, wn3, wn3bq, zarr3

SCHEMA = "wn3archive.v1"
GRID_SCHEMA = "wn3archive_grid.v1"     # prereg amendment A1: nights 2-7 from 0.1 deg temperature_2m


def holdout() -> bool:
    """The shoulder-season holdout frame (BB_BT_FRAME=holdout; ops/prereg/holdout-shoulder.md)."""
    return os.environ.get("BB_BT_FRAME") == "holdout"


def cycle_18z() -> bool:
    """The 18Z ladder test pull (BB_WN3_CYCLE=18z; ops/prereg/wn3-18z-ladder.md section 3): the 18Z
    run of the night's date only, no fallback, hours 18:00-02:00 local, its own folder."""
    return os.environ.get("BB_WN3_CYCLE") == "18z"


def _cfg() -> dict:
    cfg = config.load("wn3")
    if cycle_18z():
        a, k, f = cfg["archive"], cfg["kville"], cfg["fetch"]
        return dict(cfg, archive=dict(a, dir=a["dir_18z"]),
                    kville=dict(k, run_hour_utc=18, fallback_run_hours_utc=[]),
                    fetch=dict(f, night_end=a["night_end_18z"]))
    if holdout():
        a = cfg["archive"]
        cfg = dict(cfg, archive=dict(a, dir=a["holdout_dir"], grid_dir=a["holdout_grid_dir"],
                                     winters=a["holdout_winters"]))
    return cfg


def archive_dir() -> Path:
    return config.ROOT / _cfg()["archive"]["dir"]


def nights(winter: int, cfg: dict) -> list[date]:
    if holdout():
        from bb import backtest
        return [d for d in backtest.night_dates() if backtest.winter_of(d) == winter]
    a = cfg["archive"]
    (sm, sd), (em, ed) = (map(int, a["first_night"].split("-")), map(int, a["last_night"].split("-")))
    d, end = date(winter, sm, sd), date(winter, em, ed)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=1)
    return out


def window(night: date, tz: str, cfg: dict) -> tuple[datetime, datetime]:
    f = cfg["fetch"]
    zone = ZoneInfo(tz)
    sh, sm = map(int, f["night_start"].split(":"))
    eh, em = map(int, f["night_end"].split(":"))
    start = datetime(night.year, night.month, night.day, sh, sm, tzinfo=zone)
    nxt = night + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, eh, em, tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _ref_texts(ref: str, rel: str) -> list[str]:
    """Contents of every .jsonl under `rel` at git `ref` (e.g. origin/main), [] if none: run
    files are committed to main while the code runs from the build branch until it merges."""
    r = subprocess.run(["git", "ls-tree", "-r", "--name-only", ref, "--", rel], cwd=config.ROOT,
                       capture_output=True, text=True)
    names = [n for n in r.stdout.splitlines() if n.endswith(".jsonl")] if r.returncode == 0 else []
    return [subprocess.run(["git", "show", f"{ref}:{n}"], cwd=config.ROOT, capture_output=True,
                           text=True).stdout for n in names]


def done_nights(d: Path | None = None, ref: str | None = None, schema: str = SCHEMA,
                rel: str | None = None) -> dict[str, dict]:
    """Night (YYYY-MM-DD) -> its record, from every run file (on disk, and at git `ref` if given).
    A night with an ok record is done; a missing-run night is done too (the store doesn't have
    it); errors are retried."""
    d = d or archive_dir()
    out: dict[str, dict] = {}
    texts = [p.read_text() for p in sorted(d.glob("*.jsonl"))] if d.exists() else []
    if ref:
        texts += _ref_texts(ref, rel or _cfg()["archive"]["dir"])
    for text in texts:
        for line in text.splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("schema") == schema and r.get("status") in ("ok", "missing"):
                out[r["night"]] = r
    return out


class Stores:
    """Opens each store once (yearly archives hold every run"""

    def __init__(self, getter, cfg: dict):
        self.getter, self.cfg, self.cache = getter, cfg, {}
        self.lock = threading.Lock()

    def for_init(self, init: datetime):
        y = init.year
        key = y if y in self.cfg["summary"]["archive_years"] else init
        with self.lock:
            if key not in self.cache:
                url = wn3.archive_url(y, "main", self.cfg) if key == y else wn3.store_url(init, self.cfg)
                self.cache[key] = wn3.open_store(url, self.getter)
            return self.cache[key], key == y


def pull_night(night: date, stores: Stores, cfg: dict, place: str = "krdu") -> dict:
    tz = config.load("places")["places"][place]["tz"]
    start, end = window(night, tz, cfg)
    k = cfg["kville"]
    var = k["variable"]
    tried = []
    for hour in [k["run_hour_utc"], *k["fallback_run_hours_utc"]]:
        init = datetime(night.year, night.month, night.day, hour, tzinfo=timezone.utc)
        leads = list(range(int((start - init).total_seconds() // 3600),
                           int((end - init).total_seconds() // 3600) + 1))
        try:
            group, yearly = stores.for_init(init)
            s = wn3.open_point(group, place, [var], init=init if yearly else None, cfg=cfg, leads=leads,
                               stats=cfg["fetch"]["station_stats"])
        except (FileNotFoundError, LookupError) as exc:
            tried.append(f"{hour:02d}Z: {str(exc)[:80]}")
            continue
        probs = wn3.validate(s, cfg)
        if probs:
            return {"night": night.isoformat(), "status": "error", "error": probs[0][:200]}
        return {"night": night.isoformat(), "status": "ok", "init": init.strftime("%Y-%m-%dT%HZ"),
                "fallback": hour != k["run_hour_utc"], "first_valid": start.strftime("%Y-%m-%dT%HZ"),
                "lead_h": [int(h) for h in s.lead_h], "cell": list(s.cells["station"]),
                **{st: [round(float(v), 2) for v in s.values[f"{var}_{st}"]] for st in cfg["fetch"]["station_stats"]}}
    return {"night": night.isoformat(), "status": "missing", "tried": tried}


def run(run_id: str, *, max_seconds: float = 1080, workers: int = 4, winters: list[int] | None = None,
        session=None, out_dir: Path | None = None, clock=time.monotonic, ref: str | None = None) -> dict:
    cfg = _cfg()
    winters = winters or cfg["archive"]["winters"]
    out_dir = out_dir or archive_dir()
    session = session or net.Session(run_id=None, use_cache=False)
    stores = Stores(wn3.make_getter(session, cfg), cfg)
    done = done_nights(out_dir, ref)
    todo = [n for w in winters for n in nights(w, cfg) if n.isoformat() not in done]
    t0 = clock()
    path = out_dir / f"{run_id}.jsonl"
    counts = {"ok": 0, "missing": 0, "error": 0}
    per_night_s: list[float] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        it = iter(todo)
        running = {}
        def submit():
            n = next(it, None)
            if n is not None:
                running[pool.submit(_timed, pull_night, n, stores, cfg)] = n
        for _ in range(max(1, workers)):
            submit()
        while running:
            fut = next(as_completed(list(running)))
            n = running.pop(fut)
            try:
                rec, secs = fut.result()
            except (zarr3.ZarrError, OSError, ValueError) as exc:
                rec, secs = {"night": n.isoformat(), "status": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}, 0.0
            rec.update({"schema": SCHEMA, "run": run_id, "place": "krdu"})
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as f:
                f.write(json.dumps(rec, sort_keys=True) + "\n")
            counts[rec["status"]] += 1
            per_night_s.append(secs)
            print(f"{rec['status']:7s} {rec['night']} {rec.get('init', '')} ({secs:.0f} s)", flush=True)
            avg = sum(per_night_s) / len(per_night_s) / max(1, workers)
            if clock() - t0 + avg * 1.5 < max_seconds:
                submit()            # else: let the running nights finish, start no new ones
    remaining = len([n for w in winters for n in nights(w, cfg)
                     if n.isoformat() not in done_nights(out_dir, ref)])
    rep = {"run": run_id, **counts, "remaining": remaining, "seconds": round(clock() - t0, 1),
           "file": str(path.relative_to(config.ROOT)) if path.exists() and path.is_relative_to(config.ROOT)
           else (str(path) if path.exists() else None)}
    rep["result"] = _result("archive complete", remaining, sum(counts.values()), "nights left")
    return rep


# ----- nights 2-7 (and the night-1 comparison) from BigQuery's 0.1 deg temperature_2m --------
def grid_dir() -> Path:
    return config.ROOT / _cfg()["archive"]["grid_dir"]


def grid_days(winter: int, cfg: dict) -> list[date]:
    """Issuance days for nights 2-7"""
    back = int(cfg["archive"]["grid_lead_days"])
    return sorted({n - timedelta(days=d - 1) for n in nights(winter, cfg) for d in range(2, back + 2)})


def pull_grid_run(night: date, session, cfg: dict, place: str = "krdu") -> dict:
    """Hourly temperature_2m p10/p50/p90 at the 0.1 deg cell containing the place, hours
    1..grid_max_hours of the issuance day's 12Z run (06Z fallback). One query, or one per column
    if the three-column estimate is over the sandbox limit; billed bytes checked."""
    bq = cfg["bigquery"]
    p = config.load("places")["places"][place]
    cols = [cfg["summary"]["stat_name"].format(var="temperature_2m", stat=st) for st in ("p10", "p50", "p90")]
    k = cfg["kville"]
    limit, maxh = int(bq["sandbox_estimate_max"]), int(cfg["archive"]["grid_max_hours"])
    billed_total = 0
    for hour in [k["run_hour_utc"], *k["fallback_run_hours_utc"]]:
        init = datetime(night.year, night.month, night.day, hour, tzinfo=timezone.utc)
        sql3 = wn3bq.point_sql("surface", p["lat"], p["lon"], init, cols, max_hours=maxh, cfg=bq)
        est3 = wn3bq.run_query(session, sql3, dry_run=True, cfg=bq)["bytes_processed"]
        plan = [(cols, sql3, est3)] if est3 <= limit else []
        if not plan:
            for c in cols:
                sql = wn3bq.point_sql("surface", p["lat"], p["lon"], init, [c], max_hours=maxh, cfg=bq)
                est = wn3bq.run_query(session, sql, dry_run=True, cfg=bq)["bytes_processed"]
                if est > limit:
                    raise RuntimeError(f"{c}: estimate {est / 1e9:.0f} GB is over the sandbox limit")
                plan.append(([c], sql, est))
        merged: dict[int, dict] = {}
        cell = None
        for _, sql, est in plan:
            r = wn3bq.run_query(session, sql, cfg=bq,
                                max_bytes=min(int(bq["max_bytes_billed"]), int(est * 1.05) + 100_000_000))
            billed = r["bytes_billed"] or r["bytes_processed"]
            billed_total += billed
            if billed > int(bq["query_stop_billed"]):
                raise RuntimeError(f"billed {billed / 1e9:.2f} GB, above the 1 GB stop")
            for row in r["rows"]:
                merged.setdefault(int(row["hours"]), {}).update(row)
                cell = cell or [float(row["cell_lat"]), float(row["cell_lon"])]
        if not merged:
            continue
        hours = sorted(merged)
        if hours != list(range(1, len(hours) + 1)):
            return {"night": night.isoformat(), "status": "error", "error": "hours are not 1..N hourly"}
        vals = {c.rsplit("_", 1)[1]: [round(float(merged[h][c]), 2) for h in hours] for c in cols}
        if any(not (a <= b + 1e-3 <= c + 2e-3) for a, b, c in zip(vals["p10"], vals["p50"], vals["p90"])):
            return {"night": night.isoformat(), "status": "error", "error": "percentiles out of order"}
        return {"night": night.isoformat(), "status": "ok", "init": init.strftime("%Y-%m-%dT%HZ"),
                "fallback": hour != k["run_hour_utc"], "cell": cell, "hours": [hours[0], hours[-1]],
                "billed_bytes": billed_total, **vals}
    return {"night": night.isoformat(), "status": "missing", "billed_bytes": billed_total}


def run_grid(run_id: str, *, max_seconds: float = 1080, winters: list[int] | None = None, session=None,
             out_dir: Path | None = None, clock=time.monotonic, ref: str | None = None) -> dict:
    cfg = _cfg()
    winters = winters or cfg["archive"]["winters"]
    out_dir = out_dir or grid_dir()
    rel = cfg["archive"]["grid_dir"]
    session = session or net.Session(run_id=None, use_cache=False)
    done = done_nights(out_dir, ref, GRID_SCHEMA, rel)
    todo = [n for w in winters for n in grid_days(w, cfg) if n.isoformat() not in done]
    t0 = clock()
    path = out_dir / f"{run_id}.jsonl"
    counts = {"ok": 0, "missing": 0, "error": 0}
    billed = 0
    for n in todo:
        if clock() - t0 > max_seconds:
            break
        try:
            rec = pull_grid_run(n, session, cfg)
        except (OSError, ValueError, RuntimeError, wn3bq.GoogleError) as exc:
            rec = {"night": n.isoformat(), "status": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}
            if "1 GB stop" in str(exc) or "quota" in str(exc).lower():
                counts["error"] += 1
                _append(path, rec, run_id, GRID_SCHEMA)
                break
        billed += rec.get("billed_bytes", 0)
        counts[rec["status"]] += 1
        _append(path, rec, run_id, GRID_SCHEMA)
        print(f"{rec['status']:7s} {rec['night']} {rec.get('init', '')} grid", flush=True)
    remaining = len([n for w in winters for n in grid_days(w, cfg)
                     if n.isoformat() not in done_nights(out_dir, ref, GRID_SCHEMA, rel)])
    return {"run": run_id, "part": "grid", **counts, "remaining": remaining, "billed_gb": round(billed / 1e9, 3),
            "seconds": round(clock() - t0, 1), "file": _rel(path),
            "result": _result("grid archive complete", remaining, sum(counts.values()), "grid nights left")}


def _append(path: Path, rec: dict, run_id: str, schema: str) -> None:
    rec.update({"schema": schema, "run": run_id, "place": "krdu"})
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def _rel(path: Path) -> str | None:
    if not path.exists():
        return None
    return str(path.relative_to(config.ROOT)) if path.is_relative_to(config.ROOT) else str(path)


def coverage(winters: list[int] | None = None, out_dir: Path | None = None, ref: str | None = None) -> dict:
    """Prereg section 8 coverage table, from statuses only: it never reads a forecast value."""
    cfg = _cfg()
    winters = winters or cfg["archive"]["winters"]
    done = done_nights(out_dir, ref)
    rows = []
    for w in winters:
        ns = nights(w, cfg)
        recs = [done.get(n.isoformat()) for n in ns]
        ok = [r for r in recs if r and r["status"] == "ok"]
        rows.append({"winter": w, "nights": len(ns), "ok_12z": sum(1 for r in ok if not r.get("fallback")),
                     "ok_06z_fallback": sum(1 for r in ok if r.get("fallback")),
                     "missing": sum(1 for r in recs if r and r["status"] == "missing"),
                     "not_pulled": sum(1 for r in recs if r is None)})
    covered = [r["winter"] for r in rows if r["not_pulled"] == 0 and r["ok_12z"] + r["ok_06z_fallback"] > 0]
    return {"rows": rows, "covered_winters": covered, "complete": all(r["not_pulled"] == 0 for r in rows)}


def coverage_md(cov: dict) -> str:
    main = "18Z" if cycle_18z() else "12Z"
    out = [f"| Winter | Nights | {main} | 06Z fallback | Missing | Not pulled yet |", "|---|---|---|---|---|---|"]
    for r in cov["rows"]:
        out.append(f"| {r['winter']} | {r['nights']} | {r['ok_12z']} | {r['ok_06z_fallback']} | {r['missing']} "
                   f"| {r['not_pulled']} |")
    out.append("")
    out.append(f"Covered winters: {', '.join(map(str, cov['covered_winters'])) or 'none yet'}"
               + ("" if cov["complete"] else " (pull not complete)"))
    return "\n".join(out) + "\n"


def _result(done: str, remaining: int, touched: int, left: str) -> str:
    """Run summary line; says so plainly when an earlier run had already finished the pull."""
    if remaining:
        return f"{remaining} {left}"
    return done if touched else f"{done} (an earlier run finished it; nothing to pull this run)"


def _timed(fn, *a):
    t = time.monotonic()
    r = fn(*a)
    return r, time.monotonic() - t


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--18z" in argv:                     # 18Z ladder test (ops/prereg/wn3-18z-ladder.md)
        argv.remove("--18z")
        os.environ["BB_WN3_CYCLE"] = "18z"
    if "--holdout" in argv:                 # shoulder-season holdout frame (ops/prereg/holdout-shoulder.md)
        argv.remove("--holdout")
        os.environ["BB_BT_FRAME"] = "holdout"
    if argv[:1] == ["grid"]:
        ap = argparse.ArgumentParser(prog="python -m bb.wn3archive grid")
        ap.add_argument("--run", required=True)
        ap.add_argument("--max-seconds", type=float, default=600)
        ap.add_argument("--done-from", default="origin/main")
        a = ap.parse_args(argv[1:])
        if not re.fullmatch(r"w\d{8}T\d{6}Z", a.run) or os.environ.get("BLUEBIRD_ROLE") != "wn3":
            print("needs --run wYYYYMMDDTHHMMSSZ and the example-models environment", file=sys.stderr)
            return 2
        print(json.dumps(run_grid(a.run, max_seconds=a.max_seconds, ref=a.done_from or None), indent=1))
        return 0
    if argv[:1] == ["coverage"]:
        ref = argv[2] if argv[1:2] == ["--done-from"] and len(argv) > 2 else "origin/main"
        print(coverage_md(coverage(ref=ref)), end="")
        return 0
    ap = argparse.ArgumentParser(prog="python -m bb.wn3archive")
    ap.add_argument("--run", required=True)
    ap.add_argument("--max-seconds", type=float, default=1080)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--winters", type=int, nargs="*")
    ap.add_argument("--done-from", default="origin/main", help="git ref whose run files count as done")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"w\d{8}T\d{6}Z", a.run):
        print("--run must look like w20261208T000000Z", file=sys.stderr)
        return 2
    if os.environ.get("BLUEBIRD_ROLE") != "wn3":
        print("the archive pull runs only in the example-models environment (BLUEBIRD_ROLE=wn3)", file=sys.stderr)
        return 2
    rep = run(a.run, max_seconds=a.max_seconds, workers=a.workers, winters=a.winters or None, ref=a.done_from or None)
    print(json.dumps(rep, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
