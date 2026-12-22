"""`bb runs`: which model cycles have arrived (level 3.4 segment 2).

Product Document section 6: "`bb runs` gates each slot on the cycles actually present: if an
expected cycle is missing, the slot runs with what exists, labels its cards, and schedules one
catch-up run 60 minutes later." Section 26: a model missing from the lineup is reported, never a
failure. The Ensemble seat's first step is to run it and note any missing cycle; the Chief runs
it before `bb pull --full`.

For each product in config/runs.yaml: the newest cycle whose marker file exists (probed newest
first, back `lookback_h`), and the newest cycle that should exist by now (cycle + expect_h).
Status: `ok` (present is the expected cycle or newer), `late` (the expected cycle hasn't
appeared; an older one is used), `none` (nothing in the lookback), `unknown` (the probe failed;
a gap). Labelling cards and scheduling the catch-up belong to the dispatchers (Stage 4); this
command reports `catch_up_utc` for them when anything is late.

    bb runs [--case CASE] [--only gefs,ecmwf,...]

Exit 0: every product ok. Exit 1: something late, missing or unknown (the table still prints).
Exit 2: bad arguments or config.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

from bb import cards, config, ens, grib, net, output, runmeta

COMMAND = "bb runs"


def _cycles(spec: dict) -> list[str]:
    c = spec["cycles"]
    return [f"{h:02d}" for h in range(24)] if c == "all" else [str(x) for x in c]


def expect_h(spec: dict, hh: str) -> float:
    return float((spec.get("expect_by_cycle") or {}).get(hh, spec["expect_h"]))


def candidates(spec: dict, now: datetime, lookback_h: float) -> list[datetime]:
    """Cycles at or before now, newest first, within the lookback."""
    base = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    hours = set(_cycles(spec))
    out = []
    for back in range(int(lookback_h) + 1):
        t = base - timedelta(hours=back)
        if t.strftime("%H") in hours:
            out.append(t)
    return out


def expected(spec: dict, now: datetime, lookback_h: float) -> datetime | None:
    for c in candidates(spec, now, lookback_h):
        if c + timedelta(hours=expect_h(spec, c.strftime("%H"))) <= now:
            return c
    return None


def marker_url(spec: dict, cycle: datetime, models: dict, bucket: str | None = None) -> str:
    m = models["availability_files"][spec["marker"]]
    f = int(spec["fhour"])
    key = m["key"].format(ymd=cycle.strftime("%Y%m%d"), hh=cycle.strftime("%H"), f=f,
                          f2=f"{f:02d}", f3=f"{f:03d}")
    return f"{bucket or m['bucket']}/{key}"


def marker_urls(spec: dict, cycle: datetime, models: dict) -> list[str]:
    """"""
    m = models["availability_files"][spec["marker"]]
    return [marker_url(spec, cycle, models, b) for b in [m["bucket"], *(m.get("mirrors") or [])]]


def exists(url: str, getter) -> bool:
    try:
        return len(getter(url, "bytes=0-31")) > 0
    except (net.Throttled, net.BudgetSpent):
        raise
    except OSError:
        return False


def present_s3(spec: dict, now: datetime, lookback_h: float, models: dict, getter) -> datetime | None:
    for c in candidates(spec, now, lookback_h):
        if any(exists(u, getter) for u in marker_urls(spec, c, models)):
            return c
    return None


def present_geps(models: dict, getter) -> datetime | None:
    meta = ens.parse_geps_meta(getter(models["ens"]["sources"]["geps"]["meta_url"], None).decode())
    return datetime.strptime(meta["init_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def check(now: datetime, getter=grib.http_get, only: list[str] | None = None,
          cfg: dict | None = None, models: dict | None = None) -> tuple[list[dict], list[str]]:
    cfg = cfg or config.load("runs")
    models = models or config.load("models")
    look = float(cfg["lookback_h"])
    rows, gaps = [], []
    for name, spec in cfg["products"].items():
        if only and name not in only:
            continue
        exp = expected(spec, now, look)
        row = {"model": name, "expected_utc": cards.utc_text(exp) if exp else None,
               "present_utc": None, "age_h": None, "status": "unknown"}
        try:
            got = present_geps(models, getter) if spec.get("source") == "open_meteo_meta" \
                else present_s3(spec, now, look, models, getter)
        except Exception as e:  # noqa: BLE001 - one product must not stop the report
            gaps.append(f"{name}: {type(e).__name__}: {e}"[:140])
            rows.append(row)
            continue
        if got is None:
            row["status"] = "none"
            gaps.append(f"{name}: no cycle within the lookback window (lookback_h)")
        else:
            row["present_utc"] = cards.utc_text(got)
            row["age_h"] = round((now - got).total_seconds() / 3600, 1)
            row["status"] = "ok" if exp is None or got >= exp else "late"
            if row["status"] == "late":
                gaps.append(f"{name}: {exp:%d %H}Z cycle expected, newest is {got:%d %H}Z")
        rows.append(row)
    return rows, gaps


def run(now: datetime | None = None, case_id: str = "scratch", **kw) -> tuple[int, str]:
    now = now or datetime.now(timezone.utc)
    cfg = kw.pop("cfg", None) or config.load("runs")
    rows, gaps = check(now, cfg=cfg, **kw)
    bad = [r for r in rows if r["status"] != "ok"]
    catch_up = cards.utc_text(now + timedelta(minutes=float(cfg["catch_up_min"]))) \
        if any(r["status"] == "late" for r in rows) else None
    data = {"checked_utc": cards.utc_text(now), "models": rows, "all_present": not bad,
            "catch_up_utc": catch_up}
    rec = output.Record(COMMAND, "NOAA/ECMWF buckets (marker files), Open-Meteo GEPS metadata",
                        datetime.now(timezone.utc), data, runmeta.current(), gaps=gaps)
    lines = output.table(["model", "newest", "expected", "age h", "status"], [
        [r["model"], (r["present_utc"] or "-")[5:16].replace("T", " "),
         (r["expected_utc"] or "-")[5:16].replace("T", " "), r["age_h"], r["status"]] for r in rows])
    if catch_up:
        lines.append(f"late cycle: run with what exists, label the cards, one catch-up at {catch_up}")
    _, text = output.emit(rec, case_id, lines)
    return (0 if not bad else 1), text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb runs")
    ap.add_argument("--case", default=None)
    ap.add_argument("--only", default=None, help="comma-separated product names")
    a = ap.parse_args(argv)
    import os
    case = a.case or os.environ.get("BLUEBIRD_CASE") or "scratch"
    only = [s.strip() for s in a.only.split(",")] if a.only else None
    try:
        known = set(config.load("runs")["products"])
        if only and not set(only) <= known:
            raise ValueError(f"unknown product(s): {', '.join(sorted(set(only) - known))}")
        code, text = run(case_id=case, only=only)
    except (output.OutputError, ValueError, KeyError, OSError) as e:
        print(f"bb runs: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
