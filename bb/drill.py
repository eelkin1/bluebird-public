"""    python -m bb.drill [--only ID ...] [--list] [--out FILE]
    python -m bb.drill live-host                       # the live drill (ops/run-steps/drill-live.md)
    python -m bb.drill live-card --run RUN --versions FILE
    python -m bb.drill live-push --run RUN
    python -m bb.drill live-record --run RUN --card ok|failed --conflict refused|accepted
                                   --hook denied|allowed --push sent|failed

Drills 1-7 (segment 5): host-blocked, broken-config, records-blocked, push-blocked, killed-midway,
card-conflict, wn3-late. Drills 8-12 (segment 6): wn3-purged, 18z-late, rehearsal-writes-repo,
standing-watch-fails, boston-source-missing. Exit 0 when every drill passes. Results: one JSON summary on stdout, and
with --out a committed record (ops/runs/drills/<run>.json by the live drill's run step).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
MAIN = "origin/main"
WRITTEN = ("ops/runs", "alerts", "watch", "ledger", "plans", "ops/smoke", "out", "data/kville/readings",
           "data/kville/readings_context", "data/snapshots", "cases")


# ---- what "main" holds after the drill: the scratch root's written files ---------------------------

class DirRefs:
    """origin/main = the files the drilled run wrote in the scratch root, plus the repo's run steps;
    other refs (wn3-cache, the heartbeat branch) from a dict."""

    def __init__(self, root: Path, extra: dict[str, dict[str, str | bytes]] | None = None,
                 hide: tuple[str, ...] = ()):
        self.root, self.extra, self.hide = root, extra or {}, hide

    def files(self, ref: str) -> list[str]:
        if ref != MAIN:
            return sorted(self.extra.get(ref, {}))
        out = [f"ops/run-steps/{p.name}" for p in (REPO / "ops" / "run-steps").glob("*.md")]
        for top in WRITTEN:
            d = self.root / top
            if d.is_dir() and not d.is_symlink():
                out += [str(p.relative_to(self.root)) for p in d.rglob("*") if p.is_file()]
        return sorted(p for p in set(out) if not p.startswith("out/") and not any(p.startswith(h) for h in self.hide))

    def read(self, ref: str, path: str):
        if ref != MAIN:
            v = self.extra.get(ref, {}).get(path)
            return v.decode("latin-1") if isinstance(v, bytes) else v
        if any(path.startswith(h) for h in self.hide):
            return None
        p = (REPO if path.startswith("ops/run-steps/") else self.root) / path
        return p.read_text() if p.is_file() else None

    def read_bytes(self, ref: str, path: str):
        v = self.extra.get(ref, {}).get(path) if ref != MAIN else None
        return v.encode("latin-1") if isinstance(v, str) else v


def wn3_cycles(day: datetime, skip: tuple[int, ...] = ()) -> dict[str, dict[str, str]]:
    """A wn3-cache holding the day's cycles (and the day before), less the skipped hours."""
    out = {}
    for d in (day - timedelta(days=1), day):
        for h in (0, 6, 12, 18):
            if d.date() == day.date() and h in skip:
                continue
            out[f"{d:%Y%m%d}T{h:02d}Z/x.npz"] = ""
    return {"origin/wn3-cache": out}


# ---- one drill ---------------------------------------------------------------------------------------

@dataclass
class Drill:
    id: str
    what: str
    fn: Callable[[Path], dict]         # returns {"visible": [...], "problems": [...], ...}
    part: int = 1


class Scratch:
    """A scratch root (the afternoon rehearsal's layout), config.ROOT pointed at it, cwd inside it,
    and the expected-runs window opened to the drill's recorded date. Restores everything on exit."""

    def __init__(self, copy_config: bool = False):
        self.copy_config = copy_config

    def __enter__(self) -> Path:
        from bb import rehearse_afternoon as ra, triage
        self.root = ra._stage()
        for p in list((self.root / "data").rglob("*")):   # copies, not links: a drill can't write data/ (S10)
            if p.is_symlink():
                target = p.resolve()
                p.unlink()
                (shutil.copytree if target.is_dir() else shutil.copy2)(target, p, **({"symlinks": True} if target.is_dir() else {}))
        if self.copy_config:
            (self.root / "config").unlink()
            shutil.copytree(REPO / "config", self.root / "config")
            self.old_cfgdir = config.CONFIG
            config.CONFIG = self.root / "config"
        self.old_root, self.old_cwd = config.ROOT, os.getcwd()
        config.ROOT = self.root
        os.chdir(self.root)
        self.old_settings = triage.settings
        base = triage.settings()
        triage.settings = lambda: {**base, "start_date": "2026-01-01"}
        config.load.cache_clear()
        return self.root

    def __exit__(self, *exc):
        from bb import triage
        triage.settings = self.old_settings
        config.ROOT = self.old_root
        if self.copy_config:
            config.CONFIG = self.old_cfgdir
        config.load.cache_clear()
        os.chdir(self.old_cwd)
        shutil.rmtree(self.root, ignore_errors=True)
        return False


def afternoon(root: Path, *, run: str | None = None, now: datetime | None = None, grace_error: str | None = None,
              grace_fails: int = 0, session_fails: tuple[str, ...] = (), shift_tonight: bool = True,
              commit_fails: bool = False, stop_after: str | None = None, claimed_by: str | None = None) -> dict:
    """Play the 4:22 pm run through bb.dispatch next in the scratch root. Returns the driver state and
    the instructions seen. `stop_after` kills the run after that instruction (no more calls)."""
    from bb import alert, dispatchnext as dn, rehearse_afternoon as ra
    run = run or ra.RUN
    now = now or ra.NOW
    sc = ra.Scenario("drill", "", "", shift_tonight=shift_tonight, grace_fails=grace_fails,
                     session_fails=session_fails, commit_fails=commit_fails)
    ra._taps(root, sc)
    counts = {"grace": 0}
    fake = ra._fake_run(dn._run, sc, counts)

    def run_mod(module, argv):
        key = f"{module} {argv[0]}" if argv and not argv[0].startswith("-") else module
        if key == "gracerun" and grace_error and counts["grace"] < grace_fails:
            counts["grace"] += 1
            return 1, grace_error
        if key == "dispatch claim" and claimed_by:
            return 10, f"slot already claimed by {claimed_by}"
        return fake(module, argv)

    real_run, real_commit, real_alert_commit = dn._run, dn._commit, alert._commit
    seen: list[dict] = []
    try:
        dn._run = run_mod
        no_commit = True
        if commit_fails or claimed_by:
            no_commit = False
            dn._commit = (lambda st, message, paths: 1 if "ops/runs" in paths and "ledger/" in paths else 0) \
                if commit_fails else (lambda st, message, paths: 0)
            alert._commit = lambda *a, **k: True
        kw: dict = {}
        for _ in range(25):
            ins = dn.next_instruction("afternoon", run, now=now, no_commit=no_commit, **kw)
            seen.append(ins)
            if stop_after and ins["do"] == stop_after:
                dn.save(dn.load(run, "afternoon"))
                break
            kw = {}
            if ins["do"] == "done":
                break
            if ins["do"] == "list_taps":
                kw["taps"] = "failed" if "taps" in session_fails else "listed"
            elif ins["do"] == "write_cards":
                kw["cards_result"] = "failed" if ins["batch"] in session_fails else "written"
            elif ins["do"] == "push":
                kw["pushed"] = "failed" if "push" in session_fails else "sent"
    finally:
        dn._run, dn._commit, alert._commit = real_run, real_commit, real_alert_commit
    return {"state": dn.load(run, "afternoon"), "seen": seen}


def watchdog_hour(root: Path, refs, now: datetime, run: str, play_follow: Callable | None = None,
                  mode: str = "on") -> list[dict]:
    """Play one hourly watchdog run to `done`; `play_follow` plays a takeover and returns done|failed."""
    from bb import watchdog, watchpush
    real_mode = watchpush.mode_of
    watchpush.mode_of = lambda kind, cfg=None, now=None: mode
    seen, kw = [], {}
    try:
        for _ in range(12):
            ins = watchdog.next_instruction(run, now=now, no_commit=True, refs=refs, **kw)
            seen.append(ins)
            kw = {}
            if ins["do"] == "done":
                break
            if ins["do"] == "follow":
                kw["took_over"] = play_follow(ins) if play_follow else "failed"
            elif ins["do"] == "list_taps":
                kw["taps"] = "failed"
            elif ins["do"] == "write_cards":
                kw["cards_result"] = "written"
            elif ins["do"] == "push":
                kw["pushed"] = "sent"
    finally:
        watchpush.mode_of = real_mode
    return seen


def _cards_in(root: Path, seen: list[dict]) -> list[dict]:
    out = []
    for i in seen:
        if i["do"] == "write_cards":
            p = root / i["batch"]
            if p.is_file():
                out += [w["data"] for w in json.loads(p.read_text())["writes"]]
    return out


def _pushes(seen: list[dict]) -> list[str]:
    return [i["message"] for i in seen if i["do"] == "push"]


def _doctor(root: Path, refs, now: datetime, runbook: str, title_has: str = "") -> tuple[list[str], list[str]]:
    from bb import doctor
    faults = [f for f in doctor.run(now, refs, root, days=0) if f.title != doctor.LOCK_TITLE]
    hit = [f for f in faults if f.runbook == runbook and title_has in f.title]
    if hit:
        return [f"/doctor {hit[0].severity}: {hit[0].title} ({runbook})"], []
    return [], [f"/doctor didn't name {runbook} {title_has!r}: {[(f.runbook, f.title) for f in faults][:4]}"]


AFTER = timedelta(minutes=65)
WD_RUN = "w20260123T222700Z"


# ---- drills 1-6 ----------------------------------------------------------------------------------------

def d_host_blocked(root: Path) -> dict:
    """A weather host taken off the allowlist: every fetch refused by the proxy."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    r = afternoon(root, grace_fails=2, grace_error="HTTPError 403: Forbidden (Host not in allowlist)")
    st = r["state"]
    if st["status"] == "failed" and st["reason"] == "grace_failed":
        vis.append("afternoon run: failed (grace_failed), named in its closing line")
    else:
        prob.append(f"afternoon ended {st['status']}/{st['reason']}")
    p = _pushes(r["seen"])
    if len(p) == 1 and "didn't finish" in p[0]:
        vis.append(f"push: {p[0]}")
    else:
        prob.append(f"failure pushes: {p}")
    foot = [c for c in _cards_in(root, r["seen"]) if c["card_id"] == "now/heartbeat/pushed"]
    if foot and foot[-1]["payload"]["status"] == "failed":
        vis.append("footer card: red (failed)")
    else:
        prob.append("no red footer card")
    refs = DirRefs(root, wn3_cycles(ra.NOW))
    wd = watchdog_hour(root, refs, ra.NOW + AFTER, WD_RUN)
    wc = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/afternoon-2026-01-23"]
    if wc and "failed" in wc[0]["payload"]["title"] and not _pushes(wd):
        vis.append(f"watchdog card: {wc[0]['payload']['title']} (no second push)")
    else:
        prob.append(f"watchdog: cards {[c['card_id'] for c in _cards_in(root, wd)]}, pushes {_pushes(wd)}")
    v, pr = _doctor(root, refs, ra.NOW + AFTER, "R2", "K-ville run failed")
    return {"visible": vis + v, "problems": prob + pr}


def d_broken_config(root: Path) -> dict:
    """A config file that doesn't parse (config/alerts.yaml), found by the next watchdog hour."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    (root / "config" / "alerts.yaml").write_text((REPO / "config" / "alerts.yaml").read_text() + "\n  : [unclosed\n")
    config.load.cache_clear()
    refs = DirRefs(root, wn3_cycles(ra.NOW))       # the 4:22 run crashed before it claimed: nothing on main
    wd = watchdog_hour(root, refs, ra.NOW + AFTER, WD_RUN)
    wc = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/afternoon-2026-01-23"]
    if wc:
        vis.append(f"watchdog card: {wc[0]['payload']['title']}")
    else:
        prob.append("the watchdog wrote no card with a broken alerts.yaml")
    closing = wd[-1].get("closing", "") if wd else ""
    if "push check failed" in closing:
        vis.append("watchdog closing names the failed push check")
    else:
        prob.append(f"watchdog closing doesn't name the push check: {closing[:160]}")
    v, pr = _doctor(root, refs, ra.NOW + AFTER, "R9", "alerts.yaml")
    return {"visible": vis + v, "problems": prob + pr}


def d_records_blocked(root: Path) -> dict:
    """git push refused for the run's records (main moved, or a protected path): bb commit fails."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    r = afternoon(root, commit_fails=True)
    st = r["state"]
    if st["status"] == "failed" and st["reason"] == "records_failed":
        vis.append("afternoon run: failed (records_failed), red footer")
    else:
        prob.append(f"afternoon ended {st['status']}/{st['reason']}")
    # main has only what reached it: the claim-time state, not the final records
    refs = DirRefs(root, wn3_cycles(ra.NOW), hide=("ops/runs/dispatch/",))
    wd = watchdog_hour(root, refs, ra.NOW + AFTER, WD_RUN)
    wc = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/afternoon-2026-01-23"]
    if wc:
        vis.append(f"watchdog card: {wc[0]['payload']['title']}")
    else:
        prob.append("no watchdog card for a run whose records never reached main")
    return {"visible": vis, "problems": prob}


def d_push_blocked(root: Path) -> dict:
    """The push itself refused (PushNotification fails): the alert is recorded as failed and /doctor says so."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    r = afternoon(root, session_fails=("push",))
    recs = [json.loads(p.read_text()) for p in (root / "alerts").glob("*.json")]
    failed = [x for x in recs if x.get("status") == "failed"]
    if failed:
        vis.append(f"alert record {failed[0]['alert_id']}: failed")
    else:
        prob.append(f"alert statuses {[x.get('status') for x in recs]}")
    if "push" in (r["seen"][-1].get("closing") or "") or failed:
        vis.append("closing line: " + (r["seen"][-1].get("closing") or "")[:120])
    refs = DirRefs(root, wn3_cycles(ra.NOW))
    v, pr = _doctor(root, refs, ra.NOW + AFTER, "R3", "push")
    return {"visible": vis + v, "problems": prob + pr}


def d_killed_midway(root: Path) -> dict:
    """The run killed half-way (after its claim and the taps read). The watchdog takes the slot over."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    afternoon(root, stop_after="list_taps")
    marker = root / "ops/runs/slots/da-20260123.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"slot_id": "da-20260123", "run_id": ra.RUN, "claimed_utc": cards.utc_text(ra.NOW)}))
    refs = DirRefs(root, wn3_cycles(ra.NOW))
    late = ra.NOW + AFTER
    took = {}

    def follow(ins):
        took["file"] = ins["file"]
        rr = afternoon(root, run="a20260123T222800Z", now=late, claimed_by=ra.RUN)
        took["state"] = rr["state"]
        took["pushes"] = _pushes(rr["seen"])
        return "done" if rr["seen"] and rr["seen"][-1]["do"] == "done" else "failed"

    wd = watchdog_hour(root, refs, late, WD_RUN, play_follow=follow)
    if took.get("file") == "ops/run-steps/dispatch-afternoon.md":
        vis.append("watchdog took over the stuck 4:22 pm slot through its run step")
    else:
        prob.append(f"no takeover: {[i['do'] for i in wd]}")
    s = took.get("state") or {}
    if s.get("took_over") and s.get("status") == "ok":
        vis.append(f"late run finished ok ({s['took_over'][:60]}...)")
    else:
        prob.append(f"late run: {s.get('status')} {s.get('notes', [])[-1:]}")
    p = _pushes(wd)
    if len(p) == 1 and "ran it late at 5:27 pm" in p[0]:
        vis.append(f"watchdog push: {p[0]}")
    else:
        prob.append(f"watchdog pushes: {p}")
    return {"visible": vis, "problems": prob}


def _stall(root: Path, run: str, now: datetime) -> None:
    """The 4:22 pm run claims its slot and reads the taps, then stops (killed, or still going)."""
    afternoon(root, run=run, now=now, stop_after="list_taps")
    marker = root / "ops/runs/slots/da-20260123.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"slot_id": "da-20260123", "run_id": run, "claimed_utc": cards.utc_text(now)}))


def d_takeover_fails(root: Path) -> dict:
    """The 4:22 pm run dies half-way and the watchdog's late run fails too (a 403)."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    _stall(root, ra.RUN, ra.NOW)
    refs = DirRefs(root, wn3_cycles(ra.NOW))
    late = ra.NOW + AFTER
    took = {}

    def follow(ins):
        rr = afternoon(root, run="a20260123T222800Z", now=late, claimed_by=ra.RUN,
                       grace_fails=2, grace_error="HTTPError 403: Forbidden (Host not in allowlist)")
        took["state"], took["pushes"] = rr["state"], _pushes(rr["seen"])
        return "done" if rr["seen"] and rr["seen"][-1]["do"] == "done" else "failed"

    wd = watchdog_hour(root, refs, late, WD_RUN, play_follow=follow)
    s = took.get("state") or {}
    if s.get("status") == "failed" and len(took.get("pushes", [])) == 1:
        vis.append(f"late run failed ({s.get('reason')}) and pushed its own failure: {took['pushes'][0]}")
    else:
        prob.append(f"late run: {s.get('status')}/{s.get('reason')}, pushes {took.get('pushes')}")
    wc = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/afternoon-2026-01-23"]
    if wc and "failed too" in wc[0]["payload"]["why"]:
        vis.append(f"watchdog card: {wc[0]['payload']['why']}")
    else:
        prob.append(f"watchdog card says: {[c['payload'].get('why') for c in wc]}")
    if not _pushes(wd):
        vis.append("no second push from the watchdog")
    else:
        prob.append(f"watchdog pushed over the late run's failure: {_pushes(wd)}")
    return {"visible": vis, "problems": prob}


def d_still_running(root: Path) -> dict:
    """"""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    late = ra.NOW + AFTER
    started = late - timedelta(minutes=8)
    run = "a" + started.strftime("%Y%m%dT%H%M%SZ")
    _stall(root, run, started)
    refs = DirRefs(root, wn3_cycles(ra.NOW))
    wd = watchdog_hour(root, refs, late, WD_RUN)
    mine = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/afternoon-2026-01-23"]
    if not mine and "follow" not in [i["do"] for i in wd] and not _pushes(wd):
        vis.append(f"watchdog at {late:%H:%M}Z: the run is still going, nothing reported")
    else:
        prob.append(f"watchdog acted on a running run: {[i['do'] for i in wd]}")
    an_hour = late + timedelta(hours=1)
    wd2 = watchdog_hour(root, refs, an_hour, "w" + an_hour.strftime("%Y%m%dT%H%M%SZ"),
                        play_follow=lambda ins: "failed")
    wc = [c for c in _cards_in(root, wd2) if c["card_id"] == "now/watchdog/afternoon-2026-01-23"]
    if wc and "didn't finish" in wc[0]["payload"]["title"]:
        vis.append(f"an hour later: {wc[0]['payload']['title']}")
    else:
        prob.append(f"an hour later: {[i['do'] for i in wd2]}")
    return {"visible": vis, "problems": prob}


def d_card_conflict(root: Path) -> dict:
    """The app's database refuses the night cards twice (version conflict after the one retry)."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    r = afternoon(root, session_fails=("out/cards_batch.json",))
    st = r["state"]
    if st["status"] == "failed" and st["reason"] == "cards_failed":
        vis.append("afternoon run: failed (cards_failed)")
    else:
        prob.append(f"afternoon ended {st['status']}/{st['reason']}")
    p = _pushes(r["seen"])
    if len(p) == 1 and "couldn't be written" in p[0]:
        vis.append(f"push: {p[0]}")
    else:
        prob.append(f"pushes: {p}")
    refs = DirRefs(root, wn3_cycles(ra.NOW))
    v, pr = _doctor(root, refs, ra.NOW + AFTER, "R6", "K-ville run failed")
    return {"visible": vis + v, "problems": prob + pr}


def d_wn3_late(root: Path) -> dict:
    """WeatherNext's 12Z cycle never arrives (Google late): card at its due time, /doctor once it's old."""
    from bb import rehearse_afternoon as ra
    vis, prob = [], []
    afternoon(root)
    refs = DirRefs(root, wn3_cycles(ra.NOW, skip=(12, 18)))
    wd = watchdog_hour(root, refs, ra.NOW + AFTER, WD_RUN)
    wc = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/wn3-fetch-20260123t12z"]
    if wc and not _pushes(wd):
        vis.append(f"watchdog card: {wc[0]['payload']['title']} (no push)")
    else:
        prob.append(f"watchdog cards {[c['card_id'] for c in _cards_in(root, wd)]}, pushes {_pushes(wd)}")
    v, pr = _doctor(root, refs, ra.NOW + timedelta(hours=20), "R7", "WeatherNext")
    return {"visible": vis + v, "problems": prob + pr}


# ---- drills 8-12 (segment 6) ----------------------------------------------------------------------------

_LADDER_MODELS: dict = {}


def _ladder_models(purged: bool):
    """refresh.Models built under the current config (a purged copy builds without WeatherNext)."""
    from bb import btecall, refresh
    if purged not in _LADDER_MODELS:
        inp = _LADDER_MODELS.get("inp") or btecall.Inputs()
        _LADDER_MODELS["inp"] = inp
        _LADDER_MODELS[purged] = refresh.Models(inp=inp)
    return _LADDER_MODELS["inp"], _LADDER_MODELS[purged]


def _wn3_rows(path: str, night: str) -> dict:
    for f in sorted((REPO / path).glob("*.jsonl")):
        for ln in f.read_text().splitlines():
            r = json.loads(ln)
            if r.get("night") == night and r.get("status") == "ok":
                return {night: r}
    return {}


def ladder_slot(root: Path, models, inp, hhmm: str, wn3: dict, wn3_18z: dict) -> dict:
    """"""
    from bb import dispatchnext as dn, ladder, laddernext as ln, rehearse_ladder as rl
    night = rl.NIGHT
    d = night.isoformat()
    sc = rl.Scenario("drill", "", expect=[])
    rl._seed(root, sc)
    saved = (dn._run, ln.FETCH, ln.OBS, ln.MODELS)
    low = inp.raw.obs.get(d)
    try:
        ln.MODELS = models
        ln.FETCH = lambda n, now, h, obs_k: {
            "issued": d, "nbm": [r for r in inp.raw.nbm if r["night"] == d],
            "ens": [r for r in inp.raw.ens if r["night"] == d and r["source"] in ("gefs", "ecmwf")],
            "obs": {d: obs_k} if obs_k is not None else {}, "wn3": wn3, "wn3_18z": wn3_18z}
        ln.OBS = lambda n, now: ([{"valid_utc": "2026-01-24T02:00:00Z", "t2m_k": low}] if low else [])

        def appstate(module, argv):
            Path(argv[argv.index("--out") + 1]).write_text(json.dumps(
                {"shifts": {d: "night"}, "pushes_paused": False, "grace_nights": []}))
            return 0, "ok"
        dn._run = appstate
        t = [t for sid, t in ladder.slots(night) if sid.endswith(hhmm)][0]
        now = t.astimezone(timezone.utc) + timedelta(seconds=40)
        run = "a" + now.strftime("%Y%m%dT%H%M%SZ")
        card, kw = {}, {}
        for _ in range(12):
            ins = ln.next_instruction(run, now=now, no_commit=True, **kw)
            kw = {}
            if ins["do"] == "done":
                break
            if ins["do"] == "list_taps":
                kw["taps"] = "listed"
            elif ins["do"] == "write_cards":
                card = json.loads((root / ins["batch"]).read_text())["writes"][0]["data"]["payload"]
                kw["cards_result"] = "written"
            elif ins["do"] == "push":
                kw["pushed"] = "sent"
        return {"state": ln.load(run), "card": card}
    finally:
        dn._run, ln.FETCH, ln.OBS, ln.MODELS = saved


def d_wn3_purged(root: Path) -> dict:
    """Google withdraws WeatherNext: `bb wn3 purge` sets wn3.purged. The 9:45 pm refresh still makes
    tonight's number, from the non-WeatherNext model, and names no WeatherNext run."""
    vis, prob = [], []
    p = root / "config" / "wn3.yaml"
    p.write_text(p.read_text() + "\npurged: true\n")
    config.load.cache_clear()
    inp, models = _ladder_models(purged=True)
    if "S" in models.variants:
        prob.append(f"purged models still include S: {models.variants}")
    d = "2026-01-23"
    r = ladder_slot(root, models, inp, "2134", _wn3_rows("data/wn3/archive", d), _wn3_rows("data/wn3/archive_18z", d))
    c, st = r["card"], r["state"]
    if c.get("status") == "ok" and c.get("pct") is not None and "WeatherNext" not in c.get("model", ""):
        vis.append(f"9:34 pm card ok without WeatherNext: {c['pct']}% ({c['model']})")
    else:
        prob.append(f"card after purge: {c}")
    if (st.get("refresh") or {}).get("variant") == "S":
        prob.append("the refresh used model S after the purge")
    return {"visible": vis, "problems": prob}


def d_18z_late(root: Path) -> dict:
    """WeatherNext's 18Z run is late at 9:34 pm: the refresh falls back to the 12Z run and names it."""
    vis, prob = [], []
    inp, models = _ladder_models(purged=False)
    d = "2026-01-23"
    r = ladder_slot(root, models, inp, "2134", _wn3_rows("data/wn3/archive", d), {})
    c, st = r["card"], r["state"]
    ref = st.get("refresh") or {}
    if ref.get("wn3_run") == "12Z" and "WeatherNext 12Z run" in c.get("model", ""):
        vis.append(f"9:34 pm card names the fallback: {c['model']}")
    else:
        prob.append(f"wn3_run {ref.get('wn3_run')}, card model {c.get('model')!r}")
    if (ref.get("shadow_q") or {}).get("s18", "absent") is not None:
        prob.append(f"S18 not logged as missing: {ref.get('shadow_q')}")
    else:
        vis.append("S18 logged as missing in the per-refresh record (shadow_q.s18 = null)")
    return {"visible": vis, "problems": prob}


def d_rehearsal_writes_repo(root: Path) -> dict:
    """A rehearsal that writes into the real repository (breaking B10) is caught by the guard the
    daily smoke check runs its rehearsals and drills under."""
    import subprocess
    import tempfile
    from bb import b10
    vis, prob = [], []
    repo = Path(tempfile.mkdtemp(prefix="bb-b10-"))
    try:
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        (repo / "cases" / "smoke-x").mkdir(parents=True)

        def bad_rehearsal():
            (repo / "ledger").mkdir()
            (repo / "ledger" / "leak.jsonl").write_text("{}\n")
            (repo / "cases" / "smoke-x" / "afternoon.json").write_text("{}")      # allowed: the smoke case
            return "ok"
        _, wrote = b10.guarded(bad_rehearsal, repo, allow=("cases/smoke-x/",))
        if wrote == ["ledger/leak.jsonl"]:
            vis.append("B10 guard: 'a rehearsal wrote into the repo: ledger/leak.jsonl' (smoke check fails, /doctor R4)")
        else:
            prob.append(f"guard saw {wrote}")
        _, clean = b10.guarded(lambda: None, repo, allow=("cases/smoke-x/",))
        if clean:
            prob.append(f"guard flagged a clean run: {clean}")
    finally:
        shutil.rmtree(repo, ignore_errors=True)
    return {"visible": vis, "problems": prob}


def d_standing_watch_fails(root: Path) -> dict:
    """The 7:12 am Standing Watch screen crashes. The run pushes nothing itself (4.5 handoff); the
    8:27 watchdog shows it and owns the one push."""
    from bb import dispatchnext as dn, morningnext as mn
    vis, prob = [], []
    run, now = "m20261222T121500Z", datetime(2026, 12, 22, 12, 15, tzinfo=timezone.utc)

    def fake(module, argv):
        key = f"{module} {argv[0]}" if argv and not argv[0].startswith("-") else module
        if key == "dispatch slot":
            return 0, json.dumps({"slot": "dm-20261222"})
        if key == "watch screen":
            return 99, "ConnectionResetError: nomads.ncep.noaa.gov reset the connection"
        if key == "dispatch cards":
            i = argv.index("--batch") + 1
            b = Path(argv[i])
            b = b if b.is_absolute() else root / b
            cards.add_to_batch(b, heartbeat_card(run, "dm-20261222", "pushed", "failed", now))
            return 0, "ok"
        return 0, "skipped (drill)"
    real = dn._run
    seen = []
    try:
        dn._run = fake
        kw: dict = {}
        for _ in range(15):
            ins = mn.next_instruction(run, now=now, no_commit=True, **kw)
            seen.append(ins)
            kw = {}
            if ins["do"] == "done":
                break
            kw = {"cards_result": "written"} if ins["do"] == "write_cards" else {"pushed": "sent"}
    finally:
        dn._run = real
    st = mn.dn.load(run, "morning")
    if st["status"] == "failed" and st["reason"] == "screen_failed" and not _pushes(seen):
        vis.append("morning run: FAILED (screen_failed) in its closing line, no push of its own")
    else:
        prob.append(f"morning ended {st['status']}/{st['reason']}, pushes {_pushes(seen)}")
    cards.write_json(root / "plans/runs/c20261222T120530Z.json", {"status": "ok"})     # the 7:05 plans check went well
    refs = DirRefs(root, wn3_cycles(now))
    wd = watchdog_hour(root, refs, datetime(2026, 12, 22, 13, 27, tzinfo=timezone.utc), "w20261222T132700Z")
    p = _pushes(wd)
    wc = [c for c in _cards_in(root, wd) if c["card_id"] == "now/watchdog/watch-2026-12-22"]
    if wc and len(p) == 1 and "7:12 am morning run failed" in p[0]:
        vis.append(f"watchdog card + push: {p[0]}")
    else:
        prob.append(f"watchdog cards {[c['card_id'] for c in _cards_in(root, wd)]}, pushes {p}")
    return {"visible": vis, "problems": prob}


def heartbeat_card(run, slot, stage, status, now):
    return cards.heartbeat_card(run, slot, stage, status, now=now, version="drill")


def d_boston_source_missing(root: Path) -> dict:
    """"""
    from bb import rehearse_morning as rm, watch, watchcards
    vis, prob = [], []
    src = rm.recorded_sources("2025-26")

    def nbm_down(d, pts):
        raise ConnectionError("noaa-nbm-grib2-pds.s3.amazonaws.com: Host not in allowlist")
    src.nbm = nbm_down
    now = datetime(2026, 1, 23, 12, 15, tzinfo=timezone.utc)
    with rm._home("kbos"):
        rec = watch.screen(now, "m20260123T121500Z", src, root, prev=None, use_gefs=True)
        cs = watchcards.build(rec, None, "dm-20260123", now, version="drill")
    gaps = [g for g in rec["gaps"] if g.startswith("nbm")]
    summ = [c for c in cs if c["card_id"] == "now/watch/summary"]
    if gaps:
        vis.append(f"screen gap named: {gaps[0][:80]}")
    else:
        prob.append(f"no nbm gap: {rec['gaps']}")
    if summ and "Didn't come in: the National Blend's odds" in summ[0]["payload"]["why"]:
        vis.append("summary card: " + summ[0]["payload"]["why"][-60:])
    else:
        prob.append("the summary card doesn't say data is missing")
    snow = [c for c in rec["cards"] if c.get("group") == "snow"]
    if snow:
        vis.append(f"Boston snow still screened from GEFS ({len(snow)} case(s))")
    return {"visible": vis, "problems": prob}


DRILLS = [
    Drill("host-blocked", "A weather host removed from the allowlist", d_host_blocked),
    Drill("broken-config", "config/alerts.yaml broken", d_broken_config),
    Drill("records-blocked", "The records can't be pushed to main", d_records_blocked),
    Drill("push-blocked", "The push notification is refused", d_push_blocked),
    Drill("killed-midway", "The 4:22 pm run killed half-way", d_killed_midway),
    Drill("card-conflict", "The app database refuses the cards", d_card_conflict),
    Drill("wn3-late", "WeatherNext's cycle doesn't arrive", d_wn3_late),
    Drill("wn3-purged", "WeatherNext withdrawn and purged", d_wn3_purged, 2),
    Drill("18z-late", "WeatherNext 18Z late for the 9:34 pm refresh", d_18z_late, 2),
    Drill("rehearsal-writes-repo", "A rehearsal writes into the repository (B10)", d_rehearsal_writes_repo, 2),
    Drill("standing-watch-fails", "The 7:12 am Standing Watch screen crashes", d_standing_watch_fails, 2),
    Drill("boston-source-missing", "A source missing for the Boston morning screen", d_boston_source_missing, 2),
    Drill("takeover-fails", "The watchdog's late re-run fails too", d_takeover_fails, 2),
    Drill("still-running", "The 4:22 pm run is still going at the watchdog's hour", d_still_running, 2),
]


def run_one(d: Drill) -> dict:
    try:
        with Scratch(copy_config=d.id in ("broken-config", "wn3-purged")) as root:
            res = d.fn(root)
    except Exception as e:  # noqa: BLE001 - a crash is a failed drill, reported
        res = {"visible": [], "problems": [f"crashed: {type(e).__name__}: {e}"]}
    ok = not res["problems"] and bool(res["visible"])
    return {"id": d.id, "what": d.what, "pass": ok, **res}


# ---- the live drill: what only the runtime can prove (ops/run-steps/drill-live.md) ---------------------

LIVE_HOST = "https://example.com/"
DRILL_CARD = "now/watchdog/drill"


def live_host() -> dict:
    """The real proxy refuses a host that isn't on the environment's allowlist (bluebird-run)."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(LIVE_HOST, timeout=20) as r:
            return {"refused": False, "detail": f"HTTP {r.status} from {LIVE_HOST}"}
    except urllib.error.HTTPError as e:
        return {"refused": e.code in (403, 407, 502), "detail": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001 - a proxy refusal shows as a tunnel or connection error
        return {"refused": True, "detail": f"{type(e).__name__}: {str(e)[:120]}"}


def live_card(run: str, versions: Path, now: datetime | None = None) -> dict:
    """The drill card, pinned to the listed versions: out/drill_batch.json."""
    now = now or datetime.now(timezone.utc)
    card = cards.validate_card({
        "card_id": DRILL_CARD, "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=2)), "desk_version": cards.desk_version(),
        "writer": f"drill-{run[1:]}".lower(), "model_runs": [],
        "payload": {"kind": "watchdog", "level": "notice", "title": "Watchdog drill (nothing is wrong)",
                    "why": f"A failure drill wrote this card at {cards.utc_text(now)} to prove the watchdog can "
                           "reach the app. It hides itself in two hours.",
                    "hide_after_utc": cards.utc_text(now + timedelta(hours=2))}})
    path = config.ROOT / "out" / "drill_batch.json"
    path.unlink(missing_ok=True)
    cards.add_to_batch(path, card)
    v = json.loads(versions.read_text()) if versions.is_file() else {}
    pinned = cards.pin(json.loads(path.read_text()), v)
    cards.write_json(path, pinned)
    return {"batch": str(path.relative_to(config.ROOT)), "if_version": pinned["writes"][0].get("if_version")}


def live_push(run: str, now: datetime | None = None) -> tuple[int, str]:
    """One recorded drill push (committed to main before it is sent, as every push)."""
    from bb import pushtable, watchpush
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("America/New_York")).date()
    ok, why = pushtable.check("drill", watchpush.history(config.ROOT), now, config.ROOT)
    push = {"ok": ok, "why": why, "kind": "drill", "family": "drill", "mode": "on", "alert_id": f"drill-push-{day:%Y%m%d}",
            "local_date": day.isoformat(),
            "line": "Drill: Bluebird's watchdog test push. Nothing is wrong; tell the build chat it arrived."}
    return watchpush.record(push, run, now, config.ROOT, do_commit=True)


def live_record(run: str, results: dict, root: Path | None = None) -> dict:
    root = root or config.ROOT
    out = root / "out"

    def text(name):
        p = out / name
        return p.read_text()[-3000:] if p.is_file() else None
    offline = json.loads((out / "drills.json").read_text()) if (out / "drills.json").is_file() else None
    host = json.loads((out / "drill_host.json").read_text()) if (out / "drill_host.json").is_file() else None
    checks = {
        "offline_drills": bool(offline) and offline["passed"] == offline["total"],
        "host_refused": bool(host and host.get("refused")),
        # A session may have no app tools at all. Then the card checks are "skipped": the scheduled routines write
        # cards every day, and the card-conflict drill covers the stale write offline.
        "card_written": None if results.get("card") == "skipped" else results.get("card") == "ok",
        "stale_write_refused": None if results.get("conflict") == "skipped" else results.get("conflict") == "refused",
        "free_text_push_denied": results.get("hook") == "denied",
        "recorded_push_sent": results.get("push") == "sent",
        "watchdog_ran": bool(text("drill_watchdog.txt")),
        "doctor_ran": bool(text("drill_doctor.txt")),
    }
    rec = {"schema": "drill_live.v1", "run": run, "at_utc": cards.utc_text(datetime.now(timezone.utc)),
           "pass": all(v for v in checks.values() if v is not None), "checks": checks, "session": results, "host": host,
           "offline": None if offline is None else {"passed": offline["passed"], "total": offline["total"],
                                                     "failed": [r["id"] for r in offline["results"] if not r["pass"]]},
           "watchdog": text("drill_watchdog.txt"), "doctor": text("drill_doctor.txt")}
    p = root / "ops" / "runs" / "drills" / f"{run}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=1) + "\n")
    return rec


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].startswith("live-"):
        return live_main(argv)
    ap = argparse.ArgumentParser(prog="python -m bb.drill", description=__doc__.splitlines()[0])
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.list:
        for d in DRILLS:
            print(f"{d.id:16} {d.what}")
        return 0
    results = [run_one(d) for d in DRILLS if not a.only or d.id in a.only]
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<16} " + ("; ".join(r["problems"]) or r["visible"][0]))
    summary = {"schema": "drills.v1", "at_utc": cards.utc_text(datetime.now(timezone.utc)),
               "passed": sum(r["pass"] for r in results), "total": len(results), "results": results}
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary, indent=1))
    return 0 if all(r["pass"] for r in results) else 1


def live_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.drill")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("live-host")
    c = sub.add_parser("live-card")
    c.add_argument("--run", required=True)
    c.add_argument("--versions", required=True)
    p = sub.add_parser("live-push")
    p.add_argument("--run", required=True)
    r = sub.add_parser("live-record")
    r.add_argument("--run", required=True)
    for k, ch in (("card", ("ok", "failed", "skipped")), ("conflict", ("refused", "accepted", "skipped")), ("hook", ("denied", "allowed")),
                  ("push", ("sent", "failed"))):
        r.add_argument(f"--{k}", choices=ch, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "live-host":
        res = live_host()
        (config.ROOT / "out").mkdir(exist_ok=True)
        (config.ROOT / "out" / "drill_host.json").write_text(json.dumps(res))
        print(json.dumps(res))
        return 0
    if a.cmd == "live-card":
        print(json.dumps(live_card(a.run, Path(a.versions))))
        return 0
    if a.cmd == "live-push":
        code, msg = live_push(a.run)
        print(msg)
        return code
    rec = live_record(a.run, {"card": a.card, "conflict": a.conflict, "hook": a.hook, "push": a.push})
    from bb.dispatchnext import _run as run_mod
    code, _ = run_mod("commit", ["-m", f"Live drill {a.run}: {'PASS' if rec['pass'] else 'FAIL'}", "--branch", "main",
                                  "--run", a.run, "--slot", a.run, f"ops/runs/drills/{a.run}.json"])
    failed = [k for k, v in rec["checks"].items() if v is False]
    skipped = [k for k, v in rec["checks"].items() if v is None]
    print(f"LIVE DRILL {'PASS' if rec['pass'] else 'FAIL'}" + (f": {', '.join(failed)}" if failed else "") +
          (f" (skipped: {', '.join(skipped)})" if skipped else "") +
          f" · records: {'pushed' if code == 0 else 'NOT pushed'}")
    return 0 if rec["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
