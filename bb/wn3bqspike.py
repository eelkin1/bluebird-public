"""Spike S13b: WeatherNext 3 summary statistics from BigQuery (side level WN3, segment 3b).

Runs only in the `example-models` environment (BLUEBIRD_ROLE=wn3), whose network secrets add the
example-reader token to BigQuery and Analytics Hub requests. Free path only: the BigQuery sandbox
(no billing), every query capped by maximumBytesBilled, every real query dry-run first.

1. subscribe: link the WeatherNext listing (config/wn3.yaml bigquery.listing) into the project;
2. tables: the linked tables, their columns, partitioning and size (metadata, no query bytes);
3. choose: the newest 12Z run at least 9 hours old (computed, no query: run 2 found that asking
   BigQuery for the newest init scans the init column of every run, 15.3 GB for 3 days);
4. probe: one surface column at KRDU from the 0.1 deg table; records the dry-run estimate (an
   upper bound for clustered tables) against the real bytes billed;
5. point: KRDU station-head temperature p10/p50/p90, every hour (only if the probe billed little);
6. cost: dry-run estimates for one archive run and every Jan-Feb 2025 12Z run, scaled by the
   probe's billed/estimate ratio;
7. crosscheck: lead 12 p50 from the Zarr store (one chunk) against the BigQuery row.

    python -m bb.wn3bqspike --run RUN [--out-dir ops/runs/spikes]

Writes `ops/runs/spikes/<RUN>/s13b.json` after every step and prints PASS/FAIL lines.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import config, net, wn3, wn3bq
from bb.wn3spike import _step

STATS = ["p10", "p50", "p90"]


def run(run_id: str, out_dir: Path, now: datetime | None = None) -> dict:
    cfg = config.load("wn3")
    bq = cfg["bigquery"]
    now = now or datetime.now(timezone.utc)
    session = net.Session(run_id=None, use_cache=False)
    try:
        session.d = dict(session.d, timeout_s=120, retries=1)
    except Exception:
        pass
    place = config.load("places")["places"][cfg["kville"]["point"]]
    var = cfg["kville"]["variable"]
    cols = [cfg["summary"]["stat_name"].format(var=var, stat=s) for s in STATS]
    report: dict = {"spike": "S13b", "run": run_id, "started_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "project": bq["project"], "max_bytes_billed": bq["max_bytes_billed"]}
    ctx: dict = {}
    path = out_dir / run_id / "s13b.json"

    def save():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=1, default=str))

    def guarded(sql: str, step: str) -> dict:
        """Dry-run (free), refuse above the config cap, then run capped a little above the
        estimate (billing rounds up per table; 10 MB minimum)."""
        dry = wn3bq.run_query(session, sql, dry_run=True, cfg=bq)
        est = dry["bytes_processed"]
        ctx.setdefault("estimates_gb", {})[step] = gb(est)
        report["estimates_gb"] = ctx["estimates_gb"]
        save()
        if est > int(bq["max_bytes_billed"]):
            raise RuntimeError(f"estimate {est / 1e9:.1f} GB is above the {int(bq['max_bytes_billed']) / 1e9:.0f} GB estimate cap")
        cap = min(int(bq["max_bytes_billed"]), max(int(est * 1.05) + 100_000_000, 20_000_000))
        res = wn3bq.run_query(session, sql, cfg=bq, max_bytes=cap)
        billed = res["bytes_billed"] or res["bytes_processed"]
        ctx["billed_total"] = ctx.get("billed_total", 0) + billed
        report["billed_total_gb"] = gb(ctx["billed_total"])
        if billed > int(bq["query_stop_billed"]):
            ctx["probe_billed"] = float("inf")          # stops every later real query
            raise RuntimeError(f"{step} billed {billed / 1e9:.2f} GB, above the 1 GB stop")
        res["estimate_bytes"] = est
        return res

    def gb(n) -> float:
        return round(n / 1e9, 3)

    def subscribe():
        if not bq.get("listing"):
            raise LookupError("config/wn3.yaml bigquery.listing is empty (Owner's E9b part A)")
        return wn3bq.subscribe(session, bq["listing"], cfg=bq)

    def tables():
        names = wn3bq.list_tables(session, cfg=bq)
        info = {n: wn3bq.table_info(session, n, cfg=bq) for n in names[:10]}
        missing = [t for t in bq["tables"].values() if t not in names]
        if missing:
            raise LookupError(f"configured tables not in the linked dataset: {missing}; found {names}")
        have = info[bq["tables"]["station"]]["forecast_fields"]
        absent = [c for c in cols + ["hours"] if c not in have]
        if absent:
            raise LookupError(f"station table lacks {absent}")
        return {"tables": names, "info": info}

    def choose():
        hour = cfg["kville"]["run_hour_utc"]
        init = (now - timedelta(hours=9)).replace(hour=hour, minute=0, second=0, microsecond=0)
        if init > now - timedelta(hours=9):
            init -= timedelta(days=1)
        ctx["init"] = init
        return {"chosen_12z": init.strftime("%Y-%m-%dT%HZ")}

    def probe():
        col = cfg["summary"]["stat_name"].format(var=cfg["variables"]["surface"][0], stat="p50")
        r = guarded(wn3bq.point_sql("surface", place["lat"], place["lon"], ctx["init"], [col], cfg=bq), "probe")
        billed = r["bytes_billed"] or r["bytes_processed"]
        ctx["ratio"] = billed / r["estimate_bytes"] if r["estimate_bytes"] else 1.0
        ctx["probe_billed"] = billed
        if not r["rows"]:
            raise LookupError(f"no rows for {ctx['init']:%Y-%m-%dT%HZ} at KRDU in the 0.1 deg table")
        return {"column": col, "rows": len(r["rows"]), "estimate_gb": gb(r["estimate_bytes"]),
                "billed_gb": gb(billed), "billed_over_estimate": round(ctx["ratio"], 5)}

    def point():
        if ctx.get("probe_billed", float("inf")) > int(bq["probe_max_billed"]):
            raise RuntimeError("probe billed too much (or did not run); real queries stopped")
        # Run 5: a 2.1 TB-estimate query got 403 quotaExceeded ("free query bytes scanned"): the
        # sandbox judges each query by its estimate. Dry runs are free, so price every variant,
        # then read one column per query if each fits under the sandbox limit.
        lat, lon, init = place["lat"], place["lon"], ctx["init"]
        variants = {"station_3cols": ("station", cols)}
        variants.update({f"station_{c.rsplit('_', 1)[1]}": ("station", [c]) for c in cols})
        variants["surface_temperature_2m_p50"] = ("surface", ["temperature_2m_p50"])
        est = {k: gb(wn3bq.run_query(session, wn3bq.point_sql(t, lat, lon, init, c, cfg=bq),
                                     dry_run=True, cfg=bq)["bytes_processed"]) for k, (t, c) in variants.items()}
        report["point_estimates_gb"] = est
        save()
        limit = int(bq["sandbox_estimate_max"]) / 1e9
        plan = [cols] if est["station_3cols"] <= limit else [[c] for c in cols]
        too_big = [c[0] for c in plan if len(c) == 1 and est[f"station_{c[0].rsplit('_', 1)[1]}"] > limit]
        if too_big:
            raise RuntimeError(f"one station column alone estimates over {limit:.0f} GB "
                               f"({too_big}); the sandbox would refuse it")
        merged: dict[int, dict] = {}
        billed = 0
        for i, c in enumerate(plan):
            r = guarded(wn3bq.point_sql("station", lat, lon, init, c, cfg=bq), f"point_{i}")
            billed += r["bytes_billed"] or r["bytes_processed"]
            for row in r["rows"]:
                merged.setdefault(int(row["hours"]), {}).update(row)
        rows = [merged[h] for h in sorted(merged)]
        ctx["rows"] = merged
        bad = [row for row in rows if any(row.get(c) is None for c in cols)
               or not float(row[cols[0]]) <= float(row[cols[1]]) + 1e-6 <= float(row[cols[2]]) + 2e-6]
        return {"rows": len(rows), "queries": len(plan), "first_hour": min(merged, default=None),
                "last_hour": max(merged, default=None),
                "cell": [rows[0]["cell_lat"], rows[0]["cell_lon"]] if rows else None,
                "billed_gb": gb(billed), "out_of_order_percentiles": len(bad), "sample": rows[:3]}

    def cost():
        ratio = ctx.get("ratio")
        if ratio is None:
            raise LookupError("no probe ratio")
        one = ctx["init"].replace(year=2025, month=1, day=15)
        a = wn3bq.run_query(session, wn3bq.point_sql("station", place["lat"], place["lon"], one, cols, cfg=bq),
                            dry_run=True, cfg=bq)
        b = wn3bq.run_query(session, wn3bq.inits_sql(
            "station", place["lat"], place["lon"], datetime(2025, 1, 1, tzinfo=timezone.utc),
            datetime(2025, 3, 1, tzinfo=timezone.utc), cols, hour_utc=cfg["kville"]["run_hour_utc"],
            max_hours=192, cfg=bq), dry_run=True, cfg=bq)
        live = (report.get("point", {}).get("billed_gb", 0) + report.get("probe", {}).get("billed_gb", 0)) * 1e9
        month_live = live * 2 * 31          # two issuances a day, station + surface query each
        return {"archive_one_run_estimate_gb": gb(a["bytes_processed"]),
                "archive_janfeb_2025_12z_estimate_gb": gb(b["bytes_processed"]),
                "archive_janfeb_2025_12z_projected_gb": gb(b["bytes_processed"] * ratio),
                "archive_janfeb_fits_one_query": b["bytes_processed"] <= int(bq["max_bytes_billed"]),
                "live_month_projected_gb": gb(month_live), "free_month_gb": bq["monthly_free_bytes"] / 1e9}

    def crosscheck():
        lead = 12
        if lead not in ctx.get("rows", {}):
            raise LookupError("no BigQuery row at lead 12")
        g = wn3.open_store(wn3.store_url(ctx["init"], cfg), wn3.make_getter(session))
        ps = wn3.open_point(g, cfg["kville"]["point"], [var], cfg=cfg, leads=[lead], stats=["p50"])
        z = float(ps.values[cols[1]][0])
        b = float(ctx["rows"][lead][cols[1]])
        return {"lead_h": lead, "zarr_p50_k": round(z, 3), "bigquery_p50_k": round(b, 3),
                "abs_diff_k": round(abs(z - b), 3)}

    for name, fn in (("subscribe", subscribe), ("tables", tables), ("choose", choose), ("probe", probe),
                     ("point", point), ("cost", cost), ("crosscheck", crosscheck)):
        _step(report, name, fn, save)
    c = report["cost"]
    report["pass"] = {
        "subscribed": report["subscribe"]["ok"],
        "reads_point_series": report["point"].get("ok", False) and report["point"].get("rows", 0) >= 48
            and report["point"].get("out_of_order_percentiles", 1) == 0,
        "fits_free_tier": c.get("ok", False) and report["point"].get("ok", False)
            and c["live_month_projected_gb"] + c["archive_janfeb_2025_12z_projected_gb"] * 2
            < 0.5 * c["free_month_gb"],
        "matches_zarr": report["crosscheck"].get("ok", False) and report["crosscheck"]["abs_diff_k"] <= 0.05,
    }
    save()
    print(f"wrote {path.relative_to(config.ROOT) if path.is_relative_to(config.ROOT) else path}")
    print("S13b pass checks:", json.dumps(report["pass"]))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.wn3bqspike")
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
