"""Each scenario plays the 4:22 pm run against the real driver (`bb.dispatch next`) and the real
modules it calls (ledger, readings, card acks, app state, footer cards, the push decision, the
failure push) in a scratch folder, on recorded inputs:

The session's part (list taps, write cards, push) is played as a well-behaved session would,
except where a scenario says a step fails. Each push is checked against the run-role push hook
(ops/hooks/seat_policy.py check_push): it must be today's recorded alert, status sending.

    python -m bb.dispatch rehearse [--only ID ...]

prints one line per scenario and a JSON summary; exit 0 when all pass, 1 otherwise.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
# F1 (step 1): the K-ville replay check (bb.kvreplay) reads each scratch root before it is removed
CAPTURE: Callable[[str, Path], None] | None = None
DAY = date(2026, 1, 23)                                   # the pre-storm golden night
NOW = datetime(2026, 1, 23, 21, 22, 40, tzinfo=timezone.utc)   # 4:22 pm ET that day
RUN = "a20260123T212240Z"
_GRACE: dict[tuple, dict] = {}


def clock(day: date) -> datetime:
    """4:22 pm ET on `day`, in UTC (the afternoon run's slot)."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(config.load("places")["places"]["zip27708"]["tz"])
    return datetime(day.year, day.month, day.day, 16, 22, 40, tzinfo=tz).astimezone(timezone.utc)


@dataclass
class Scenario:
    id: str
    what: str
    expect: str                                  # ok | ok+push | partial | failed:<reason>
    shift_tonight: bool = False
    grace_fails: int = 0                         # how many `bb grace` tries fail (2 = all)
    session_fails: tuple[str, ...] = ()          # "taps", a batch path, or "push"
    commit_fails: bool = False
    checks: list[Callable[[dict, list[dict], Path], str | None]] = field(default_factory=list)
    # F1 (step 1): a recorded day other than the golden night, and which inputs the run had.
    # inputs "golden" = the original rehearsal raw (no WeatherNext, no warnings, no ice/snow for night 1);
    # "recorded" = every stored input for the day (WeatherNext station and grid, VTEC events where recorded,
    # the 16:22 NBM ice/snow for night 1, GEFS ice/snow for nights 3-7); minus any source in `drop`.
    day: date = DAY
    inputs: str = "golden"
    drop: tuple[str, ...] = ()

    @property
    def now(self) -> datetime:
        return NOW if self.day == DAY else clock(self.day)

    @property
    def run(self) -> str:
        return "a" + self.now.strftime("%Y%m%dT%H%M%SZ")


# ---- checks ---------------------------------------------------------------------------------------

def _pushes(seen):
    return [i for i in seen if i["do"] == "push"]


def no_push(st, seen, root):
    return f"pushed {len(_pushes(seen))} time(s)" if _pushes(seen) else None


def one_push(kind: str):
    def check(st, seen, root):
        p = _pushes(seen)
        if len(p) != 1:
            return f"expected one {kind} push, got {len(p)}"
        msg = p[0]["message"]
        if kind == "outlook" and "FORECAST:" not in msg:
            return f"outlook push lacks FORECAST: {msg}"
        if kind == "failure" and ("FORECAST" in msg or "didn't finish" not in msg):
            return f"failure push wording: {msg}"
        return None
    check.__name__ = f"one_{kind}_push"
    return check


def cards_before_push(st, seen, root):
    order = [i.get("batch") or i["do"] for i in seen]
    if "push" in order and "out/cards_batch.json" in order and order.index("push") < order.index("out/cards_batch.json"):
        return "pushed before the night cards were written"
    return None


def final_card_last(st, seen, root):
    writes = [i["batch"] for i in seen if i["do"] == "write_cards"]
    if not writes or writes[-1] != "out/final_batch.json":
        return f"last card write was {writes[-1:] or 'none'}, not the final footer card"
    return None


def footer_failed(st, seen, root):
    b = json.loads((root / "out" / "final_batch.json").read_text())
    stat = [w["data"]["payload"].get("status") for w in b["writes"] if w["data"]["card_id"].startswith("now/heartbeat")]
    return None if stat == ["failed"] else f"footer card status {stat}, expected failed"


def ledger_has_prediction(st, seen, root):
    files = list((root / "ledger").rglob("*.jsonl"))
    text = "".join(f.read_text() for f in files)
    return None if "2026-01-23" in text else "no ledger line for the night"


# ---- staging --------------------------------------------------------------------------------------

def _stage() -> Path:
    """A scratch root: read-only repo folders linked in, written state (ledger, alerts, out,
    ops/runs, data/kville/readings) real folders, so nothing touches the repo."""
    root = Path(tempfile.mkdtemp(prefix="bb-rehearse-pm-"))
    for name in (".claude", "knowledge", "schemas", "docs", "config", "app", "bb", "evals"):
        if (REPO / name).exists():
            (root / name).symlink_to(REPO / name)
    (root / "data" / "kville").mkdir(parents=True)
    for p in (REPO / "data").iterdir():
        if p.name != "kville":
            (root / "data" / p.name).symlink_to(p)
    for p in (REPO / "data" / "kville").iterdir():
        if p.name != "readings":
            (root / "data" / "kville" / p.name).symlink_to(p)
    (root / "ops").mkdir()
    for name in ("hooks", "policy", "run-steps"):
        (root / "ops" / name).symlink_to(REPO / "ops" / name)
    (root / "out").mkdir()
    return root


def _taps(root: Path, sc: Scenario) -> None:
    d = root / "out" / "taps" / "taps"
    d.mkdir(parents=True, exist_ok=True)
    docs = [{"tap_id": "reading-20260124023000-ab12", "kind": "reading", "value": True,
             "tapped_utc": "2026-01-24T02:30:00Z", "temp_f": 33, "place": "Durham"}]
    if sc.shift_tonight:
        docs.append({"tap_id": f"shift-{sc.day:%Y%m%d}120000-cd34", "kind": "shift", "value": True,
                     "tapped_utc": f"{sc.day.isoformat()}T12:00:00Z", "day": sc.day.isoformat(), "shift": "night"})
    for i, doc in enumerate(docs):
        (d / f"{i:02d}.json").write_text(json.dumps(doc))


_INP = None
_MODELS = None


def _shared():
    global _INP, _MODELS
    if _INP is None:
        from bb import btecall, gracerun
        _INP = btecall.Inputs()
        _MODELS = gracerun.Models(inp=_INP)
    return _INP, _MODELS


def recorded_raw(day: date, inputs: str = "golden", drop: tuple[str, ...] = ()) -> dict:
    """The raw rows the afternoon run would have fetched on `day`, from stored records only."""
    inp, _ = _shared()
    d = day.isoformat()
    srcs = {"gefs", "ecmwf"} - set(drop)
    raw = {"issued": d, "nbm": [r for r in inp.raw.nbm if r["night"] == d],
           "ens": [r for r in inp.raw.ens if r["night"] == d and r["source"] in srcs],
           "lead": [r for r in inp.lead if r["issued"] == d], "obs": {}, "inputs": {}, "evts": []}
    if inputs == "golden":
        raw["ens_icesnow"] = json.loads((config.ROOT / "bb/tests/fixtures/kvicesnow/golden_20260123.json").read_text())
        return raw
    import csv as _csv
    from bb import btwn3, btwn3lead
    if "wn3" not in drop:
        st, gr = btwn3.load_station(None), btwn3lead.load_grid(None)
        raw["wn3"] = {d: st[d]} if d in st else {}
        raw["wn3_grid"] = {d: gr[d]} if d in gr else {}
    vt = config.ROOT / "bb/tests/fixtures/vtec/ncz025_20260120_20260205.json"
    if date(2026, 1, 23) <= day <= date(2026, 2, 4):
        from bb import vtec
        raw["evts"] = vtec.events("NCZ025", day - timedelta(days=3), day + timedelta(days=1),
                                  getter=lambda url, _h: vt.read_bytes())
    gi = config.ROOT / config.load("backtest")["ecall"]["out_dir"] / "grace_inputs.csv"
    for r in _csv.DictReader(gi.open()):
        if r["night"] == d and r["issuance"] == "16:22" and r["status"] == "ok":
            raw["inputs"][d] = {"p_ice_001in": float(r["p_ice_001in"]), "p_snow_2in": float(r["p_snow_2in"])}
    ens_is = {}
    for f in sorted((config.ROOT / "data" / "kville" / "icesnow").glob("gefs_*.csv")):
        for r in _csv.DictReader(f.open()):
            if r["issued"] == d:
                ens_is[r["night"]] = {"p_snow_2in": float(r["p_snow_2in"]), "p_ice_001in": float(r["p_ice_001in"]),
                                      "n": int(r["n"]), "cycle": r["cycle"][:10].replace("-", "") + "T12Z"}
    raw["ens_icesnow"] = ens_is
    return raw


def _grace_once(sc: Scenario | None = None) -> dict:
    """The recorded day through the live `bb grace` code, once per process and input set (about 30 s)."""
    day, inputs, drop = (sc.day, sc.inputs, sc.drop) if sc else (DAY, "golden", ())
    key = (day, inputs, drop)
    if key not in _GRACE:
        from bb import gracerun
        _, models = _shared()
        raw = recorded_raw(day, inputs, drop)
        now = NOW if day == DAY else clock(day)
        tmp = Path(tempfile.mkdtemp(prefix="bb-grace-")) / "cards_batch.json"
        orig = gracerun.storm_grace_last_night
        gracerun.storm_grace_last_night = lambda today, root=None: False
        try:
            gracerun.run(day, f"da-{day:%Y%m%d}", raw=raw, models=models, batch=tmp, now=now)
        finally:
            gracerun.storm_grace_last_night = orig
        _GRACE[key] = {"batch": tmp.read_text(), "grace": (tmp.parent / "grace.json").read_text()}
    return _GRACE[key]


# ---- the walk -------------------------------------------------------------------------------------

def _fake_run(real, sc: Scenario, counts: dict):
    def run(module, argv):
        key = f"{module} {argv[0]}" if argv and not argv[0].startswith("-") else module
        if key == "gracerun":
            counts["grace"] += 1
            if counts["grace"] <= sc.grace_fails:
                return 1, "ConnectionResetError: [Errno 104] Connection reset by peer (IEM warnings)"
            g = _grace_once(sc)
            batch = Path(argv[argv.index("--batch") + 1])
            batch.write_text(g["batch"])
            (batch.parent / "grace.json").write_text(g["grace"])
            return 0, f"bb grace · replayed recorded day {sc.day.isoformat()}"
        if key == "usage snapshot":           # writes beside the repo's own records
            return 0, "usage skipped (rehearsal)"
        if key == "dispatch claim":           # no git remote in a rehearsal
            return 0, "claimed (rehearsal)"
        if key == "snapshot write":
            return 0, "snapshots skipped (offline rehearsal)"
        return real(module, argv)
    return run


def _hook_check(root: Path, message: str, day: date = DAY) -> str | None:
    spec = importlib.util.spec_from_file_location("seat_policy_pm", REPO / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    sp.ALERTS_DIR = root / "alerts"
    sp.alert_today = lambda: day.isoformat()
    try:
        sp.check_push({"status": "proactive", "message": message})
    except sp.Deny as e:
        return f"push hook would deny: {e}"
    return None


def run_one(sc: Scenario) -> dict:
    from bb import dispatchnext as dn
    root = _stage()
    old_root, old_cwd = config.ROOT, os.getcwd()
    real_run, real_commit = dn._run, dn._commit
    counts = {"grace": 0}
    real_alert_commit = None
    problems: list[str] = []
    seen: list[dict] = []
    try:
        config.ROOT = root
        os.chdir(root)
        _taps(root, sc)
        dn._run = _fake_run(real_run, sc, counts)
        if sc.commit_fails:
            def commit(st, message, paths):
                return 1 if "ops/runs" in paths and "ledger/" in paths else 0
            dn._commit = commit
            from bb import alert
            real_alert_commit = alert._commit
            alert._commit = lambda *a, **k: True       # alert records "reach" main
            no_commit = False
        else:
            no_commit = True
        kw: dict = {}
        for _ in range(25):
            ins = dn.next_instruction("afternoon", sc.run, now=sc.now, no_commit=no_commit, **kw)
            seen.append(ins)
            kw = {}
            if ins["do"] == "done":
                break
            if ins["do"] == "list_taps":
                kw["taps"] = "failed" if "taps" in sc.session_fails else "listed"
            elif ins["do"] == "write_cards":
                kw["cards_result"] = "failed" if ins["batch"] in sc.session_fails else "written"
            elif ins["do"] == "push":
                err = _hook_check(root, ins["message"], sc.day)
                if err:
                    problems.append(err)
                kw["pushed"] = "failed" if "push" in sc.session_fails else "sent"
        else:
            problems.append("no done after 25 instructions")
        st = dn.load(sc.run, "afternoon")
        outcome = ("failed:" + str(st["reason"])) if st["status"] == "failed" else \
            ("partial" if st["partial"] else "ok") + ("+push" if st["push"] == "sent" else "")
        if outcome != sc.expect:
            problems.append(f"ended {outcome}, expected {sc.expect}")
        for chk in sc.checks:
            p = chk(st, seen, root)
            if p:
                problems.append(f"{chk.__name__}: {p}")
        closing = seen[-1].get("closing", "") if seen else ""
    except Exception as e:  # noqa: BLE001 - a crash is a failed scenario, reported
        problems.append(f"crashed: {type(e).__name__}: {e}")
        outcome, closing = "crashed", ""
    finally:
        dn._run, dn._commit = real_run, real_commit
        if sc.commit_fails:
            from bb import alert
            alert._commit = real_alert_commit
        config.ROOT = old_root
        os.chdir(old_cwd)
        if CAPTURE is not None:
            CAPTURE(sc.id, root)
        shutil.rmtree(root, ignore_errors=True)
    return {"id": sc.id, "pass": not problems, "outcome": outcome, "problems": problems, "closing": closing}


SCENARIOS = [
    Scenario("quiet-night", "No shift tonight: cards and ledger, no push", "ok",
             checks=[no_push, final_card_last, ledger_has_prediction]),
    Scenario("shift-night", "Night shift tonight: outlook push after the cards", "ok+push",
             shift_tonight=True, checks=[one_push("outlook"), cards_before_push, final_card_last]),
    Scenario("grace-retry", "The IEM fetch fails once: the second try carries the run", "ok+push",
             shift_tonight=True, grace_fails=1, checks=[one_push("outlook")]),
    Scenario("grace-down", "The fetch fails twice (night 5, 6 Dec): one failure push, red footer",
             "failed:grace_failed", grace_fails=2, checks=[one_push("failure"), footer_failed, final_card_last]),
    Scenario("taps-down", "The app's taps can't be read: cards still go up, failure push",
             "failed:taps_failed", session_fails=("taps",), checks=[one_push("failure"), footer_failed]),
    Scenario("cards-down", "The night cards can't be written: no outlook push, failure push",
             "failed:cards_failed", shift_tonight=True, session_fails=("out/cards_batch.json",),
             checks=[one_push("failure"), footer_failed]),
    Scenario("records-down", "The records commit fails after the push: red footer, no second push",
             "failed:records_failed", shift_tonight=True, commit_fails=True,
             checks=[one_push("outlook"), footer_failed, final_card_last]),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.dispatch rehearse")
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args(argv)
    results = [run_one(sc) for sc in SCENARIOS if not a.only or sc.id in a.only]
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<14} {r['outcome']:<22} {'; '.join(r['problems'])}")
    print(json.dumps({"passed": sum(r["pass"] for r in results), "total": len(results), "results": results},
                     indent=1))
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
