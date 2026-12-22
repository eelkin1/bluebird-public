"""Data spike probes for level 1.6 (S5 data fidelity, S6 availability and rate limits).

Unlike the level 1.4 security probes these measure data sources, so they run in the build
thread for the numbers and once more in a bluebird-run task (segment 5) to prove the same
pulls work through that environment's allowlist and shared egress.

    python -m bb.dataspikes s5-nbm --run <run_id> [--cycle YYYYMMDDHH]

Each probe writes ops/runs/spikes/<run_id>/<probe>.json and prints a one-line verdict.
Standard library plus bb only; no response bodies are stored beyond the point values.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from bb import analysis, archive, availability, bufkit, buckets, config, grib, nbm, vtec
from bb.spikes import RUN_ID_RE, write


def probe_s5_nbm(cycle: nbm.Cycle | None = None, getter=grib.raw_get,
                 now: datetime | None = None) -> dict:
    cfg = config.load("models")["spikes"]["s5_nbm"]
    pcts = config.load("models")["nbm"]["temperature_percentiles"]
    place = config.place(cfg["place"])
    cycle = cycle or nbm.latest_cycle(now or datetime.now(timezone.utc), getter=getter)
    start, end = cfg["night_local_hours"]
    fhours = nbm.night_fhours(cycle, place["tz"], start, end)
    r = nbm.pull_percentiles(cycle, cfg["place"], fhours, pcts, workers=cfg["workers"], getter=getter)
    d = r.to_dict()
    rows = d.pop("rows")
    # Sanity: percentiles must not decrease with level at any hour (a decode or ordering bug
    # would show up here), and every value must be a plausible 2 m temperature in kelvin.
    monotonic = all(
        [x["value_k"] for x in rows if x["fhour"] == f] ==
        sorted(x["value_k"] for x in rows if x["fhour"] == f) for f in fhours)
    plausible = all(200.0 < x["value_k"] < 330.0 for x in rows)
    km = max(x["distance_km"] for x in rows)
    passed = r.seconds_total < cfg["time_budget_s"] and monotonic and plausible
    return {"spike": "S5", "check": "nbm-percentiles", **d, "budget_s": cfg["time_budget_s"],
            "monotonic": monotonic, "plausible": plausible, "max_grid_distance_km": km,
            "sample": rows[:: max(1, len(rows) // 8)], "passed": passed}


def probe_s5b(day: datetime, getter=grib.raw_get) -> dict:
    """RTMA/URMA at the K-ville point, BUFKIT at KRDU, native steps from bucket listings."""
    cfg = config.load("models")
    place = config.place("kville")
    checks = []
    for kind in ("rtma", "urma"):
        valid = day.replace(hour=6, minute=0, second=0, microsecond=0)
        t0 = time.monotonic()
        try:
            r = analysis.point(kind, valid, place["lat"], place["lon"], getter=getter)
            ok = 220 < r["t2m_k"] < 320 and r["td2m_k"] <= r["t2m_k"] + 0.5
            checks.append({"check": kind, **r, "seconds": round(time.monotonic() - t0, 2), "passed": ok})
        except Exception as exc:  # noqa: BLE001
            checks.append({"check": kind, "error": f"{type(exc).__name__}: {exc}"[:200], "passed": False})
    bk = cfg["bufkit"]
    for model, fname in bk["files"].items():
        url = f"{bk['base']}/" + bk["path"].format(yyyy=day.strftime("%Y"), mm=day.strftime("%m"),
                                                   dd=day.strftime("%d"), hh="12", model=model, file=fname)
        t0 = time.monotonic()
        try:
            d = bufkit.parse(getter(url, None).decode("latin-1"))
            fh = [s["fhour"] for s in d["soundings"]]
            checks.append({"check": f"bufkit-{model}", "url": url, "soundings": len(fh),
                           "steps": buckets.step_runs(fh), "surface_rows": len(d["surface"]),
                           "levels": len(d["soundings"][0]["levels"]),
                           "seconds": round(time.monotonic() - t0, 2), "passed": len(fh) > 1})
        except Exception as exc:  # noqa: BLE001
            checks.append({"check": f"bufkit-{model}", "url": url,
                           "error": f"{type(exc).__name__}: {exc}"[:200], "passed": False})
    for name, src in cfg["native_step_sources"].items():
        for hh in src["cycles"]:
            prefix = src["prefix"].format(ymd=day.strftime("%Y%m%d"), hh=hh)
            try:
                keys = [o.key for o in buckets.list_objects(src["bucket"], prefix, getter=getter)]
                runs = buckets.step_runs(buckets.forecast_hours(keys, src["pattern"]))
                checks.append({"check": f"steps-{name}-{hh}z", "runs": runs, "passed": bool(runs)})
            except Exception as exc:  # noqa: BLE001
                checks.append({"check": f"steps-{name}-{hh}z",
                               "error": f"{type(exc).__name__}: {exc}"[:200], "passed": False})
    return {"spike": "S5", "day": day.strftime("%Y-%m-%d"), "checks": checks,
            "passed": all(c["passed"] for c in checks)}


def probe_s6(now: datetime | None = None, getter=grib.raw_get) -> dict:
    """Availability table from LastModified (last N days) and a burst-rate check per host."""
    cfg = config.load("models")
    sp = cfg["spikes"]["s6"]
    now = now or datetime.now(timezone.utc)
    rows = availability.delays(availability.jobs(now, sp["days"], cfg), sp["workers"], getter)
    table = availability.summarize(rows)
    missing = sum(t["missing"] for t in table)
    day = (now - timedelta(days=1)).strftime("%Y%m%d")
    nbm_urls = [f"{cfg['nbm']['bucket']}/" + cfg["nbm_core_path"].format(ymd=day, hh="12", fff=f"{f:03d}") + ".idx"
                for f in range(1, 49)]
    hrrr_urls = [f"{cfg['hrrr']['bucket']}/" + cfg["hrrr"]["sfc_path"].format(ymd=day, hh=f"{h:02d}", ff="01") + ".idx"
                 for h in range(24)]
    bk = cfg["bufkit"]
    iem_urls = [f"{bk['base']}/" + bk["path"].format(yyyy=day[:4], mm=day[4:6], dd=day[6:], hh=f"{h:02d}",
                                                     model="hrrr", file=bk["files"]["hrrr"]) for h in range(0, 24, 2)]
    rates = {
        "noaa-s3-nbm": availability.burst(nbm_urls * 3, sp["workers"], getter),   # 144 requests
        "noaa-s3-hrrr": availability.burst(hrrr_urls * 3, sp["workers"], getter),  # 72 requests
        "iem": availability.burst(iem_urls, 2, getter),                            # 12, gentle
    }
    throttled = sum(r["throttled"] for r in rates.values())
    failed = sum(r["requests"] - r["outcomes"].get("ok", 0) for r in rates.values())
    return {"spike": "S6", "days": sp["days"], "samples": len(rows), "missing": missing,
            "table": table, "rates": rates, "throttled": throttled, "failed": failed,
            "passed": missing == 0 and throttled == 0 and failed == 0}


ARCHIVE_SEASONS = {"2024-25": ("2025-01-01", "2025-01-31"), "2025-26": ("2026-01-01", "2026-02-28")}


def probe_archive(getter=grib.raw_get) -> dict:
    """Past-night guidance coverage (NBM qmd/core, HRRR) and the Durham VTEC archive."""
    cfg = config.load("models")
    sp = cfg["spikes"]["archive"]
    nights = archive.nights_from_csv(str(config.ROOT / sp["nights_csv"]), ARCHIVE_SEASONS)
    rows = archive.check(archive.plan(nights, cfg), workers=sp["workers"], getter=getter)
    qmd_cycles = sorted({r["cycle"] for r in rows if r["product"] == "nbm_qmd" and r["cycle"]})
    with ThreadPoolExecutor(max_workers=sp["workers"]) as pool:
        contents = list(pool.map(lambda c: archive.qmd_contents(c, getter, cfg), qmd_cycles))
    by_cycle = {c["cycle"]: c for c in contents}
    coverage = Counter((r["product"], r["issuance"], r["available"]) for r in rows)
    hourly = sum(1 for c in contents if c["hourly_levels"])
    overnight_min = sum(1 for c in contents if c["min_windows"])
    for r in rows:
        if r["product"] == "nbm_qmd" and r["cycle"]:
            r["qmd"] = by_cycle[r["cycle"]]
    warnings = []
    for season, (lo, hi) in ARCHIVE_SEASONS.items():
        for ugc in ("NCZ025", "NCC063"):
            try:
                ev = vtec.kville_relevant(vtec.events(ugc, date.fromisoformat(lo) - timedelta(days=45),
                                                      date.fromisoformat(hi) + timedelta(days=30), getter))
            except OSError as exc:
                warnings.append({"season": season, "ugc": ugc, "error": str(exc)[:200]})
                continue
            for e in ev:
                warnings.append({"season": season, "ugc": ugc, "phenomena": e["phenomena"],
                                 "significance": e["significance"], "name": e["name"],
                                 "issue_utc": e["issue_utc"].isoformat() if e["issue_utc"] else None,
                                 "expire_utc": e["expire_utc"].isoformat() if e["expire_utc"] else None})
    all_files = all(r["available"] for r in rows)
    vtec_ok = not any("error" in w for w in warnings) and len(warnings) > 0
    return {"check": "archive", "nights": len(nights), "rows": rows,
            "coverage": [{"product": p, "issuance": i, "available": a, "n": n}
                         for (p, i, a), n in sorted(coverage.items())],
            "qmd_cycles": len(qmd_cycles), "qmd_cycles_with_hourly_pct": hourly,
            "qmd_cycles_with_overnight_min_pct": overnight_min,
            "vtec_events": warnings, "files_available": all_files, "vtec_ok": vtec_ok,
            # Pass = the files exist and VTEC answers. The hourly-percentile gap is a finding,
            # recorded beside the verdict, not a failure of the archive.
            "passed": all_files and vtec_ok}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.dataspikes")
    ap.add_argument("probe", choices=["s5-nbm", "s5b", "archive", "s6"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--cycle", help="NBM cycle YYYYMMDDHH (UTC); default newest with percentiles")
    a = ap.parse_args(argv)
    if not RUN_ID_RE.fullmatch(a.run):
        ap.error("bad run id")
    cycle = None
    if a.cycle:
        cycle = nbm.Cycle(datetime.strptime(a.cycle, "%Y%m%d%H").replace(tzinfo=timezone.utc))
    if a.probe == "s6":
        result = probe_s6()
        path = write(a.run, a.probe, result)
        print(f"s6: {'PASS' if result['passed'] else 'FAIL'} {result['samples']} files timed, "
              f"{result['missing']} missing; bursts throttled {result['throttled']}, "
              f"failed {result['failed']} -> {path}")
        return 0 if result["passed"] else 1
    if a.probe == "archive":
        result = probe_archive()
        path = write(a.run, a.probe, result)
        print(f"archive: {'PASS' if result['passed'] else 'FAIL'} {result['nights']} nights, "
              f"files {'all' if result['files_available'] else 'NOT all'} present, "
              f"hourly NBM pct in {result['qmd_cycles_with_hourly_pct']}/{result['qmd_cycles']} cycles, "
              f"{len(result['vtec_events'])} VTEC events -> {path}")
        return 0 if result["passed"] else 1
    if a.probe == "s5b":
        day = datetime.now(timezone.utc) - timedelta(days=1)
        result = probe_s5b(day)
        path = write(a.run, a.probe, result)
        bad = [c["check"] for c in result["checks"] if not c["passed"]]
        print(f"s5b: {'PASS' if result['passed'] else 'FAIL'} {len(result['checks'])} checks"
              f"{' failed: ' + ', '.join(bad) if bad else ''} -> {path}")
        return 0 if result["passed"] else 1
    result = probe_s5_nbm(cycle)
    path = write(a.run, a.probe, result)
    verdict = "PASS" if result["passed"] else "FAIL"
    print(f"{a.probe}: {verdict} {result['messages']} msgs {result['bytes'] / 1e6:.0f} MB "
          f"in {result['seconds_total']} s (budget {result['budget_s']} s) -> {path}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
