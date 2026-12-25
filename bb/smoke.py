"""`python -m bb.smoke`: the runtime smoke check (desk reliability segment 13, addendum rule B5).

    python -m bb.smoke start --run RUN       # copies the canned case, prints {"case": ..., "run": ...}
    (or, when no rehearsal is due, records that and prints {"skip": true, "closing": ...}; --force always runs)
    python -m bb.desk next --case CASE --run RUN --smoke   # the same loop as a live run

The driver's `--smoke` turns on recorded inputs, the recorded clock, no card, no push, no ledger,
and writes the summary at the end (`summary`). PASS = the run reached `done` with status ok, every
staffed seat filed a memo, and lint passed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import case as bbcase  # noqa: E402
from bb import config  # noqa: E402

SOURCE_CASE = "rdu-freeze-20261211-2"
SOURCE_RUN = "d20261208T165031Z"
TIER = "standard"


REPO = Path(__file__).resolve().parents[1]


def _repo_case(case: str) -> Path:
    """The recorded case lives in the repo checkout (also when tests stage another root)."""
    return REPO / "cases" / case


def fingerprint() -> str | None:
    """One hash over the committed risky files (config/smoke.yaml); None when git can't say."""
    paths = config.load("smoke")["risky"]
    try:
        r = subprocess.run(["git", "-C", str(REPO), "ls-tree", "-r", "HEAD", "--", *[p.rstrip("/") for p in paths]],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return hashlib.sha256(r.stdout.encode()).hexdigest()[:16] if r.returncode == 0 and r.stdout else None


def due(now: datetime, folder: Path | None = None) -> str | None:
    """Why the rehearsal should run now, or None. Unsure means run."""
    last = None
    for p in (folder or config.ROOT / "ops" / "smoke").glob("*.json"):      # d* scheduled, t* a builder's test fire
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and not rec.get("skipped") and not rec.get("paused") \
                and str(rec.get("finished_utc") or "") >= str((last or {}).get("finished_utc") or ""):
            last = rec
    if last is None:
        return "no earlier rehearsal on record"
    if not last.get("pass"):
        return "the last rehearsal failed"
    fp = fingerprint()
    if fp is None or fp != last.get("risky"):
        return "a risky file changed since the last rehearsal"
    try:
        t = datetime.fromisoformat(last["finished_utc"].replace("Z", "+00:00"))
    except (KeyError, ValueError, AttributeError):
        return "the last rehearsal has no time"
    # half a day of slack: the routine starts at 11:07 but finishes a few minutes later
    if now - t >= timedelta(days=float(config.load("smoke")["full_every_days"]) - 0.5):
        return "a week since the last rehearsal"
    return None


def skip(run: str, now: datetime, do_commit: bool = True) -> dict:
    """Nothing due: leave a record (so a routine that stopped starting still shows as missing) and end."""
    from bb.output import atomic_write
    rec = {"schema": "smoke.v1", "run": run, "skipped": True, "pass": True, "problems": [],
           "why": "passed within the week and no risky file changed since",
           "finished_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    out = config.ROOT / "ops" / "smoke" / f"{run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out, json.dumps(rec, indent=1).encode())
    saved = "not committed (test)"
    if do_commit:
        import contextlib
        import io
        from bb import commit, usage
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            usage.main(["snapshot"])
            code = commit.main(["-m", f"Smoke check {run}: nothing due", "--branch", "main", "--run", run, "--slot", run,
                                f"ops/smoke/{run}.json", "ops/runs"])
        saved = "pushed" if code == 0 else "failed"
    return {"ok": True, "skip": True, "closing": f"Rehearsal not due: {rec['why']} · records: {saved}"}


def start(run: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    base = f"smoke-{now:%Y%m%d}"
    case, n = base, 1
    while bbcase.case_path(case).exists():
        n += 1
        case = f"{base}-{n}"
    src = _repo_case(SOURCE_CASE)
    dst = bbcase.case_path(case)
    dst.mkdir(parents=True)
    q = json.loads((src / "question.json").read_text())
    q["case"] = case
    q["tier"] = TIER
    q["seat_questions"] = {k: v.replace(SOURCE_CASE, case).replace(SOURCE_RUN, run)
                           for k, v in q.get("seat_questions", {}).items()}
    (dst / "question.json").write_text(json.dumps(q, indent=1))
    shutil.copytree(src / "data", dst / "data")
    (dst / "phase.json").write_text(json.dumps({"case": case, "phase": "framed", "tier": TIER,
                                                "run_id": "i" + run[1:], "history": []}))
    rdir = bbcase.run_dir(case, run)
    rdir.mkdir(parents=True, exist_ok=True)
    shutil.copy(src / "runs" / SOURCE_RUN / "baseline_inputs.json", rdir / "baseline_inputs.json")
    (dst / "smoke.json").write_text(json.dumps({"now": q["asked_utc"], "source": f"{SOURCE_CASE}/{SOURCE_RUN}",
                                                "started_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}))
    return {"ok": True, "case": case, "run": run}


def afternoon(case: str) -> int:
    """Run the afternoon driver's offline rehearsal here, in the runtime environment (level 4.1
    segment 2, rule B5), and file the result with the smoke case for the summary."""
    import contextlib
    import io
    from bb import rehearse_afternoon
    if not is_smoke(case):
        print(json.dumps({"ok": False, "error": f"{case} is not a smoke case"}))
        return 1
    from bb import b10, drill
    buf = io.StringIO()

    def rehearse():
        with contextlib.redirect_stdout(buf):
            res = [rehearse_afternoon.run_one(sc) for sc in rehearse_afternoon.SCENARIOS]
            # level 5.1: the failure drills run here too, in the runtime environment (B5)
            for d in drill.DRILLS:
                r = drill.run_one(d)
                res.append({"id": f"drill:{d.id}", "pass": r["pass"], "outcome": "drill", "problems": r["problems"]})
        return res
    results, wrote = b10.guarded(rehearse, config.ROOT, allow=(f"cases/{case}/", "out/", "uv.lock", ".venv"))
    results.append({"id": "b10-guard", "pass": not wrote, "outcome": "guard",
                    "problems": [f"a rehearsal wrote into the repo: {', '.join(wrote[:5])}"] if wrote else []})
    rec = {"passed": sum(r["pass"] for r in results), "total": len(results),
           "results": [{k: r[k] for k in ("id", "pass", "outcome", "problems")} for r in results]}
    (bbcase.case_path(case) / "afternoon.json").write_text(json.dumps(rec, indent=1))
    print(json.dumps({"ok": rec["passed"] == rec["total"], "passed": rec["passed"], "total": rec["total"]}))
    return 0


def is_smoke(case: str) -> bool:
    return (bbcase.case_path(case) / "smoke.json").is_file()


def recorded_now(case: str) -> datetime:
    s = json.loads((bbcase.case_path(case) / "smoke.json").read_text())["now"]
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def summary(st: dict) -> dict:
    """The pass/fail record of one smoke run, from the driver's state."""
    rdir = bbcase.run_dir(st["case"], st["run"])
    seats = [s["seat"] for s in st.get("seats", {}).get("round_one", [])] + \
        [s["seat"] for s in st.get("seats", {}).get("challenge", [])]
    filed = {p.stem for d in ("memos/r1", "memos/r2", "challenge") if (rdir / d).is_dir()
             for p in (rdir / d).glob("*.json") if not p.stem.endswith(".check")}
    lint = []
    if (rdir / "lint.jsonl").is_file():
        lint = [json.loads(x) for x in (rdir / "lint.jsonl").read_text().splitlines() if x.strip()]
    full = [r for r in lint if not r.get("quick")]
    lint_ok = any(r.get("ok") for r in full)
    first_ok = next((i for i, r in enumerate(full) if r.get("ok")), None)
    tries = len(full) if first_ok is None else first_ok + 1
    redrafts = 0 if first_ok is None else len(full) - tries
    missing = [s for s in seats if s not in filed]
    problems = []
    if st["status"] == "failed" and st.get("reason") == "paused":
        return {"schema": "smoke.v1", "case": st["case"], "run": st["run"], "pass": True, "paused": True,
                "problems": [], "seats": seats, "memos_filed": [], "lint_tries": 0, "lint_first_errors": [],
                "steps": st.get("log", [])[-40:], "afternoon": None,
                "finished_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if st["status"] != "ok":
        problems.append(f"run {st['status']}: {st.get('reason')}: {st['notes'][-1] if st['notes'] else ''}")
    problems += [f"carried on past {c['step']} ({c['reason']}): {c['why'][:120]}" for c in st.get("carried") or []]
    if not seats:
        problems.append("no seats were staffed")
    if missing:
        problems.append("no memo filed by " + ", ".join(missing))
    if st["status"] == "ok" and not lint_ok:
        problems.append("lint never passed")
    pm = None
    pm_path = bbcase.case_path(st["case"]) / "afternoon.json"
    if pm_path.is_file():   # level 4.1: the afternoon run's rehearsal in the runtime environment
        pm = json.loads(pm_path.read_text())
        bad = [r["id"] for r in pm.get("results", []) if not r.get("pass")]
        if bad:
            problems.append("afternoon rehearsal failed: " + ", ".join(bad))
    return {"schema": "smoke.v1", "case": st["case"], "run": st["run"], "pass": not problems, "risky": fingerprint(),
            "problems": problems, "seats": seats, "memos_filed": sorted(filed & set(seats)),
            "lint_tries": tries, "redrafts": redrafts,
            "lint_first_errors": next((r.get("errors", []) for r in full if not r.get("ok")), []) if tries > 1 else [],
            "steps": st.get("log", [])[-40:],
            "afternoon": None if pm is None else {"passed": pm.get("passed"), "total": pm.get("total")},
            "finished_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.smoke")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--run", required=True)
    s.add_argument("--force", action="store_true", help="run even when no rehearsal is due (a builder's test fire)")
    sub.add_parser("afternoon", help="the afternoon run's rehearsal, filed with the smoke case").add_argument(
        "--case", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "afternoon":
        return afternoon(a.case)
    try:
        now = datetime.now(timezone.utc)
        why = "asked for" if a.force else due(now)
        out = skip(a.run, now) if why is None else start(a.run) | {"why": why}
    except (bbcase.CaseError, OSError, ValueError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
