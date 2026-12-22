"""`python -m bb.ladder rehearse`: a whole evening ladder replayed offline (level 4.1 segment 7;
Implementation Plan 4.1 done-when "a replayed past night produces the right pushes at the right
times"; reliability addendum B5 and section 3: "a replayed night with a fetch failing mid-ladder").

A scenario passes when its pushes are exactly the expected (slot, kind) pairs, every push's number
equals that slot's card, every push passes the run-role push hook, and its own checks hold.

    python -m bb.ladder rehearse [--only ID ...] [--table]
"""

from __future__ import annotations

import argparse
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
NIGHT = date(2026, 1, 23)
_MODELS = None
_INP = None


@dataclass
class Scenario:
    id: str
    what: str
    expect: list[tuple[str, str]]                   # [(slot HHMM, "flip"|"soon"|"failure")]
    script: list[float | None] | None = None        # raw p per slot (None = gap); None = golden replay
    outlook_pct: int = 43
    outlook_raw: float | None = None                # the afternoon's raw number (default outlook_pct/100)
    outlook_pushed: bool = True
    fail_fetch_at: tuple[str, ...] = ()             # slots whose fetch raises
    grace_from: str | None = None                   # slot HHMM from which app state shows a grace tap
    shift: bool = True
    rehearsal: bool = False                         # level 4.2: the night is a dry-run evening (config `rehearsal`)
    flat_cdf: bool = True
    # F1 (step 1): WeatherNext runs the golden replay had ("12z", "18z"; empty = none, the original
    # rehearsal) and sources it lacked ("ecmwf")
    wn3: tuple[str, ...] = ()
    drop: tuple[str, ...] = ()
    checks: list[Callable[[list[dict], Path], str | None]] = field(default_factory=list)


def _inputs():
    global _INP, _MODELS
    if _MODELS is None:
        from bb import btecall, refresh
        _INP = btecall.Inputs()
        _MODELS = refresh.Models(inp=_INP)
    return _INP, _MODELS


def _wn3(sc: Scenario, d: str, hhmm: str) -> dict:
    """The WeatherNext records a refresh at `hhmm` would have had (the archive's ok records)."""
    out: dict = {"wn3": {}}
    if "12z" in sc.wn3:
        from bb import btwn3
        st = btwn3.load_station(None)
        out["wn3"] = {d: st[d]} if d in st else {}
    hm = hhmm.replace(":", "")
    if "18z" in sc.wn3 and (hm >= "2134" or hm < "1200"):      # live fetch reads the 18Z run from 21:34 on
        from bb import btwn3_18z
        st = btwn3_18z.load_18z(None)
        out["wn3_18z"] = {d: st[d]} if d in st else {}
    return out


def _stage() -> Path:
    root = Path(tempfile.mkdtemp(prefix="bb-rehearse-ladder-"))
    for name in ("config", "data", "bb", "app", "schemas", "knowledge"):
        if (REPO / name).exists():
            (root / name).symlink_to(REPO / name)
    (root / "ops").mkdir()
    for name in ("hooks", "policy", "run-steps"):
        (root / "ops" / name).symlink_to(REPO / "ops" / name)
    (root / "out").mkdir()
    return root


def _seed(root: Path, sc: Scenario) -> None:
    led = root / "ledger" / f"{NIGHT:%Y/%m/%d}"
    led.mkdir(parents=True)
    paths = {"cold": sc.outlook_pct / 100, "ice": 0.0, "snow": 0.0, "nws": 0.0, "other": 0.0}
    (led / "a20260123T212240Z.jsonl").write_text(json.dumps(
        {"event": "kville_grace_a", "lead": 1, "night": NIGHT.isoformat(), "status": "ok",
         "p_displayed": sc.outlook_pct, "p_raw": sc.outlook_raw if sc.outlook_raw is not None else sc.outlook_pct / 100,
         "paths": paths}) + "\n")
    if sc.outlook_pushed:
        (root / "alerts").mkdir()
        (root / "alerts" / "kv-outlook-20260123.json").write_text(json.dumps(
            {"alert_id": "kv-outlook-20260123", "kind": "kville_outlook", "family": "kville",
             "night": NIGHT.isoformat(), "numbers": [sc.outlook_pct], "status": "sent",
             "local_date": NIGHT.isoformat(), "sending_utc": "2026-01-23T21:25:00Z"}))


def _hook(root: Path, message: str, local_date: str) -> str | None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("seat_policy_ladder", REPO / "ops" / "hooks" / "seat_policy.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    sp.ALERTS_DIR = root / "alerts"
    sp.alert_today = lambda: local_date
    try:
        sp.check_push({"status": "proactive", "message": message})
    except sp.Deny as e:
        return f"push hook would deny: {e}"
    return None


def run_one(sc: Scenario) -> dict:
    from bb import dispatchnext as dn, ladder, laddernext as ln, refresh
    root = _stage()
    saved = (config.ROOT, os.getcwd(), dn._run, ln.FETCH, ln.OBS, ln.MODELS, ladder.load_cdf, refresh.compute,
             ladder.settings)
    problems, table, pushes, messages = [], [], [], []
    try:
        config.ROOT = root
        os.chdir(root)
        _seed(root, sc)
        base = saved[-1]()
        window = {"from": NIGHT.isoformat(), "until": NIGHT.isoformat(),
                  "push_label": (base.get("rehearsal") or {}).get("push_label", "Dry run.")} if sc.rehearsal else None
        ladder.settings = lambda base=base, window=window: {**base, "rehearsal": window}
        slots = ladder.slots(NIGHT)
        hh = [t.strftime("%H%M") for _, t in slots]
        if sc.flat_cdf:
            ladder.load_cdf = lambda cfg=None: [(0.0, 0.0), (24.0, 0.0)]
        if sc.script is None:
            inp, models = _inputs()
            d = NIGHT.isoformat()
            low = inp.raw.obs.get(d)
            ln.MODELS = models

            def fetch(night, now, hhmm, obs_k):
                if hhmm.replace(":", "") in sc.fail_fetch_at:
                    raise ConnectionResetError("nomads.ncep.noaa.gov reset the connection (recorded failure)")
                # the backtest's stored rows for the night, as scored: NBM core per issuance, qmd and the
                # ensembles shared by both issuances (btfit.table)
                return {"issued": d, "nbm": [r for r in inp.raw.nbm if r["night"] == d],
                        "ens": [r for r in inp.raw.ens if r["night"] == d
                                and r["source"] in {"gefs", "ecmwf"} - set(sc.drop)],
                        "obs": {d: obs_k} if obs_k is not None else {}, **_wn3(sc, d, hhmm)}
            ln.FETCH = fetch
            ln.OBS = lambda night, now: ([{"valid_utc": "2026-01-24T02:00:00Z", "t2m_k": low}] if low else [])
        else:
            seq = dict(zip(hh, sc.script))
            ln.MODELS, ln.OBS = object(), (lambda night, now: [])

            def fetch(night, now, hhmm, obs_k):
                if hhmm.replace(":", "") in sc.fail_fetch_at:
                    raise ConnectionResetError("recorded failure")
                return {"slot": hhmm.replace(":", "")}
            ln.FETCH = fetch

            def compute(raw, models, night, now, afternoon):
                p = seq[raw["slot"]]
                if p is None:
                    return refresh.Result(night.isoformat(), "16:22", None, None, None, partial=["temperature guidance missing"])
                return refresh.Result(night.isoformat(), refresh.model_issuance(night, now), "S", p, p, {"cold": p})
            refresh.compute = compute
        for (sid, t), h in zip(slots, hh):
            graced = sc.grace_from is not None and hh.index(h) >= hh.index(sc.grace_from)

            def appstate(module, argv, graced=graced):
                out = argv[argv.index("--out") + 1]
                Path(out).write_text(json.dumps({
                    "shifts": {NIGHT.isoformat(): "night"} if sc.shift else {}, "pushes_paused": False,
                    "grace_nights": [NIGHT.isoformat()] if graced else []}))
                return 0, "ok"
            dn._run = appstate
            now = t.astimezone(timezone.utc) + timedelta(seconds=40)
            run = "a" + now.strftime("%Y%m%dT%H%M%SZ")
            kw: dict = {}
            card_pct, card = None, {}
            for _ in range(12):
                ins = ln.next_instruction(run, now=now, no_commit=True, **kw)
                kw = {}
                if ins["do"] == "done":
                    break
                if ins["do"] == "list_taps":
                    kw["taps"] = "listed"
                elif ins["do"] == "write_cards":
                    c = json.loads((root / ins["batch"]).read_text())["writes"][0]["data"]["payload"]
                    card_pct, card = c.get("pct"), c
                    kw["cards_result"] = "written"
                elif ins["do"] == "push":
                    st = ln.load(run)
                    kind = "failure" if st["status"] == "failed" else st["decision"]["kind"]
                    pushes.append((h, kind))
                    local = t.date().isoformat()
                    err = _hook(root, ins["message"], local)
                    if err:
                        problems.append(f"{h}: {err}")
                    if kind != "failure" and f"{card_pct}%" not in ins["message"]:
                        problems.append(f"{h}: push number differs from the card ({card_pct}%)")
                    kw["pushed"] = "sent"
                    messages.append((h, ins["message"]))
            st = ln.load(run)
            dec = st.get("decision") or {}
            table.append({"slot": h, "status": st["status"], "issuance": (st.get("refresh") or {}).get("issuance"),
                          "p_raw": (st.get("refresh") or {}).get("p_raw"), "shown": dec.get("pct"),
                          "ref": dec.get("ref_pct"), "reason": dec.get("reason") or st.get("reason") or
                          (st["notes"][-1] if st["notes"] else ""), "push": st["push"], "fail_push": st["fail_push"],
                          "why": st["notes"][-1][:160] if st["status"] == "failed" and st["notes"] else "",
                          "reminder": card.get("reminder"), "rehearsal_line": card.get("rehearsal"),
                          "card_pct": card.get("pct"), "word": card.get("word"),
                          "messages": [m for hh_, m in messages if hh_ == h]})
        if pushes != sc.expect:
            problems.append(f"pushes {pushes}, expected {sc.expect}")
        for chk in sc.checks:
            p = chk(table, root)
            if p:
                problems.append(f"{chk.__name__}: {p}")
    except Exception as e:  # noqa: BLE001
        import traceback
        problems.append(f"crashed: {type(e).__name__}: {e} {traceback.format_exc(limit=3)[-300:]}")
    finally:
        (config.ROOT, cwd, dn._run, ln.FETCH, ln.OBS, ln.MODELS, ladder.load_cdf, refresh.compute,
         ladder.settings) = saved
        os.chdir(cwd)
        if CAPTURE is not None:
            CAPTURE(sc.id, root)
        shutil.rmtree(root, ignore_errors=True)
    return {"id": sc.id, "pass": not problems, "pushes": pushes, "problems": problems, "table": table}


# ---- checks ---------------------------------------------------------------------------------------

def late_model_from_2134(table, root):
    bad = [r["slot"] for r in table if r["status"] == "ok" and r["issuance"] !=
           ("21:34" if r["slot"] in ("2134", "2234", "2334", "0134", "0034") else "16:22")]
    return f"wrong model issuance at {bad}" if bad else None


def falls_through_the_evening(table, root):
    shown = [r["shown"] for r in table if r["shown"] is not None]
    return None if shown and shown[-1] < shown[0] else f"shown odds did not fall: {shown}"


def recovers_after_failure(table, root):
    after = [r for r in table if r["status"] == "ok"]
    return None if after else "no slot recovered after the failure"


def quiet_after_grace(table, root):
    late = [r for r in table if r["slot"] in ("2234", "2334", "0134")]
    return None if all(r["status"] == "skipped" for r in late) else "ladder kept running after the grace tap"


def dry_run_cards(table, root):
    """Level 4.2"""
    bad = [r["slot"] for r in table if r["status"] != "ok" or not r["rehearsal_line"]]
    if bad:
        return f"slots not run as a dry-run evening: {bad}"
    for r in table:
        if r["reminder"] is not None:
            return f"{r['slot']}: reminder {r['reminder']!r}"
    return None


def shown_like_kville_card(table, root):
    """"""
    from bb import kvtext, readings
    n = kvtext.learning_nights(readings.read_all(root / readings.ROOT))
    for r in table:
        if r["status"] != "ok":
            continue
        want = kvtext.shown(r["shown"], n)
        if (r["card_pct"], r["word"]) != want:
            return f"{r['slot']}: card {r['card_pct']}% {r['word']!r}, K-ville card way {want}"
    return None


def pushes_labelled(table, root):
    msgs = [m for r in table for m in r["messages"]]
    bad = [m for m in msgs if "FORECAST: Dry run." not in m]
    recs = [json.loads(p.read_text()) for p in (root / "alerts").glob("kv-ladder-*.json")]
    if bad:
        return f"unlabelled: {bad}"
    if not recs or not all(r.get("rehearsal") is True for r in recs):
        return "push records not marked rehearsal"
    return None


# Pinned from the segment 7 replay (JC-103): raw odds rise 43% -> 54% with the 9:45 pm model, but
# with nothing announced the shown odds fall 26 -> 20 -> 21 -> 11 -> 4 -> 4%: no line crossed with
# 10 points against the outlook conditioned to the same time, so no ladder push.
GOLDEN_EXPECT: list[tuple[str, str]] = []

SCENARIOS = [
    Scenario("golden-night", "23 Jan 2026 through the real refresh path (43% outlook, pre-storm)",
             expect=GOLDEN_EXPECT, script=None, flat_cdf=False, outlook_raw=0.4337,
             checks=[late_model_from_2134, falls_through_the_evening]),
    Scenario("flip-night", "Scripted: rising fast at 8:07 (warned), crosses at 9:34 (not re-pushed), collapses before the shift",
             expect=[("2034", "soon"), ("0134", "flip")], outlook_pct=15,
             script=[0.18, 0.25, 0.36, 0.40, 0.33, 0.10]),
    Scenario("soon", "Scripted: rising fast, a crossing within the hour at 8:07 pm",
             expect=[("2034", "soon")], outlook_pct=15, script=[0.18, 0.27, 0.33, 0.34, 0.35, 0.35]),
    Scenario("fetch-fails-mid-ladder", "The 8:07 pm fetch fails: failed card, one failure push, 9:34 pm recovers",
             expect=[("2034", "failure"), ("2134", "flip")], outlook_pct=15,
             script=[0.18, 0.25, 0.36, 0.40, 0.33, 0.30], fail_fetch_at=("2034",), checks=[recovers_after_failure]),
    Scenario("two-failures", "Two fetches fail: only the first sends a failure push",
             expect=[("1934", "failure")], outlook_pct=15, script=[0.18] * 6, fail_fetch_at=("1934", "2134")),
    Scenario("grace-tap", "Grace tapped at 10 pm: the ladder stops", expect=[("2034", "soon")], outlook_pct=15,
             script=[0.18, 0.25, 0.36, 0.80, 0.80, 0.80], grace_from="2234", checks=[quiet_after_grace]),
    Scenario("cap", "Outlook plus two flips: the third flip is held by the cap",
             expect=[("2034", "flip"), ("2134", "flip")], outlook_pct=15,
             script=[0.18, 0.40, 0.75, 0.75, 0.20, 0.20]),
    Scenario("off-shift", "Not a night-shift night: no slot claims or pushes", expect=[],
             outlook_pushed=False, shift=False, script=[0.9] * 6),
    Scenario("collapse-to-zero", "Scripted: 40% falls to near zero at 7:34; the card and the flip push show the "
             "same number (0% since 15 Dec, JC-F8) and the learning-period word", expect=[("1934", "flip")], outlook_pct=40,
             script=[0.002] * 6, checks=[shown_like_kville_card]),
    # level 4.2 (B9): the dry-run evening on the real path and on the flip script
    Scenario("dry-run-golden", "The golden night as a dry-run evening (no shift tapped): every slot runs, "
             "cards say dry run (no reading reminders), still no push", expect=GOLDEN_EXPECT, script=None, flat_cdf=False,
             outlook_raw=0.4337, shift=False, rehearsal=True, checks=[late_model_from_2134, dry_run_cards]),
    Scenario("dry-run-flips", "The flip script as a dry-run evening: same pushes at the same times, labelled",
             expect=[("2034", "soon"), ("0134", "flip")], outlook_pct=15, shift=False, rehearsal=True,
             script=[0.18, 0.25, 0.36, 0.40, 0.33, 0.10], checks=[pushes_labelled]),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.ladder rehearse")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--table", action="store_true", help="print each slot's numbers")
    a = ap.parse_args(argv)
    results = [run_one(sc) for sc in SCENARIOS if not a.only or sc.id in a.only]
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<24} pushes {r['pushes']}  {'; '.join(r['problems'])}")
        if a.table:
            for row in r["table"]:
                print("     ", json.dumps(row))
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
