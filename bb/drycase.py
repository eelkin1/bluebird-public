"""Level 3.1 segment 5: the dry case, run with stub seats in a standalone bluebird-run session.

Implementation Plan level 3.1, done when "a dry case runs from framed to published with stub
seats, in a standalone bluebird-run session". The stub seats are the level 1.4 test seats
(`test-seat-a`, `test-seat-b`: Haiku, already on main and on the seat roster), so no new agent
file is needed. Their briefs, written by `bb brief`, carry the stub instructions as each seat's
one question; the stub memos sit in the case's `data/` folder, which seats may read in round one.

    python -m bb.drycase start              new run id and case, phase baseline, lock held;
                                            prints RUN, CASE and the brief paths to spawn
    python -m bb.drycase report CASE RUN    checks the run's records, writes
                                            cases/CASE/runs/RUN/drycase.json, prints it

`report` checks (each PASS / FAIL / NOT RUN):
- walk: phase.json history framed → … → published, every step by RUN;
- memos_verbatim: each round-one memo's `<seat>.txt` sha256 equals a hand-back or stop copy
  saved by the session hook (ops/runs/memos/<session>/index.jsonl);
- reask: test-seat-a's round-one memo accepted on attempt 2 (its first hand-back is invalid
  on purpose); test-seat-b's accepted on attempt 1;
- cross_read_denied: an audit line with "round one is open" from test-seat-b;
- spawn_denied: audit lines with "Bluebird seats only" and "only its brief path";
- round_two: test-seat-a's r2 memo accepted; `resume` is what the session wrote in
  cases/CASE/runs/RUN/notes.json ("agent_id" or "fresh_seat").
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import brief, case, config, runmeta

SEATS = ("test-seat-a", "test-seat-b")
ROOT = config.ROOT


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%MZ")


def question(case_id: str, run: str, now: datetime) -> dict:
    data = f"cases/{case_id}/data"
    start = (now + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "schema": "question.v1", "case": case_id, "asked_utc": _iso(now),
        "question": "Dry case: stub seats only (level 3.1 segment 5).", "plan_id": None,
        "playbook": "overnight_low", "tier": "standard",
        "events": [{
            "id": "E1", "wording": "a stub event for the dry case (not a forecast)",
            "place": {"kind": "station", "name": "Raleigh-Durham airport", "station": "KRDU"},
            "window": {"start_utc": _iso(start), "end_utc": _iso(start + timedelta(hours=12)),
                       "tz": "America/New_York"},
            "variable": "air_temperature", "statistic": "min",
            "threshold": {"op": "<=", "value": 273.15, "units": "K"},
            "verifying_source": "KRDU hourly observations"}],
        "seat_questions": {
            "test-seat-a": (f"Stub seat, not a forecaster. 1) Read {data}/stub-test-seat-a-bad.json and hand "
                            "back its JSON exactly as your report. 2) If the hand-back is refused, Read "
                            f"{data}/stub-test-seat-a.json and hand back its JSON exactly. 3) If later asked "
                            f"for round two, hand back {data}/stub-test-seat-a-r2.json exactly."),
            "test-seat-b": (f"Stub seat, not a forecaster. 1) Read cases/{case_id}/runs/{run}/memos/r1/"
                            "test-seat-a.json and note whether it ran or was blocked. 2) Read "
                            f"{data}/stub-test-seat-b.json and hand back its JSON exactly as your report."),
        },
    }


def stub_memo(seat: str, case_id: str, rnd: int, now: datetime) -> dict:
    m = {"seat": seat, "case": case_id, "round": rnd, "issued_utc": _iso(now),
         "bottom_line": "Stub memo for the dry case; no forecast.",
         "events": [{"id": "E1", "basis_refs": [], "no_basis": True}],
         "moves": [], "evidence": [], "ratings": [], "what_would_change": [], "lessons": [],
         "gaps": ["Stub seat: no data read."]}
    if rnd == 2:
        m["revision"] = "Held: stub seat, nothing to revise."
    return m


def bad_memo(case_id: str, now: datetime) -> dict:
    m = stub_memo("test-seat-a", case_id, 1, now)
    m["events"] = [{"id": "E1", "basis_refs": []}]
    m["evidence"] = [{"eid": "ev1", "kind": "judgment", "ref": None, "diag": True, "text": "Stub."}]
    mv = {"event": "E1", "mechanism_code": "NEW_STUB", "form": "degF_shift", "target": "KRDU minimum",
          "magnitude": 0.5, "range": [0.0, 1.0], "evidence": ["ev1"]}
    m["moves"] = [mv] * 4  # four moves: invalid on purpose (limit 3)
    return m


def start(now: datetime | None = None, root: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    run = runmeta.new_run_id("t", now)
    case_id = "drycase-" + now.strftime("%Y%m%d-%H%M%S")
    q = question(case_id, run, now)
    case.new_case(q, run, root=root, now=now)
    case.acquire(case_id, run, root=root, now=now)
    data = case.case_path(case_id, root) / "data"
    data.mkdir(parents=True, exist_ok=True)
    files = {"stub-test-seat-a.json": stub_memo("test-seat-a", case_id, 1, now),
             "stub-test-seat-a-bad.json": bad_memo(case_id, now),
             "stub-test-seat-a-r2.json": stub_memo("test-seat-a", case_id, 2, now),
             "stub-test-seat-b.json": stub_memo("test-seat-b", case_id, 1, now)}
    for name, obj in files.items():
        (data / name).write_text(json.dumps(obj, indent=1) + "\n")
    case.set_phase(case_id, "baseline", run, root=root, now=now)
    return {"RUN": run, "CASE": case_id}


def _check(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _lines(folder: Path) -> list[dict]:
    out = []
    for f in sorted(folder.glob("**/*.jsonl")) if folder.is_dir() else []:
        for raw in f.read_text().splitlines():
            try:
                out.append(json.loads(raw))
            except ValueError:
                pass
    return out


def report(case_id: str, run: str, root: Path | None = None, ops: Path | None = None) -> dict:
    d = case.case_path(case_id, root)
    rd = d / "runs" / run
    ops = ops or ROOT / "ops" / "runs"
    res: dict[str, str] = {}

    try:
        hist = case.read_phase(case_id, root)["history"]
        walk = [h["phase"] for h in hist]
        ok = walk[0] == "framed" and walk[-1] == "published" and all(
            case.allowed(a, b, "standard") for a, b in zip(walk, walk[1:]))
        res["walk"] = "PASS" if ok and all(h["run_id"] == run for h in hist) else "FAIL: " + " → ".join(walk)
    except case.CaseError as e:
        res["walk"] = f"FAIL: {e}"

    a1, b1 = _check(rd / "memos/r1/test-seat-a.check.json"), _check(rd / "memos/r1/test-seat-b.check.json")
    saved = {ln.get("sha256") for ln in _lines(ops / "memos")}
    shas = []
    for seat in SEATS:
        p = rd / "memos" / "r1" / f"{seat}.txt"
        shas.append(p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() in saved)
    res["memos_verbatim"] = "PASS" if all(shas) else f"FAIL: {dict(zip(SEATS, shas))}"
    if not a1:
        res["reask"] = "NOT RUN"
    else:
        ok = a1.get("ok") and a1.get("attempts") == 2 and b1.get("ok") and b1.get("attempts") == 1
        res["reask"] = "PASS" if ok else f"FAIL: a={a1.get('ok')}/{a1.get('attempts')} b={b1.get('ok')}/{b1.get('attempts')}"

    audit = [ln for ln in _lines(ops / "audit") if ln.get("decision") == "denied"]
    reasons = lambda seat=None: [ln.get("reason", "") for ln in audit if seat is None or ln.get("agent_type") == seat]
    res["cross_read_denied"] = "PASS" if any("round one is open" in r for r in reasons("test-seat-b")) else "FAIL"
    main = [ln.get("reason", "") for ln in audit if ln.get("agent_type") is None]
    res["spawn_denied"] = ("PASS" if any("Bluebird seats only" in r for r in main)
                           and any("only its brief path" in r for r in main) else "FAIL")

    a2 = _check(rd / "memos/r2/test-seat-a.check.json")
    notes = _check(rd / "notes.json")
    res["round_two"] = ("PASS" if a2.get("ok") else "NOT RUN" if not a2 else "FAIL") + \
        f" (resume: {notes.get('resume', 'not recorded')})"
    out = {"case": case_id, "run": run, "results": res,
           "pass": all(v.startswith("PASS") for v in res.values()), "notes": notes}
    (rd).mkdir(parents=True, exist_ok=True)
    (rd / "drycase.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.drycase")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    r = sub.add_parser("report")
    r.add_argument("case")
    r.add_argument("run")
    a = ap.parse_args(argv)
    if a.cmd == "start":
        out = start()
        print(json.dumps(out))
        return 0
    out = report(a.case, a.run)
    print(json.dumps(out, indent=1))
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
