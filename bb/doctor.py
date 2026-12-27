"""`bb doctor`: Bluebird's health checks, worst first, each with its fix (level 5.1; Product Document
section 24 "Reliability": "/doctor runs health checks and returns a ranked fault list with a
suggested fix. ops/runbook.md lists the top 10 failures").

    python -m bb.doctor [--now UTC] [--no-fetch] [--json] [--days N]"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, triage, watchdog  # noqa: E402

MAIN = "origin/main"
RANK = {"failure": 0, "flaw": 1, "notice": 2}


@dataclass
class Fault:
    severity: str
    title: str
    detail: str
    fix: str
    runbook: str           # R1..R11 in ops/runbook.md
    at_utc: str = ""

    def line(self) -> str:
        at = f" [{self.at_utc}]" if self.at_utc else ""
        return f"{self.severity.upper():8} {self.title}{at}\n         {self.detail}\n         fix ({self.runbook}): {self.fix}"


def settings() -> dict:
    return watchdog.settings()


# ---- checks: each returns a list of faults ---------------------------------------------------------

def check_pause(root: Path, **_) -> list[Fault]:
    if (root / "ops" / "PAUSE").exists():
        return [Fault("notice", "Bluebird is paused (ops/PAUSE)", "Runs show the model's numbers only; no pushes, no team.",
                      "Delete ops/PAUSE on github.com to resume (ops/runbook.md R10).", "R10")]
    return []


def check_config(root: Path, **_) -> list[Fault]:
    out = []
    for p in sorted((root / "config").glob("*.yaml")):
        try:
            import yaml
            yaml.safe_load(p.read_text())
        except Exception as e:  # noqa: BLE001
            out.append(Fault("failure", f"config/{p.name} doesn't load", f"{type(e).__name__}: {str(e)[:160]}",
                             f"Revert the last change to config/{p.name} (a build thread).", "R9"))
    if not out:
        try:
            from bb import pushtable
            pushtable.table()
        except Exception as e:  # noqa: BLE001
            out.append(Fault("failure", "the push table doesn't resolve", f"{type(e).__name__}: {str(e)[:160]}",
                             "Revert the last change to config/alerts.yaml.", "R9"))
    return out


def check_run_steps(root: Path, refs, wcfg: dict, **_) -> list[Fault]:
    """B13: a routine checks out main, so every routine's run step must be on main."""
    files = set(refs.files(MAIN))
    out = []
    for name, rc in wcfg["runs"].items():
        step = rc.get("run_step")
        if step and step not in files:
            out.append(Fault("failure", f"the {rc.get('what', name)}'s run step is not on main", f"missing {step}",
                             "Merge the branch that adds it (B13), or point the routine at the right file.", "R1"))
    return out


def check_runs(root: Path, refs, wcfg: dict, now: datetime, days: int, **_) -> list[Fault]:
    """Missing, stuck or failed runs over the last `days` days (the watchdog's judgement, no window,
    nothing skipped as already reported)."""
    out = []
    ecfg = watchdog._due_cfg(wcfg)
    ecfg["lookback_days"] = days
    for e in triage.expected(now, refs, ecfg):
        rc = wcfg["runs"].get(e.run) or {}
        what = watchdog.what_for(e.run, e.slot, wcfg)
        status, detail = ("missing", f"no {e.pattern}") if e.status == "missing" else ("ok", "")
        if rc.get("state"):
            young = watchdog._young_minutes(rc)
            status, detail, _r = watchdog.judge_state(watchdog._states(refs, rc, date.fromisoformat(e.slot)), now, young)
            if status == "missing" and e.status == "ok":
                status, detail, _r = watchdog._claim_only(refs, e.found[0], now, young) \
                    if rc.get("claim_is_start") else ("ok", "", None)
        if status in ("ok", "running"):
            continue
        sev = "failure" if rc.get("push") else "flaw"
        rb = {"missing": "R1", "stuck": "R8", "failed": _runbook_for(detail)}[status]
        out.append(Fault(sev, watchdog.settings()["words"][status].format(what=what) + f" ({e.slot})", detail or status,
                         FIXES[rb], rb, cards.utc_text(e.due_utc)))
    since = now - timedelta(days=days + 1)
    for f in watchdog.fired(now, refs, wcfg, since):
        out.append(Fault("failure", watchdog.settings()["words"][f.status].format(what=f.what) + f" ({f.slot})",
                         f.detail, FIXES["R8"], "R8", cards.utc_text(f.due_utc)))
    return out


def _runbook_for(detail: str) -> str:
    d = detail.lower()
    if any(k in d for k in ("pull", "fetch", "grace", "refresh", "model data", "503", "timeout")):
        return "R2"
    if "cards" in d or "artifact" in d or "conflict" in d:
        return "R6"
    if "records" in d or "commit" in d or "push" in d:
        return "R5"
    if "claim" in d:
        return "R8"
    return "R9"


def check_pushes(root: Path, refs, now: datetime, **_) -> list[Fault]:
    out, files = [], refs.files(MAIN)
    for p in files:
        if not (p.startswith("alerts/") and p.endswith(".json")) or p.startswith("alerts/shadow/"):
            continue
        try:
            rec = json.loads(refs.read(MAIN, p) or "{}")
        except ValueError:
            continue
        if rec.get("status") == "failed" and triage._said_since(p, rec.get("kind"), refs, MAIN, files):
            continue
        if rec.get("status") == "failed" and rec.get("failed_utc"):
            t = cards.parse_utc(rec["failed_utc"], "failed_utc")
            if now - t < timedelta(days=2):
                out.append(Fault("flaw", f"a push failed to send ({rec.get('alert_id', p)})",
                                 "the session's PushNotification call failed", FIXES["R3"], "R3", rec["failed_utc"]))
            continue
        if rec.get("status") != "sending" or not rec.get("sending_utc"):
            continue
        t = cards.parse_utc(rec["sending_utc"], "sending_utc")
        if timedelta(minutes=30) < now - t < timedelta(days=7):
            out.append(Fault("flaw", f"a push may not have arrived ({rec.get('alert_id', p)})",
                             "recorded as sending, never confirmed sent or failed", FIXES["R3"], "R3", rec["sending_utc"]))
    return out


def check_smoke(root: Path, refs, now: datetime, **_) -> list[Fault]:
    smokes = sorted(p for p in refs.files(MAIN) if p.startswith("ops/smoke/d") and p.endswith(".json"))
    if not smokes:
        return []
    try:
        rec = json.loads(refs.read(MAIN, smokes[-1]) or "{}")
    except ValueError:
        return [Fault("flaw", "the last smoke check's summary doesn't parse", smokes[-1], FIXES["R4"], "R4")]
    if rec.get("pass") is False:
        why = "; ".join(str(x) for x in rec.get("problems") or []) or "no problems listed"
        return [Fault("flaw", "the last smoke check didn't pass", f"{smokes[-1]}: {str(why)[:160]}", FIXES["R4"], "R4")]
    return []


def check_wn3(root: Path, refs, now: datetime, wcfg: dict, **_) -> list[Fault]:
    out = []
    cycles = sorted({p.split("/", 1)[0] for p in refs.files("origin/wn3-cache") if "/" in p})
    newest = None
    for c in reversed(cycles):
        try:
            newest = datetime.strptime(c, "%Y%m%dT%HZ").replace(tzinfo=timezone.utc)
            break
        except ValueError:
            continue
    if newest is None:
        out.append(Fault("flaw", "no WeatherNext cycle in the cache", "origin/wn3-cache has no cycle folder",
                         FIXES["R7"], "R7"))
    elif now - newest > timedelta(hours=18):
        out.append(Fault("flaw", f"WeatherNext is {int((now - newest).total_seconds() // 3600)} h old",
                         f"newest cycle {newest:%Y-%m-%d %HZ}", FIXES["R7"], "R7"))
    for c in watchdog.health(now, refs, Path("/nonexistent"), wcfg):
        if c["id"] == "wn3-quota":
            out.append(Fault("notice", c["title"], c["why"], FIXES["R7"], "R7"))
    return out


LOCK_TITLE = "protected files changed without your approval"


def check_integrity(root: Path, **_) -> list[Fault]:
    """The lock (step 2 L1): bb.lockstate compares the protected files with the approved record; blocked = a failure."""
    from bb import lockstate
    lk = lockstate.state(root)
    if lk["status"] == "error":
        return [Fault("notice", "the integrity check couldn't run", lk["say"][:200], FIXES["R9"], "R9")]
    if lk["status"] in ("match", None):
        return []
    return [Fault("failure", LOCK_TITLE, (lk["say"] + (": " + ", ".join(lk["changed"][:4]) if lk["changed"] else ""))[:300],
                  "A build thread puts the files back, or opens a pull request with the change and the updated record "
                  "(python -m bb.lockstate approve) for Owner to merge.", "R9")]


def check_watchdog(root: Path, refs, now: datetime, **_) -> list[Fault]:
    """"""
    from bb import watchpush
    out = []
    if watchpush.mode_of("watchdog", now=now) != "on":
        on_from = config.load("alerts").get("watchdog", {}).get("on_from")
        out.append(Fault("notice", "the watchdog's pushes are still in shadow",
                         f"it writes cards but sends nothing until the live drill is reported or {on_from}",
                         "Run the live drill (ops/run-steps/drill-live.md) and tell the builder whether its push arrived.",
                         "R3"))
    if triage.settings()["runs"].get("watchdog", {}).get("enabled") is False:
        out.append(Fault("notice", "the daily watcher isn't checking the watchdog yet",
                         "config/expected_runs.yaml watchdog is off",
                         "Turn it on (with from_date) once the bluebird-watchdog routine exists.", "R1"))
    return out


def check_season_facts(root: Path, now: datetime, **_) -> list[Fault]:
    """Level 5.4"""
    from bb import seasonfacts
    if not seasonfacts.due(now.date()):
        return []
    open_ = seasonfacts.unconfirmed()
    return [Fault("notice", f"{len(open_)} season facts are still defaults", ", ".join(open_),
                  "Answer the season-facts question in the build project (`python -m bb.seasonfacts --ask` "
                  "prints it); the builder sets each value in config/kville.yaml.", "R9")]


DAILY = {"ledger/daytruth/": "what the airports measured", "data/records/models/": "each model's forecasts where he was"}


def check_score_records(root: Path, refs, now: datetime, **_) -> list[Fault]:
    """The Scorecard's two daily files (the 9 am watchdog run, bb.watchdog.step_daytruth): a failure there is only noted, so two days
    without a new one is said here."""
    out = []
    for folder, what in DAILY.items():
        got = [m[1] for p in refs.files(MAIN) if p.startswith(folder) and (m := re.search(r"/w(\d{8}T\d{6}Z)[^/]*\.jsonl$", p))]
        last = max(got, default=None)
        if last and now - datetime.strptime(last, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) > timedelta(hours=50):
            out.append(Fault("flaw", f"the Scorecard's daily record of {what} has stopped", f"newest file under {folder}: {last}",
                             "Read `daytruth` and `placemodels` in that morning's ops/runs/watchdog record for the error; the next 9 am run catches up by itself.", "R2", last))
    return out


def check_failure_signs(root: Path, **_) -> list[Fault]:
    """The forecasters' new jobs (bb.failsigns): the result is due once enough briefings and misses are in."""
    from bb import failsigns
    c = failsigns.cfg()
    if c.get("enabled") is not True or (c["judge"] or {}).get("decided"):
        return []
    j = failsigns.judge(failsigns.pairs(root / "cases", root / "ledger"))
    if not j["ready"]:
        return []
    say = ("The signs were commoner on the missed days, so the job stays." if j["keep"] else
           "The signs were no commoner on the missed days, so the job is dropped: empty failure_seats in config/newjobs.yaml.")
    return [Fault("flaw", "the forecasters' warning signs are ready to be judged", f"the sign showed on {j['sign_on_misses']:.0%} of {j['misses']} missed forecasts "
                  f"and {j['sign_on_the_rest']:.0%} of the other {j['briefings'] - j['misses']}",
                  f"{say} Follow ops/prereg/failure-signs.md, tell Owner, and set judge.decided in config/newjobs.yaml.", "R9")]


def check_inventory(root: Path, refs, wcfg: dict, now: datetime, **_) -> list[Fault]:
    """Level Q5: what should exist outside the repository, against the code and the last look at the account."""
    from bb import inventory
    inv = inventory.load(root)
    if inv is None:
        return []
    said = {rc.get("run_step") for rc in wcfg["runs"].values()}       # check_run_steps speaks for these
    return [Fault(f["severity"], f["title"], f["detail"], f["fix"], f["runbook"])
            for f in inventory.check(inv, root, on_main=set(refs.files(MAIN)) | said) + inventory.from_records(inv, refs, MAIN, now)]


REFUSED = re.compile(r"^([\w .-]+?): .*?HTTP (?:Error )?(40[13])\b:?\s*(.*)$")


def check_refused(root: Path, refs, now: datetime, **_) -> list[Fault]:
    """A source that turned away every request the forecasters made on two or more days running."""
    since = (now - timedelta(days=3)).strftime("%Y%m%dT%H%M%SZ")
    files = refs.files(MAIN)
    live = {m[1] for p in files if (m := re.match(r"(cases/[^/]+)/runs/[a-z](\d{8}T\d{6}Z)/", p)) and m[2] >= since}
    said: dict[str, list[tuple[str, str]]] = {}
    asker: dict[str, str] = {}
    pulls: list[tuple[str, str, set[str]]] = []          # (when, command, every source it asked)
    answered: dict[str, str] = {}
    for p in files:
        if "/data/" not in p or not p.endswith(".json") or p.split("/data/")[0] not in live:
            continue
        try:
            rec = json.loads(refs.read(MAIN, p) or "{}")
        except ValueError:
            continue
        at = str(rec.get("retrieved_utc") or "") if isinstance(rec, dict) else ""
        if not at or re.sub(r"[-:]", "", at) < since:
            continue
        asked = set(rec["data"]) if isinstance(rec.get("data"), dict) else set()
        for g in rec.get("gaps") or []:
            asked.add(str(g).split(":")[0])
            if m := REFUSED.match(str(g)):
                asker[m[1]] = str(rec.get("command"))
                said.setdefault(m[1], []).append((at, f"HTTP {m[2]}: {m[3]}".strip(": ")))
        for k, v in (rec["data"] if isinstance(rec.get("data"), dict) else {}).items():
            if v:
                answered[k] = max(at, answered.get(k, ""))
        pulls.append((at, str(rec.get("command")), asked))
    out = []
    for name, rows in sorted(said.items()):
        rows = sorted(r for r in rows if r[0] > answered.get(name, ""))
        # some places never ask a source (Durham's own network), so dropped means a whole later day without it
        later = [asked for at, cmd, asked in pulls if rows and cmd == asker[name] and at[:10] > rows[-1][0][:10]]
        dropped = bool(later) and not any(name in asked for asked in later)
        if len({at[:10] for at, _ in rows}) >= 2 and not dropped:
            out.append(Fault("flaw", f"{name} has refused every request for days",
                             f"{rows[-1][1][:160]}; {len(rows)} requests since {rows[0][0]}",
                             "A refusal doesn't mend itself: read the reason in the newest one, "
                             "and if it is the account or the key, give Owner the steps.", "R2", rows[-1][0]))
    return out


CHECKS = (check_pause, check_config, check_run_steps, check_runs, check_pushes, check_smoke, check_wn3, check_integrity,
          check_watchdog, check_season_facts, check_inventory, check_score_records, check_failure_signs, check_refused)

OWN = (check_config, check_run_steps, check_integrity, check_inventory, check_score_records, check_failure_signs, check_refused)

FIXES = {
    "R1": "Open claude.ai/code/routines: is the routine on, and its last run there? A GitHub disconnect skips runs "
          "for up to 72 h, then turns the task off; reconnect GitHub, switch the task on, press Run now.",
    "R2": "A weather source was down or slow. The run labels the gap; the next slot usually recovers. If it "
          "repeats, check the source's status and the fetch's mirror order (ops/runbook.md R2).",
    "R3": "Check the Claude app's notification settings on the phone; then ask the builder to look at the run's "
          "transcript for the PushNotification call.",
    "R4": "Open the smoke summary named here; a seat, hook or lint step broke. Fixes go through a build thread.",
    "R5": "The run couldn't save its records (git push rejected). The next run of the slot retries; if it repeats, "
          "look for a stuck rebase or a protected path in the commit.",
    "R6": "The app's database refused a card (version conflict or size). The next run rewrites it; `bb app sync` "
          "rebuilds every card from the repo.",
    "R7": "WeatherNext is late or the free monthly data ran low: numbers use the previous cycle, labelled. Check "
          "the wn3-fetch routine is on; at the month's end the count resets on the 1st.",
    "R8": "A run started and stopped partway (killed or timed out). The slot's next run or the watchdog takes it "
          "over after 20 minutes; if it keeps stalling, read its state file's `log`.",
    "R9": "A code or config change broke something. Find the last commit to the named path and revert it; "
          "a build thread fixes it properly.",
    "R10": "Bluebird is paused on purpose. Delete ops/PAUSE to resume.",
    "R11": "The alert server is down or its password leaked: a build thread reads it with `python -m bb.minuteserver` and "
           "takes Owner through anything he has to do.",
}


def run(now: datetime, refs, root: Path | None = None, days: int = 2, checks=None) -> list[Fault]:
    root = root or config.ROOT
    wcfg = settings()
    out: list[Fault] = []
    for chk in checks or CHECKS:
        try:
            out += chk(root=root, refs=refs, wcfg=wcfg, now=now, days=days)
        except Exception as e:  # noqa: BLE001 - one broken check never hides the others
            out.append(Fault("flaw", f"check {chk.__name__} crashed", f"{type(e).__name__}: {str(e)[:160]}",
                             FIXES["R9"], "R9"))
    out.sort(key=lambda f: f.at_utc, reverse=True)          # newest first within a severity
    return sorted(out, key=lambda f: RANK[f.severity])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.doctor", description=__doc__.splitlines()[0])
    ap.add_argument("--now")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--days", type=int, default=2)
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(timezone.utc)
    faults = run(now, watchdog._refs(a.no_fetch), days=a.days)
    if a.json:
        print(json.dumps([asdict(f) for f in faults], indent=1))
    elif not faults:
        print("Bluebird looks healthy: every check passed.")
    else:
        n = sum(f.severity == "failure" for f in faults)
        print(f"{len(faults)} finding(s), {n} failure(s), worst first:\n")
        print("\n\n".join(f"{i}. {f.line()}" for i, f in enumerate(faults, 1)))
    return 1 if any(f.severity == "failure" for f in faults) else 0


if __name__ == "__main__":
    sys.exit(main())
