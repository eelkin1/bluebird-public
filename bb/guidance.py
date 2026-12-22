"""Guidance history: one compact record per event, system and cycle (level 3.4 segment 5).

Product Document section 24: "The guidance history is committed compactly per place, event,
system and cycle (10 to 50 KB per run); `bb trend` and the model-jump trip wire read only this."
Written by each desk run after `bb baseline`, from its baseline.json and baseline_inputs.json:

- each ensemble centre (noaa, ecmwf, canada): its member share for the event, member count,
  p10/p50/p90 of the event statistic over its members (SI), and the cycle it came from;
- nbm: its probability for the event and cycle; wpc (snow/ice): its probability and cycle;
- baseline: p_base and basis, stamped with the newest member cycle.

An event is keyed by its signature (place rounded to 0.01°, kind, operator, threshold and
window), so any case that frames the same event adds to the same history.

    python -m bb.guidance record --case CASE --run RUN

Writes ledger/guidance/<yyyy>/<mm>/<dd>/<RUN>.jsonl (run-unique; *.jsonl merges by union).
Seats never run this (it isn't in any seat row); they read with `bb trend`.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bb import case as bbcase
from bb import config, events

SCHEMA = "guidance.v1"


def _cfg() -> dict:
    return config.load("trend")


def signature(ev: events.Event) -> str:
    return (f"{ev.lat:.2f},{ev.lon:.2f}|{ev.kind}|{ev.op}|{ev.threshold:.4f}|"
            f"{events.utc_text(ev.start)}|{events.utc_text(ev.end)}")


def pct(values: list[float], q: float) -> float:
    """Nearest-rank percentile (no interpolation between members)."""
    v = sorted(values)
    k = max(1, min(len(v), int(-(-q * len(v) // 100))))
    return v[k - 1]


def records(q: dict, inputs: dict, base: dict, run: str, now: datetime) -> list[dict]:
    ecfg = events._cfg()
    tcfg = _cfg()
    paths: list[events.MemberPath] = []
    cycles: dict[str, str] = {}
    for rec in inputs.get("members", []):
        try:
            paths += events.from_ens(rec, ecfg)
        except events.EventError:
            continue
        if rec.get("init_utc"):
            c = ecfg["centres"][rec["source"]]
            cycles[c] = max(cycles.get(c, ""), rec["init_utc"])
    newest = max(cycles.values(), default=None)
    by_event = {e["event"]: e for e in base.get("events", [])}
    out = []
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for ej in q["events"]:
        try:
            ev = events.parse(ej, ecfg)
        except events.EventError:
            continue
        common = {"schema": SCHEMA, "sig": signature(ev), "case": q["case"], "event": ev.id,
                  "kind": ev.kind, "place": ev.place, "run": run, "recorded_utc": stamp}
        per: dict[str, list[dict]] = {}
        for r in events.member_hits(paths, ev, ecfg):
            if r["hit"] is not None:
                per.setdefault(r["centre"], []).append(r)
        for centre, rows in sorted(per.items()):
            vals = [r["value"] for r in rows]
            out.append(common | {"system": centre, "cycle_utc": cycles.get(centre),
                                 "p": round(sum(1 for r in rows if r["hit"]) / len(rows), 4),
                                 "members": len(rows),
                                 "pcts": {str(p): round(pct(vals, p), 3) for p in tcfg["percentiles"]}})
        if not per:
            sn = (inputs.get("snow") or {}).get(ev.id) or {}
            if sn.get("p") is not None and not sn.get("split_end_utc"):
                out.append(common | {"system": "noaa", "cycle_utc": sn.get("init_utc"), "p": round(sn["p"], 4),
                                     "members": sn.get("n")})
            for fam, e in sorted(((inputs.get("snow_families") or {}).get(ev.id) or {}).items()):
                if e.get("p") is not None:
                    out.append(common | {"system": ecfg["centres"].get(fam, fam), "cycle_utc": e.get("init_utc"),
                                         "p": round(e["p"], 4), "members": e.get("n")})
        b = by_event.get(ev.id) or {}
        nbm = (inputs.get("nbm") or {}).get(ev.id) or {}
        if b.get("p_nbm") is not None:
            out.append(common | {"system": "nbm", "cycle_utc": nbm.get("cycle_utc"), "p": round(b["p_nbm"], 4)})
        wpc = (inputs.get("wpc") or {}).get(ev.id) or {}
        if b.get("p_wpc") is not None:
            out.append(common | {"system": "wpc", "cycle_utc": wpc.get("cycle_utc"), "p": round(b["p_wpc"], 4)})
        if b.get("p_base") is not None:
            out.append(common | {"system": "baseline", "cycle_utc": newest or nbm.get("cycle_utc"),
                                 "p": round(b["p_base"], 4), "basis": b.get("basis")})
    return out


def history_path(run: str, now: datetime) -> Path:
    d = now.astimezone(timezone.utc)
    return config.ROOT / _cfg()["history_dir"] / f"{d:%Y}" / f"{d:%m}" / f"{d:%d}" / f"{run}.jsonl"


def record(case_id: str, run: str, now: datetime | None = None) -> tuple[Path, int]:
    now = now or datetime.now(timezone.utc)
    rdir = bbcase.run_dir(case_id, run)
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    inputs = json.loads((rdir / "baseline_inputs.json").read_text())
    base = json.loads((rdir / "baseline.json").read_text())
    recs = records(q, inputs, base, run, now)
    path = history_path(run, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    return path, len(recs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.guidance")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("record")
    s.add_argument("--case", required=True)
    s.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    try:
        path, n = record(a.case, a.run)
    except (OSError, ValueError, KeyError, bbcase.CaseError) as e:
        print(f"bb.guidance: {e}", file=sys.stderr)
        return 2
    print(f"guidance history: {n} records -> {path.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
