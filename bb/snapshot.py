"""Snapshots for Ask the Desk: what the quick take reads (level 3.3).

Product Document section 17: "The 7:12 am and 4:22 pm runs write a snapshot for every home base
and registered plan: baseline odds, NBM percentiles, the NWS point forecast, alerts,
forecast-discussion key messages and run times." This module writes one JSON file per place at
`data/snapshots/<run>/<place>.json` (run-unique, so two runs never collide) and finds the newest
one for `bb pull --quick`.

Places: the home bases in `config/tripwires.yaml` plus the plans in the Plans Registry
(`bb.plans`, level 4.3; config/plans.yaml registry_file). Only active plans are written: ended,
cancelled and past ones are skipped. Each source that fails becomes a gap in that place's file; the writer always finishes.

    python -m bb.snapshot write --run RUN [--places krdu,kbos]
    python -m bb.snapshot latest --place PLACE

`write` prints one line per place and exits 0 (all complete) or 1 (some gaps); `latest` prints
the newest snapshot's path and age, exit 1 when none exists. WPC's snow and ice odds come from
`bb.wpc`; NBM window percentiles (overnight low, daytime high, peak gust) from `bb.nbmwin`; and
baseline odds for the standard events in config, read off the NBM curve (basis "nbm",
uncalibrated: a snapshot pulls no ensemble members; `bb pull --full` does).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import baseline as bbbase  # noqa: E402
from bb import cards, config, grib, nbmwin, net, nwsapi, runmeta, wpc  # noqa: E402
from bb.output import atomic_write  # noqa: E402

SCHEMA = "snapshot.v1"
PLACE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")


class SnapshotError(ValueError):
    pass


def _cfg() -> dict:
    return config.load("snapshot")


def places(cfg: dict | None = None, now: datetime | None = None) -> list[dict]:
    """Home bases, then registered plans (each {id, name, lat, lon, kind})."""
    cfg = cfg or _cfg()
    known = config.load("places")["places"]
    out = []
    for pid in config.load("tripwires")["replay"]["home_bases"]:
        p = known[pid]
        out.append({"id": pid, "name": p["name"], "lat": p["lat"], "lon": p["lon"], "kind": "home"})
    from bb import whereabouts
    town = whereabouts.at(now or datetime.now(timezone.utc)).get("town")
    if town:
        out.append(dict(town, kind="home"))
    from bb import plans as bbplans   # level 4.3: every place an upcoming plan touches (both ends of a trip)
    seen = 0
    for x in bbplans.watch_places(now or datetime.now(timezone.utc)):
        pid = str(x["id"])
        if not PLACE_ID.match(pid) or any(o["id"] == pid for o in out):
            continue
        if seen >= int(cfg["max_plans"]):
            break
        seen += 1
        out.append({"id": pid, "name": str(x["name"])[:80], "lat": float(x["lat"]), "lon": float(x["lon"]), "kind": "plan"})
    return out


def odds(nbm_rows: list[dict], cfg: dict | None = None) -> list[dict]:
    """Baseline odds for the configured standard events, one row per matching NBM window."""
    cfg = cfg or _cfg()
    out = []
    for ev in cfg["baseline_events"]:
        for w in nbm_rows:
            if w["kind"] != ev["kind"]:
                continue
            F = bbbase.cdf_from_percentiles(w["pcts"], float(ev["threshold"]))
            if F is None:
                continue
            p = F if ev["op"] in ("<=", "<") else 1.0 - F
            out.append({"event": ev["id"], "kind": ev["kind"], "op": ev["op"], "threshold": ev["threshold"],
                        "start_utc": w["start_utc"], "end_utc": w["end_utc"], "p": round(min(max(p, 0.0), 1.0), 3),
                        "basis": "nbm", "label": bbbase.LABEL, "product": w["product"]})
    return out


def build(place: dict, now: datetime, session: net.Session | None = None, afd_cache: dict | None = None,
          wpc_blobs: dict | None = None, nbm_rows: list[dict] | None = None, nbm_gaps: list[str] | None = None) -> dict:
    """One place's snapshot. Every failing source becomes a gap; nothing raises."""
    gaps: list[str] = []
    nws: dict = {"points": None, "forecast": None, "alerts": None, "afd": None}
    afd_cache = {} if afd_cache is None else afd_cache
    try:
        nws["points"] = nwsapi.points(place["lat"], place["lon"], session)
    except (nwsapi.NwsError, OSError, net.HostNotAllowed) as e:
        gaps.append(f"nws points: {e}"[:160])
    if nws["points"]:
        try:
            nws["forecast"] = nwsapi.forecast(nws["points"]["forecast_url"], session)
        except (nwsapi.NwsError, OSError) as e:
            gaps.append(f"nws forecast: {e}"[:160])
        wfo = nws["points"]["wfo"]
        if wfo not in afd_cache:
            try:
                afd_cache[wfo] = nwsapi.afd(wfo, session)
            except (nwsapi.NwsError, OSError) as e:
                afd_cache[wfo] = None
                gaps.append(f"nws afd {wfo}: {e}"[:160])
        nws["afd"] = afd_cache[wfo]
        if nws["afd"] is not None and not nws["afd"]["key_messages"]:
            gaps.append(f"nws afd {wfo}: no key messages section")
    try:
        nws["alerts"] = nwsapi.alerts(place["lat"], place["lon"], session)
    except (nwsapi.NwsError, OSError, net.HostNotAllowed) as e:
        gaps.append(f"nws alerts: {e}"[:160])
    try:
        snow_ice = wpc.point(place["lat"], place["lon"], now, session, blobs=wpc_blobs)
    except Exception as e:  # noqa: BLE001 - a snapshot never fails on one source
        snow_ice = {"cycle_utc": None, "periods": [], "gaps": [f"wpc: {type(e).__name__}: {e}"[:140]]}
    gaps += snow_ice.pop("gaps")
    gaps += list(nbm_gaps or [])
    nbm_rows = nbm_rows or []
    if not nbm_rows:
        gaps.append("nbm: no window statistics for this place")
    run_times = {
        "nws_forecast_updated": (nws["forecast"] or {}).get("updated"),
        "afd_issued": (nws["afd"] or {}).get("issued"),
        "alerts_checked": cards.utc_text(now) if nws["alerts"] is not None else None,
        "wpc_cycle": snow_ice["cycle_utc"],
        "nbm_cycle": nbm_rows[0]["cycle_utc"] if nbm_rows else None,
    }
    return {"schema": SCHEMA, "place": place, "written_utc": cards.utc_text(now),
            "run": runmeta.current(now=now).run_id, "run_times": run_times,
            "nws": nws, "wpc": snow_ice, "nbm": nbm_rows, "baseline": odds(nbm_rows),
            "gaps": gaps}


def out_dir(cfg: dict | None = None) -> Path:
    return config.ROOT / (cfg or _cfg())["out_dir"]


def write(run: str, only: list[str] | None = None, now: datetime | None = None,
          session: net.Session | None = None, grib_getter=grib.http_get) -> list[dict]:
    if not runmeta.valid_run_id(run):
        raise SnapshotError(f"bad run id {run!r}")
    now = now or datetime.now(timezone.utc)
    cfg = _cfg()
    todo = [p for p in places(cfg, now) if not only or p["id"] in only]
    if only and len(todo) != len(set(only)):
        raise SnapshotError(f"unknown place in {only}")
    folder = out_dir(cfg) / run
    try:
        nbm = nbmwin.pull(todo, now, getter=grib_getter)
    except Exception as e:  # noqa: BLE001 - a snapshot never fails on one source
        nbm = {"cycle_utc": None, "by_place": {}, "gaps": [f"nbm: {type(e).__name__}: {e}"[:140]]}
    afd_cache: dict = {}
    wpc_blobs: dict = {}
    results = []
    for p in todo:
        snap = build(p, now, session, afd_cache, wpc_blobs, nbm["by_place"].get(p["id"]), nbm["gaps"])
        snap["run"] = run
        path = folder / f"{p['id']}.json"
        if path.exists():
            raise SnapshotError(f"snapshot already written: {path.relative_to(config.ROOT)}")
        atomic_write(path, (json.dumps(snap, indent=1) + "\n").encode())
        results.append({"place": p["id"], "path": str(path.relative_to(config.ROOT)), "gaps": snap["gaps"]})
    return results


def _run_time(run_dir: Path) -> str:
    """Run ids are a letter then a UTC stamp (a20261207T212200Z); sort on the stamp."""
    return run_dir.name[1:]


def latest(place: str, cfg: dict | None = None) -> Path | None:
    root = out_dir(cfg)
    if not root.exists():
        return None
    for d in sorted((d for d in root.iterdir() if d.is_dir() and runmeta.valid_run_id(d.name)),
                    key=_run_time, reverse=True):
        f = d / f"{place}.json"
        if f.exists():
            return f
    return None


def age_s(snap: dict, now: datetime) -> float:
    written = datetime.strptime(snap["written_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (now - written).total_seconds()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb snapshot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--run", required=True)
    w.add_argument("--places", default=None, help="comma-separated place ids (default: all)")
    lt = sub.add_parser("latest")
    lt.add_argument("--place", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "write":
        try:
            res = write(a.run, a.places.split(",") if a.places else None)
        except (SnapshotError, OSError, KeyError) as e:
            print(f"bb snapshot: {e}", file=sys.stderr)
            return 2
        for r in res:
            real = r["gaps"]
            print(f"{r['place']}: {r['path']} · " + (f"{len(real)} gaps: " + "; ".join(real)[:200] if real else "complete"))
        return 1 if any(r["gaps"] for r in res) else 0
    if not PLACE_ID.match(a.place):
        print("bb snapshot: bad place id", file=sys.stderr)
        return 2
    path = latest(a.place)
    if path is None:
        print(json.dumps({"ok": False, "place": a.place, "error": "no snapshot"}))
        return 1
    snap = json.loads(path.read_text())
    print(json.dumps({"ok": True, "path": str(path.relative_to(config.ROOT)),
                      "age_s": round(age_s(snap, datetime.now(timezone.utc)))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
