"""Spike S13: WeatherNext 3 from the cloud (Product Document section 28, Stage 1 S13).

Runs only in the `example-models` environment (BLUEBIRD_ROLE=wn3), where the agent proxy adds the
example-reader service account's token to storage.googleapis.com requests. It reads the free summary
bucket only, and records:

    python -m bb.wn3spike --run RUN [--out-dir ops/runs/spikes]

Writes `ops/runs/spikes/<RUN>/s13.json` after every step and prints a short summary.
"""
from __future__ import annotations

import argparse
import json
import re
import signal
import sys
import time
import traceback
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config, net, wn3, zarr3

FOLDER_RE = re.compile(r"(\d{8})_(\d{2})hr_(\d{2})_preds/?$")


class Recorder:
    """Wraps a getter: counts requests and bytes, optionally keeps the bytes (fixture)."""

    def __init__(self, inner, keep: bool = False):
        self.inner, self.keep = inner, keep
        self.requests, self.bytes = 0, 0
        self.kept: dict[str, bytes] = {}

    def __call__(self, url, rng=None):
        data = self.inner(url, rng)
        self.requests += 1
        self.bytes += len(data)
        if self.keep:
            self.kept[f"{url}|{rng or ''}"] = data
        return data


def list_prefix(session: net.Session, bucket: str, prefix: str, *, start_offset: str | None = None,
                max_pages: int = 20) -> tuple[list[str], list[dict]]:
    """(sub-prefixes, items) directly under `prefix` (GCS JSON API, delimiter '/')."""
    if bucket != config.load("wn3")["summary"]["bucket"]:
        raise PermissionError("S13 lists only the summary bucket")
    prefixes, items, token = [], [], None
    for _ in range(max_pages):
        q = {"prefix": prefix, "delimiter": "/", "maxResults": "1000",
             "fields": "prefixes,items(name,size,timeCreated,updated),nextPageToken"}
        if start_offset:
            q["startOffset"] = start_offset
        if token:
            q["pageToken"] = token
        url = f"{wn3.GCS}/storage/v1/b/{bucket}/o?{urllib.parse.urlencode(q)}"
        body = json.loads(session.get(url, cache=False))
        prefixes += body.get("prefixes", [])
        items += body.get("items", [])
        token = body.get("nextPageToken")
        if not token:
            break
    return prefixes, items


STEP_LIMIT_S = 240   # each step stops after 4 minutes; six steps stay under the 25-minute Bash cap


class StepTimeout(BaseException):  # not Exception: inner `except Exception` must not swallow it
    pass


def _alarm(signum, frame):
    raise StepTimeout(f"step took longer than {STEP_LIMIT_S} s")


def _step(report: dict, name: str, fn, save=None):
    t0 = time.monotonic()
    print(f"....  {name} started", flush=True)
    old = signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(STEP_LIMIT_S)
    try:
        report[name] = {"ok": True, **(fn() or {})}
    except BaseException as exc:  # a spike records every failure (and timeout) and carries on
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        report[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500],
                        "trace": traceback.format_exc(limit=3)[-1500:]}
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    report[name]["seconds"] = round(time.monotonic() - t0, 2)
    print(f"{'PASS' if report[name]['ok'] else 'FAIL'}  {name} ({report[name]['seconds']} s)"
          + ("" if report[name]["ok"] else f": {report[name]['error'][:160]}"), flush=True)
    if save:
        save()   # partial results survive a later step hanging or the session ending
    return report[name]


def _array_summary(a: zarr3.Array) -> dict:
    return {"shape": list(a.shape), "dtype": a.dtype, "chunks": list(a.outer),
            "inner_chunks": list(a.inner) if a.sharded else None, "dims": list(a.dims),
            "codecs": [c["name"] for c in a.codecs] + ([c["name"] for c in a.inner_codecs] if a.sharded else []),
            "attrs": {k: v for k, v in a.attrs.items() if k in ("units", "long_name", "calendar")}}


def _init_of(folder: str) -> tuple[datetime, str] | None:
    m = FOLDER_RE.search(folder)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H").replace(tzinfo=timezone.utc), m.group(3)


def run(run_id: str, out_dir: Path, now: datetime | None = None) -> dict:
    cfg = config.load("wn3")
    s = cfg["summary"]
    now = now or datetime.now(timezone.utc)
    session = net.Session(run_id=None, use_cache=False)
    try:
        session.d = dict(session.d, timeout_s=60, retries=1)
    except Exception:
        pass
    base = wn3.make_getter(session)
    report: dict = {"spike": "S13", "run": run_id, "started_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "bucket": s["bucket"], "billing_header": False}
    ctx: dict = {}
    path = out_dir / run_id / "s13.json"

    def save():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=1, default=str))

    def auth():
        prefixes, items = list_prefix(session, s["bucket"], s["prefix"] + "/")
        ctx["top"] = prefixes
        return {"top_level": prefixes, "top_items": [i["name"] for i in items][:20]}

    def layout():
        live = f"{s['prefix']}/{s['live_dir']}/"
        start = live + (now - timedelta(hours=60)).strftime("%Y%m%d")
        prefixes, _ = list_prefix(session, s["bucket"], live, start_offset=start)
        runs = sorted((r for r in (( _init_of(p), p) for p in prefixes) if r[0]), key=lambda r: r[0][0])
        ctx["live_runs"] = runs
        nn = sorted({r[0][1] for r in runs})
        archive = {}
        for y in s["archive_years"]:
            pfx, its = list_prefix(session, s["bucket"], f"{s['prefix']}/{y}/")
            archive[str(y)] = {"prefixes": [p.rsplit("/", 2)[-2] for p in pfx][:20],
                               "items": [i["name"].rsplit("/", 1)[-1] for i in its][:20]}
        return {"live_runs_seen": len(runs), "newest": runs[-1][1] if runs else None,
                "oldest_seen": runs[0][1] if runs else None, "nn_values": nn,
                "folder_examples": [r[1].rsplit("/", 2)[-2] for r in runs[-3:]], "archive": archive}

    def newest_main():
        runs = [r for r in ctx.get("live_runs", []) if wn3.is_main(r[0][0], cfg)]
        if not runs:
            raise LookupError("no main run in the last 60 hours")
        (init, _), folder = runs[-1]
        url = f"{wn3.GCS}/{s['bucket']}/{folder.rstrip('/')}/predictions.zarr"
        rec = Recorder(base)
        g = wn3.open_store(url, rec)
        names = g.names()
        report["newest_meta"] = {"ok": True, "folder": folder, "consolidated": g.consolidated,
                                 "array_count": len(names), "array_names": names}
        save()
        # Chunk object sizes (metadata only) for the arrays the K-ville feature and seats use.
        sizes = {}
        for var in ("station_head_temperature_2m_p50", "total_cloud_cover_p50", "total_precipitation_1hr_p50"):
            a = g.array(var)
            for lead_i in (0, 11, 23, 119):
                obj = f"{folder.rstrip('/')}/predictions.zarr/{var}/{a._key((lead_i, 0, 0))}"
                try:
                    meta = json.loads(session.get(f"{wn3.GCS}/storage/v1/b/{s['bucket']}/o/"
                                                  f"{urllib.parse.quote(obj, safe='')}?fields=size", cache=False))
                    sizes[f"{var}@lead_index{lead_i}"] = round(int(meta["size"]) / 1e6, 2)
                except urllib.error.HTTPError as exc:
                    sizes[f"{var}@lead_index{lead_i}"] = f"HTTP {exc.code}"
        report["newest_meta"]["chunk_mb_compressed"] = sizes
        save()
        print(f"      chunk sizes saved: {sizes}", flush=True)
        # One timed point read: KRDU station-head temperature p10/p50/p90 at lead 12 (3 chunks).
        t0 = time.monotonic()
        la = g.array(cfg["dims"]["lead"])
        lead12 = int(round(wn3._cf_hours(la.read_all(), la.attrs)[11]))
        ps = wn3.open_point(g, "krdu", ["station_head_temperature_2m"], cfg=cfg, leads=[lead12],
                            stats=["p10", "p50", "p90"])
        return {"folder": folder, "init_utc": init.strftime("%Y-%m-%dT%H:%MZ"),
                "probe": {"lead_h": lead12, "seconds": round(time.monotonic() - t0, 2),
                          "chunks": 3, "mb_downloaded": round(rec.bytes / 1e6, 1),
                          "problems": wn3.validate(ps, cfg), "cell": ps.cells.get("station")}}

    def arrival():
        rows = []
        for (init, _), folder in ctx.get("live_runs", [])[-48:]:
            _, items = list_prefix(session, s["bucket"], folder.rstrip("/") + "/predictions.zarr/")
            _, top = list_prefix(session, s["bucket"], folder)
            times = [datetime.fromisoformat(i[k].replace("Z", "+00:00")) for i in items + top
                     for k in ("timeCreated", "updated") if i.get(k)]
            if not times:
                continue
            first, last = min(times), max(times)
            kind = "main" if wn3.is_main(init, cfg) else "interim"
            target = cfg["cycles"]["arrival_after_init_s"][kind]
            rows.append({"init": init.strftime("%Y-%m-%dT%HZ"), "kind": kind,
                         "first_after_init_min": round((first - init).total_seconds() / 60, 1),
                         "last_after_init_min": round((last - init).total_seconds() / 60, 1),
                         "late_vs_target_min": round(((last - init).total_seconds() - target) / 60, 1),
                         "top_items": [i["name"].rsplit("/", 1)[-1] for i in top][:5]})
        within = [r for r in rows if abs(r["late_vs_target_min"]) <= 30]
        return {"runs": rows, "within_30_min": len(within), "of": len(rows)}

    def archive():
        out = {}
        for y in s["archive_years"]:
            url = wn3.archive_url(y, "main", cfg)
            g = wn3.open_store(url, base)
            ia = g.array(cfg["dims"]["init"])
            inits = wn3._cf_datetimes(ia.read_all(), ia.attrs)
            a = g.array(s["stat_name"].format(var="station_head_temperature_2m", stat="p50"))
            out[str(y)] = {"runs": len(inits), "first": inits[0].strftime("%Y-%m-%dT%HZ"),
                           "last": inits[-1].strftime("%Y-%m-%dT%HZ"), "consolidated": g.consolidated,
                           "temp_p50": _array_summary(a), "temp_p50_chunk_mb": round(a.unit_bytes / 1e6, 2),
                           "jan_feb_main_runs": sum(1 for i in inits if i.month in (1, 2))}
        return {"years": out}

    _step(report, "auth", auth, save)
    _step(report, "layout", layout, save)
    _step(report, "newest_main", newest_main, save)
    _step(report, "arrival", arrival, save)
    _step(report, "archive", archive, save)
    report["pass"] = {
        "auth_no_billing": report["auth"]["ok"],
        "reads_point": report["newest_main"].get("ok", False)
            and not report["newest_main"].get("probe", {}).get("problems"),
        "arrival_within_30_min": report["arrival"].get("ok", False)
            and report["arrival"].get("of", 0) > 0
            and report["arrival"]["within_30_min"] >= 0.9 * report["arrival"]["of"],
    }
    save()
    print(f"wrote {path.relative_to(config.ROOT) if path.is_relative_to(config.ROOT) else path}")
    print("S13 pass checks:", json.dumps(report["pass"]))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.wn3spike")
    ap.add_argument("--run", required=True)
    ap.add_argument("--out-dir", default=str(config.ROOT / "ops/runs/spikes"))
    a = ap.parse_args(argv)
    if not re.fullmatch(r"s\d{8}T\d{6}Z", a.run):
        print("--run must look like s20261208T000000Z", file=sys.stderr)
        return 2
    run(a.run, Path(a.out_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
