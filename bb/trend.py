"""`bb trend`: the same event across recent runs, per system (level 3.4 segment 5).

Product Document section 9: "`bb trend` — The same valid time across recent runs, read from the
committed guidance history" (Ensemble, Pattern; Red Team and Local rows list it too). Ensemble
tab: "Run `bb trend --event <id> --runs 6 --as probability` ... A steady climb is meaningful; a
sawtooth means the ensembles themselves are unstable and the number is likely to move."

Reads ledger/guidance (written by `python -m bb.guidance record`) for the last
`lookback_days`, keeps records whose signature matches the case's event, one per system and
cycle (the latest recorded wins), and shows the last N cycles per system with each change. Code
labels each system: `jump` (one change of at least `jump_p`), `sawtooth` (direction reversed
`sawtooth_reversals` times with steps of at least `sawtooth_step_p`), `climbing` / `falling`
(every step the same way), else `steady`/`mixed`.

    bb trend --event ID [--case CASE] [--runs N] [--as probability|median]

`--as median` shows the p50 of the event statistic (ensemble centres only). Exit 0: history
found. Exit 1: no history yet for this event (a gap, not an error). Exit 2: bad arguments.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from bb import case as bbcase
from bb import cards, config, events, guidance, output, runmeta, units

COMMAND = "bb trend"


def load_history(sig: str, now: datetime, cfg: dict) -> list[dict]:
    root = config.ROOT / cfg["history_dir"]
    out = []
    for back in range(int(cfg["lookback_days"]) + 1):
        d = (now - timedelta(days=back)).astimezone(timezone.utc)
        day = root / f"{d:%Y}" / f"{d:%m}" / f"{d:%d}"
        if not day.is_dir():
            continue
        for f in sorted(day.glob("*.jsonl")):
            for line in f.read_text().splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("sig") == sig and r.get("cycle_utc"):
                    out.append(r)
    return out


def series(recs: list[dict], runs: int, field: str) -> dict[str, list[dict]]:
    """{system: [{cycle_utc, value}, ...]} oldest first, one per cycle (latest recorded wins)."""
    best: dict[tuple[str, str], dict] = {}
    for r in recs:
        k = (r["system"], r["cycle_utc"])
        if k not in best or r["recorded_utc"] > best[k]["recorded_utc"]:
            best[k] = r
    out: dict[str, list[dict]] = {}
    for (sysname, cyc), r in sorted(best.items()):
        v = r.get("p") if field == "probability" else (r.get("pcts") or {}).get("50")
        if v is not None:
            out.setdefault(sysname, []).append({"cycle_utc": cyc, "value": v})
    return {s: v[-runs:] for s, v in out.items()}


def shape(vals: list[float], cfg: dict) -> str:
    if len(vals) < 2:
        return "one run"
    steps = [b - a for a, b in zip(vals, vals[1:])]
    if any(abs(s) >= float(cfg["jump_p"]) for s in steps):
        return "jump"
    big = [s for s in steps if abs(s) >= float(cfg["sawtooth_step_p"])]
    reversals = sum(1 for a, b in zip(big, big[1:]) if (a > 0) != (b > 0))
    if reversals >= int(cfg["sawtooth_reversals"]):
        return "sawtooth"
    if all(s > 0 for s in steps):
        return "climbing"
    if all(s < 0 for s in steps):
        return "falling"
    return "steady" if all(abs(s) < float(cfg["sawtooth_step_p"]) for s in steps) else "mixed"


def trend(case_id: str, event_id: str, runs: int, field: str, now: datetime) -> tuple[dict, list[str]]:
    cfg = config.load("trend")
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    ej = next((e for e in q["events"] if e["id"] == event_id), None)
    if ej is None:
        raise ValueError(f"no event {event_id!r} in case {case_id}")
    ev = events.parse(ej)
    sig = guidance.signature(ev)
    ser = series(load_history(sig, now, cfg), runs, field)
    if field == "median":
        ser = {s: v for s, v in ser.items() if s not in ("nbm", "wpc", "baseline")}
    systems = {s: {"runs": v, "shape": shape([x["value"] for x in v], cfg),
                   "change": round(v[-1]["value"] - v[0]["value"], 4) if len(v) > 1 else None}
               for s, v in ser.items()}
    gaps = [] if systems else [f"no guidance history yet for {event_id} (signature {sig})"]
    return {"case": case_id, "event": event_id, "kind": ev.kind, "sig": sig, "as": field,
            "runs_asked": runs, "systems": systems}, gaps


def _fmt(v: float, field: str, kind: str) -> str:
    if field == "probability":
        return f"{round(100 * v)}%"
    return units.render(v, "temperature") if kind.startswith("temp") else f"{v:g}"


def lines_for(d: dict) -> list[str]:
    out = [f"Trend for {d['event']} ({d['kind']}), {d['as']}, last {d['runs_asked']} cycles per system"]
    for s, info in d["systems"].items():
        vals = " -> ".join(f"{x['cycle_utc'][5:13].replace('T', ' ')}Z {_fmt(x['value'], d['as'], d['kind'])}"
                           for x in info["runs"])
        out.append(f"  {s}: {vals}  [{info['shape']}]")
    return out


def run(case_id: str, event_id: str, runs: int, field: str, now: datetime | None = None) -> tuple[int, str]:
    now = now or datetime.now(timezone.utc)
    data, gaps = trend(case_id, event_id, runs, field, now)
    data["checked_utc"] = cards.utc_text(now)
    rec = output.Record(COMMAND, "committed guidance history (ledger/guidance)", datetime.now(timezone.utc),
                        data, runmeta.current(), gaps=gaps)
    _, text = output.emit(rec, case_id, lines_for(data))
    return (0 if not gaps else 1), text


def main(argv: list[str] | None = None) -> int:
    cfg = config.load("trend")
    ap = argparse.ArgumentParser(prog="bb trend")
    ap.add_argument("--event", required=True)
    ap.add_argument("--case", default=None)
    ap.add_argument("--runs", type=int, default=int(cfg["default_runs"]))
    ap.add_argument("--as", dest="field", choices=["probability", "median"], default="probability")
    a = ap.parse_args(argv)
    case = a.case or os.environ.get("BLUEBIRD_CASE")
    if not case:
        print("bb trend: name --case (or set BLUEBIRD_CASE)", file=sys.stderr)
        return 2
    if not 1 <= a.runs <= 24:
        print("bb trend: --runs must be 1 to 24", file=sys.stderr)
        return 2
    try:
        code, text = run(case, a.event, a.runs, a.field)
    except (ValueError, OSError, output.OutputError, bbcase.CaseError, events.EventError) as e:
        print(f"bb trend: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
