"""The watchdog (level 5.1; Product Document section 24 "Reliability", section 26 "A scheduled run fails silently").

    python -m bb.watchdog check [--now UTC] [--no-fetch] [--json]
    python -m bb.watchdog next --run wYYYYMMDDTHHMMSSZ [--took-over done|failed] [--taps listed|failed]
                               [--cards written|failed] [--pushed sent|failed] [--requests listed|failed]
                               [--now UTC] [--no-commit] [--no-fetch]

`next` is the hourly routine's driver (ops/run-steps/watchdog.md), the same one-instruction protocol
as the dispatchers (rule B1): `follow` (take over a missed slot by following its own run step, once,
inside a time limit), `list_taps` (the app's pause switch, only when a push is due), `write_cards`,
`push` (PushNotification once), `done`. Under ops/PAUSE, quiet hours or the app's pause it still
writes cards and never pushes. Watchdog pushes are family `watchdog` in the one push table: at most
one a local day, mode `alerts:watchdog.mode` (shadow until the live drill passes)."""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, triage  # noqa: E402

MAIN = "origin/main"
STATUSES = ("missing", "stuck", "failed", "flagged")


def settings() -> dict:
    return config.load("watchdog")


@dataclass
class Finding:
    run: str                  # expected_runs key: watch, afternoon, ladder, ...
    slot: str                 # the date, ladder slot id or WN3 init the run was due for
    status: str               # missing | stuck | failed | flagged (it ran, but its record says something went wrong)
    due_utc: datetime         # slot time + the watchdog's after_minutes
    what: str
    push: bool                # worth a push (still subject to the push table)
    detail: str = ""          # the failed run's reason, or which record is absent
    state_run: str | None = None   # the driver run id whose state says stuck/failed
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.run}:{self.slot}"

    def as_dict(self) -> dict:
        return {"run": self.run, "slot": self.slot, "status": self.status, "due_utc": cards.utc_text(self.due_utc),
                "what": self.what, "push": self.push, "detail": self.detail, "state_run": self.state_run}


def _ladder_time(slot: str, tz: ZoneInfo) -> str:
    m = re.match(r"ld-\d{8}-(\d{2})(\d{2})$", slot)
    if not m:
        return "evening"
    h, mi = int(m.group(1)), int(m.group(2))
    return f"{(h % 12) or 12}:{mi:02d} {'am' if h < 12 else 'pm'}"


def what_for(run: str, slot: str, cfg: dict) -> str:
    tz = ZoneInfo(cfg["tz"])
    text = (cfg["runs"].get(run) or {}).get("what", run)
    return text.format(time=_ladder_time(slot, tz), cycle=slot[-3:] if slot.endswith("Z") else slot)


def _due_cfg(wcfg: dict) -> dict:
    """expected_runs with the watchdog's 45 minutes in place of each run's own due_minutes (a copy:
    config.load results are cached and shared)."""
    base = triage.settings()
    runs = {}
    for name, r in base["runs"].items():
        r = dict(r)
        if r["kind"] != "cycles":
            r["due_minutes"] = int(wcfg["after_minutes"])
        runs[name] = r
    return {**base, "runs": runs}


def _states(refs, rc: dict, slot_day: date) -> list[dict]:
    """Driver states (ops/runs/dispatch/<run>.json) that claimed this run's slot. A run id carries its
    UTC start; a slot's runs start on its local date or the next UTC day (a late Run now)."""
    want = rc["state"]["slot"].format(date=slot_day)
    days = {f"{slot_day + timedelta(days=k):%Y%m%d}" for k in (0, 1)}
    out = []
    for p in refs.files(MAIN):
        if not fnmatch.fnmatchcase(p, rc["state"]["glob"]):
            continue
        m = triage.RUN_ID.search(p.rsplit("/", 1)[-1])
        if not m or m.group(2)[:8] not in days:
            continue
        try:
            st = json.loads(refs.read(MAIN, p) or "{}")
        except ValueError:
            continue
        if st.get("slot") == want:
            out.append(st)
    return sorted(out, key=lambda s: s.get("run", ""))


def _claim_age(st: dict, now: datetime | None) -> float | None:
    """Minutes since a driver state's run started (its run id carries the UTC start)."""
    t = _run_utc(st.get("run", ""))
    if now is None or t is None:
        return None
    return (now - t).total_seconds() / 60.0


def judge_state(states: list[dict], now: datetime | None = None, young_minutes: float | None = None
                ) -> tuple[str, str, str | None]:
    """(status, detail, run) from a slot's driver states: ok when some run reached done with status
    ok; failed when the newest finished run failed and none finished ok; running when no run finished
    and the newest claim is younger than the slot's takeover_minutes (its own driver would not take
    it over yet either, rule B4); stuck when none finished and the newest claim is older."""
    states = [s for s in states if s.get("status") != "skipped"]   # a second run that found the slot taken
    done = [s for s in states if s.get("step") == "done"]
    ok = [s for s in done if s.get("status") == "ok"]
    if ok:
        return "ok", "", ok[-1].get("run")
    failed = [s for s in done if s.get("status") == "failed"]
    if failed:
        f = failed[-1]
        why = f.get("reason") or "other"
        note = (f.get("notes") or [""])[-1]
        return "failed", f"{why}: {note}"[:200] if note else why, f.get("run")
    if states:
        s = states[-1]
        age = _claim_age(s, now)
        if young_minutes is not None and age is not None and age < float(young_minutes):
            return "running", f"started {int(age)} min ago", s.get("run")
        return "stuck", f"stopped at step {s.get('step')}", s.get("run")
    return "missing", "no run claimed the slot", None


def _young_minutes(rc: dict) -> float | None:
    """The slot's takeover_minutes (config/dispatch.yaml), for runs whose driver has one."""
    name = rc.get("dispatch")
    if not name:
        return None
    try:
        from bb import dispatch
        return float(dispatch.slot_cfg(name).get("takeover_minutes", 20))
    except Exception:  # noqa: BLE001 - no dispatch config: judge as before
        return 20.0


def _claim_only(refs, marker: str, now: datetime, young: float | None) -> tuple[str, str, str | None]:
    """A slot claimed (marker on main) with no run record: running while the claim is young, else stuck."""
    try:
        held = json.loads(refs.read(MAIN, marker) or "{}")
        claimed = cards.parse_utc(held["claimed_utc"], "claimed_utc")
    except (ValueError, KeyError, TypeError):
        return "stuck", "claimed, no run record", None
    age = (now - claimed).total_seconds() / 60.0
    if young is not None and age < young:
        return "running", f"claimed {int(age)} min ago", held.get("run_id")
    return "stuck", "claimed, no run record", held.get("run_id")


def handled(refs, wcfg: dict) -> set[str]:
    """Run:slot keys an earlier watchdog record already reported."""
    out: set[str] = set()
    pre = wcfg["out_dir"].rstrip("/") + "/"
    for p in refs.files(MAIN):
        if p.startswith(pre) and p.endswith(".json"):
            try:
                rec = json.loads(refs.read(MAIN, p) or "{}")
            except ValueError:
                continue
            out.update(f.get("key") or f"{f.get('run')}:{f.get('slot')}" for f in rec.get("findings", [])
                       if not f.get("recheck"))   # a takeover that found the run still going: judge again
            out.update(c.get("key") for c in rec.get("health", []) if c.get("key"))
    return out


def _own_status(refs, e) -> str | None:
    """A run whose record says itself how it went (the 7:05 plans check)"""
    try:
        rec = json.loads(refs.read(e.ref, max(e.found)) or "{}")
    except ValueError:
        return "its record can't be read"
    if not isinstance(rec, dict) or rec.get("status") in (None, "ok"):
        return None
    read = rec.get("read") if isinstance(rec.get("read"), dict) else {}
    return ", ".join(f"{k} {v}" for k, v in sorted(read.items()) if v in ("failed", "partial")) or str(rec["status"])


def inside(now: datetime, refs, wcfg: dict, since: datetime) -> list[Finding]:
    """"""
    fc = triage.settings()["flaws"]
    out: list[Finding] = []
    for run, rc in (wcfg.get("inside") or {}).items():
        recs = []
        for p in refs.files(MAIN):
            t = _run_utc(p) if fnmatch.fnmatchcase(p, rc["glob"]) else None
            if t and since <= t <= now:
                recs.append((t, p))
        bad: list[Finding] = []
        for t, p in sorted(recs):
            rec = triage._json(refs, MAIN, p)
            fl = triage.smoke_flaws(rec, f"{MAIN}:{p}", fc) if isinstance(rec, dict) and "pass" in rec else []
            fl = [f for f in fl if f.severity == "failure"]
            if not fl:
                bad = []
                continue
            rank = {"failed": 0, "unfinished": 1}
            f = min(fl, key=lambda x: rank.get(x.kind, 2))
            status = {"failed": "failed", "unfinished": "stuck"}.get(f.kind, "flagged")
            rid = p.rsplit("/", 1)[-1][:-5]
            if status == "flagged":       # it did its job, so an earlier failure is made good
                bad = []
            bad.append(Finding(run, rid, status, t, what_for(run, rid, wcfg), bool(rc.get("push")), detail=f.detail[:200]))
        out += bad
    return out


def check(now: datetime, refs, wcfg: dict | None = None, standing: bool = False) -> list[Finding]:
    """Every run due in the last `window_hours` (at slot + after_minutes) that is missing, stuck or
    failed, and not already reported by an earlier watchdog run. `standing`: every one that is still so and whose
    card is still up (`card_hide_hours`), reported before or not: what the app's desk status goes by."""
    wcfg = wcfg or settings()
    ecfg = _due_cfg(wcfg)
    since = now - timedelta(hours=float(wcfg["card_hide_hours" if standing else "window_hours"]))
    seen = set() if standing else handled(refs, wcfg)
    out: list[Finding] = []
    good: dict[str, datetime] = {}       # each run's newest slot that left its record
    for e in triage.expected(now, refs, ecfg):
        if e.due_utc < since:
            continue
        if e.status == "ok":
            good[e.run] = max(e.due_utc, good.get(e.run, e.due_utc))
        rc = wcfg["runs"].get(e.run) or {}
        f = Finding(e.run, e.slot, "missing", e.due_utc, what_for(e.run, e.slot, wcfg), bool(rc.get("push")),
                    detail=f"no {e.pattern}" if e.status == "missing" else "")
        if rc.get("state"):
            day = date.fromisoformat(e.slot)
            status, detail, srun = judge_state(_states(refs, rc, day), now, _young_minutes(rc))
            if status in ("ok", "running"):   # running: the next hour judges it (the window keeps it in reach)
                continue
            if status == "missing" and e.status == "ok":
                if not rc.get("claim_is_start"):
                    continue      # a record without a claim (an older layout): not the watchdog's to judge
                status, detail, srun = _claim_only(refs, e.found[0], now, _young_minutes(rc))
                if status == "running":
                    continue
            f.status, f.detail, f.state_run = status, detail, srun
            if status == "failed" and not rc.get("failed_push", True):
                f.push = False
        elif e.status == "ok":
            got = _own_status(refs, e) if rc.get("own_status") else None
            if got is None:
                continue
            f.status, f.detail = "failed", got
        if f.key in seen:
            continue
        out.append(f)
    out += [f for f in fired(now, refs, wcfg, since) + inside(now, refs, wcfg, since) if f.key not in seen]
    if standing:    # a missed evening update is made good by the next one that came
        out = [f for f in out if f.status != "missing" or f.due_utc >= good.get(f.run, f.due_utc)]
    return sorted(out, key=lambda f: (f.due_utc, f.run))



FIRE_TEXT = re.compile(r"^case:([a-z0-9][a-z0-9_-]{0,63});tier:(standard|full)$")


def _fire_done(refs, case: str, fired: datetime) -> tuple[bool, bool]:
    """(finished, started) for a fired desk run: finished when the case was published, or a briefing
    push or failure push was recorded, after the fire; started when its phase moved after it."""
    started = False
    try:
        ph = json.loads(refs.read(MAIN, f"cases/{case}/phase.json") or "{}")
    except ValueError:
        ph = {}
    for h in ph.get("history", []):
        try:
            t = cards.parse_utc(h.get("at_utc", ""), "at_utc")
        except ValueError:
            continue
        if t >= fired - timedelta(minutes=1):
            started = True
            if h.get("phase") == "published":
                return True, True
    for p in refs.files(MAIN):
        m = re.match(rf"alerts/(?:shadow/)?brief-(?:fail-)?{re.escape(case)}-(d\d{{8}}T\d{{6}}Z)\.json$", p)
        if m and (_run_utc(m.group(1)) or fired) >= fired - timedelta(minutes=1):
            return True, True
    return False, started


def fired(now: datetime, refs, wcfg: dict, since: datetime) -> list[Finding]:
    """"""
    fc = wcfg.get("fired") or {}
    if not fc:
        return []
    out = []
    for p in refs.files(MAIN):
        if not (p.startswith("ops/runs/fires/") and p.endswith(".jsonl")):
            continue
        for line in (refs.read(MAIN, p) or "").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            m = FIRE_TEXT.match(str(rec.get("text", "")))
            if not (rec.get("ok") and rec.get("task") == fc["task"] and m):
                continue
            try:
                t = cards.parse_utc(rec["utc"], "utc")
            except (KeyError, ValueError):
                continue
            due = t + timedelta(minutes=int(fc["due_minutes"]))
            if due > now or due < since:
                continue
            finished, started = _fire_done(refs, m.group(1), t)
            if finished:
                continue
            out.append(Finding("fired", f"{m.group(1)}@{t:%Y%m%dT%H%MZ}", "stuck", due,
                               fc["what"], bool(fc.get("push", True)),
                               detail="the desk started but never published" if started else "the desk never started"))
    return out


# ---- standing conditions: the kill switch and WeatherNext's free quota ------------------------------

def _read_bytes(refs, ref: str, path: str) -> bytes | None:
    rb = getattr(refs, "read_bytes", None)
    if rb is not None:
        return rb(ref, path)
    t = refs.read(ref, path)
    return t.encode("latin-1") if isinstance(t, str) else t


def health(now: datetime, refs, root: Path, wcfg: dict | None = None) -> list[dict]:
    """Conditions that aren't a missed run but must be visible: ops/PAUSE (runs give the baseline
    only, nothing is pushed, no team convenes) and WeatherNext's monthly free BigQuery quota.
    Each is a card once a local day (key `<what>:<date>`), never a push."""
    wcfg = wcfg or settings()
    h = wcfg["health"]
    day = _local(now, wcfg).date()
    out = []
    if (root / "ops" / "PAUSE").exists():
        out.append({"key": f"paused:{day:%Y%m%d}", "id": "paused", "title": h["paused_title"], "why": h["paused_why"]})
    try:
        from bb import wn3fetch
        data = _read_bytes(refs, h["wn3_quota"]["ref"], h["wn3_quota"]["path"])
        q = wn3fetch._read_npz(data) if data else None
        bq = config.load("wn3")["bigquery"]
        if q is not None and int(q["month_ym"][0]) == now.year * 100 + now.month:
            used = int(q["billed_bytes"][0]) / float(bq["monthly_free_bytes"])
            if used >= float(h["wn3_quota"]["warn_fraction"]):
                pct = int(used * 100)
                out.append({"key": f"wn3quota:{day:%Y%m%d}", "id": "wn3-quota",
                            "title": h["wn3_quota"]["title"].format(pct=pct), "why": h["wn3_quota"]["why"]})
    except Exception as e:  # noqa: BLE001 - a quota read never breaks the watchdog
        out.append({"key": f"wn3quota-unread:{day:%Y%m%d}", "id": "wn3-quota", "title": h["wn3_quota"]["unread"],
                    "why": f"{type(e).__name__}"[:80]})
    return out


def health_card(c: dict, writer: str, now: datetime, wcfg: dict) -> dict:
    hide = now + timedelta(hours=float(wcfg["card_hide_hours"]))
    return cards.validate_card({
        "card_id": f"now/watchdog/{c['id']}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(hide), "desk_version": cards.desk_version(), "writer": writer,
        "model_runs": [], "payload": {"kind": "watchdog", "level": "notice", "title": c["title"], "why": c["why"],
                                      "hide_after_utc": cards.utc_text(hide)}})


# ---- cards and the record --------------------------------------------------------------------------

def card_id(f: Finding) -> str:
    slot = re.sub(r"[^a-z0-9_.-]", "-", f.slot.lower())
    return f"now/watchdog/{f.run.replace('_', '-')}-{slot}"[:140]


def title(f: Finding, wcfg: dict | None = None) -> str:
    wcfg = wcfg or settings()
    late = wcfg["briefings"]
    return (late["title"] if f.run in late["runs"] else wcfg["words"][f.status]).format(what=f.what)


def card(f: Finding, writer: str, now: datetime, why: str | None = None, wcfg: dict | None = None) -> dict:
    """The Now-tab card for one finding (generic renderer: title and why), hidden after a day."""
    wcfg = wcfg or settings()
    late = wcfg["briefings"]
    hide = now + timedelta(hours=float(late["hide_hours"] if f.run in late["runs"] else wcfg["card_hide_hours"]))
    return cards.validate_card({
        "card_id": card_id(f), "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(hide), "desk_version": cards.desk_version(), "writer": writer,
        "model_runs": [],
        "payload": {"kind": "watchdog", "level": f.status, "title": title(f, wcfg),
                    "why": why or wcfg["words"]["why"], "run": f.run, "slot": f.slot,
                    "hide_after_utc": cards.utc_text(hide)}})


def record(run: str, now: datetime, found: list[Finding], extra: dict | None = None) -> dict:
    return {"schema": "watchdog.v1", "run": run, "checked_utc": cards.utc_text(now),
            "findings": [dict(f.as_dict(), key=f.key) for f in found], **(extra or {})}


# ---- the driver (`next`) ---------------------------------------------------------------------------

NEXT_RE = re.compile(r"^w\d{8}T\d{6}Z$")
BATCH = "watchdog_batch.json"


def _root() -> Path:
    return config.ROOT


def _state_path(run: str) -> Path:
    return _root() / settings()["out_dir"] / f"{run}.json"


def load(run: str) -> dict:
    p = _state_path(run)
    if p.is_file():
        return json.loads(p.read_text())
    return {"schema": "watchdog.v1", "run": run, "step": "start", "findings": [], "took_over": None,
            "push": "none", "cards": "none", "records": "none", "notes": []}


def save(st: dict) -> None:
    p = _state_path(st["run"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=1) + "\n")


def _local(t: datetime, wcfg: dict) -> datetime:
    return t.astimezone(ZoneInfo(wcfg["tz"]))


def _clock(t: datetime, wcfg: dict) -> str:
    lt = _local(t, wcfg)
    return f"{(lt.hour % 12) or 12}:{lt.minute:02d} {'am' if lt.hour < 12 else 'pm'}"


def slot_start(f: dict, wcfg: dict) -> datetime | None:
    """The scheduled local time of a daily/weekly slot, as UTC (DST-aware)."""
    e = triage.settings()["runs"].get(f["run"]) or {}
    if e.get("kind") not in ("daily", "weekly"):
        return None
    tz = ZoneInfo(triage.settings()["tz"])
    h, m = (int(x) for x in e["local_time"].split(":"))
    return datetime.combine(date.fromisoformat(f["slot"]), time(h, m), tzinfo=tz).astimezone(timezone.utc)


def takeover_for(found: list[dict], now: datetime, wcfg: dict) -> dict | None:
    """The first missing or stuck slot whose run has a takeover run step and is still inside its limit."""
    for f in found:
        tk = (wcfg["runs"].get(f["run"]) or {}).get("takeover")
        if not tk or f["status"] not in tk.get("when", ("missing", "stuck")):
            continue
        start = slot_start(f, wcfg)
        if start and now - start <= timedelta(minutes=int(tk["until_minutes"])):
            return {"run": f["run"], "slot": f["slot"], "file": tk["run_step"]}
    return None


def takeover_result(tk: dict, started: datetime, session: str | None, wcfg: dict, root: Path | None = None
                    ) -> tuple[str, str]:
    """"""
    root = root or _root()
    rc = wcfg["runs"].get(tk["run"]) or {}
    if not rc.get("state"):
        return ("ok", "session reported done") if session == "done" else ("failed", "session reported failed")
    want = rc["state"]["slot"].format(date=date.fromisoformat(tk["slot"]))
    since = started - timedelta(minutes=2)
    mine = []
    for p in sorted(root.glob(rc["state"]["glob"])):
        try:
            st = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        t = _run_utc(st.get("run", ""))
        if st.get("slot") == want and t is not None and t >= since:
            mine.append(st)
    if not mine:
        return "failed", "the late run left no state (it never claimed the slot)"
    if any(m.get("step") == "done" and m.get("status") == "ok" for m in mine):
        return "ok", ""
    if all(m.get("status") == "skipped" for m in mine):
        note = (mine[-1].get("notes") or ["slot taken"])[-1]
        return "skipped", str(note)[:160]
    last = [m for m in mine if m.get("status") != "skipped"][-1]
    if last.get("step") == "done":
        own = "; it pushed its own failure" if last.get("fail_push") == "sent" else ""
        return "failed", f"{last.get('reason') or 'other'}{own}"
    return "failed", f"stopped at step {last.get('step')}"


def push_line(found: list[dict], took: dict | None, wcfg: dict) -> str | None:
    """One code-worded line for the push-worthy findings (no numbers, places or names)."""
    hits = [f for f in found if f["push"] and not f.get("recheck")]
    if not hits:
        return None
    first = hits[0]
    head = wcfg["words"][first["status"]].format(what=first["what"])
    if len(hits) > 1:
        head += wcfg["words"]["and_more"].format(n=len(hits) - 1)
    if took and took.get("result") == "ok" and took["run"] == first["run"] and took["slot"] == first["slot"]:
        tail = wcfg["words"]["push_rerun"].format(at=took["at"])
    else:
        tail = wcfg["words"]["push_tail"]
    return f"{head}; {tail}"


def apply_takeover(found: list[dict], took: dict, wcfg: dict) -> None:
    """Set the took-over finding's push from what the late run did: a late run that failed and
    sent its own failure push (the afternoon's kville_failed, rule B2) gets no second push; a
    takeover that found the run still going is judged again next hour, unpushed."""
    for f in found:
        if f["run"] != took["run"] or f["slot"] != took["slot"]:
            continue
        if took.get("result") == "failed" and "pushed its own failure" in (took.get("detail") or ""):
            f["push"] = False
        if took.get("result") == "skipped":
            f["push"] = False
            f["recheck"] = True


def _why(f: dict, took: dict | None, wcfg: dict) -> str:
    if took and took["run"] == f["run"] and took["slot"] == f["slot"]:
        key = {"ok": "rerun_ok", "skipped": "rerun_skipped"}.get(took.get("result"), "rerun_failed")
        return wcfg["words"][key].format(at=took["at"])
    return wcfg["briefings"]["why"] if f["run"] in wcfg["briefings"]["runs"] else wcfg["words"]["why"]


def _still(st: dict) -> list[dict]:
    """What the app's desk status names: this run's findings and the ones reported earlier that still hold, once each."""
    now_ = st.get("findings") or []
    keys = {f.get("key") for f in now_}
    return now_ + [f for f in st.get("standing") or [] if f.get("key") not in keys]


def step_start(st: dict, now: datetime, refs) -> None:
    wcfg = settings()
    step_sameday_start(st, now)
    try:
        st["standing"] = [dict(f.as_dict(), key=f.key) for f in check(now, refs, wcfg, standing=True)]
    except Exception as e:  # noqa: BLE001 - the app's status line never breaks the watchdog
        st["notes"].append(f"standing: {type(e).__name__}: {str(e)[:120]}")
    if st.get("early"):      # bb.earlyrun: only the scheduled run judges, takes over and reports other runs
        st.update(checked_utc=cards.utc_text(now), first_today=False, health=[], step="cards", took_over=None)
        return
    found = check(now, refs, wcfg)
    st["findings"] = [dict(f.as_dict(), key=f.key) for f in found]
    st["checked_utc"] = cards.utc_text(now)
    st["first_today"] = _first_today(refs, now, wcfg)
    seen = handled(refs, wcfg)
    st["health"] = [c for c in health(now, refs, _root(), wcfg) if c["key"] not in seen]
    tk = takeover_for(st["findings"], now, wcfg)
    st["step"] = "follow" if tk else "cards"
    st["took_over"] = tk


SAMEDAY = None          # tests set a fake: fn(list of words) -> process; None = this machine's own


def step_sameday_start(st: dict, now: datetime) -> None:
    """Five times a day this hour is one of the same-day numbers' moments (bb.samedayrun): made beside everything else, in a process of its own, because it can wait some
    minutes for the newest HRRR. Never breaks the watchdog; silent while its switches are off (config/sameday.yaml)."""
    if st.get("no_commit") or st.get("early"):
        return
    try:
        from bb import samedaybeside
        st["sameday"] = samedaybeside.start(st["run"], now, _root(), SAMEDAY)
    except Exception as e:  # noqa: BLE001
        st["sameday"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}


def step_sameday_end(st: dict, now: datetime | None = None) -> None:
    """What it did, waited for up to its own limit."""
    if (st.get("sameday") or {}).get("result") != "running":
        return
    try:
        from bb import samedaybeside
        st["sameday"] = samedaybeside.finish(st["sameday"])
    except Exception as e:  # noqa: BLE001
        st["sameday"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}


def _run_utc(run: str) -> datetime | None:
    m = triage.RUN_ID.search(run)
    if not m:
        return None
    return datetime.strptime(m.group(2), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _first_today(refs, now: datetime, wcfg: dict) -> bool:
    today = _local(now, wcfg).date()
    pre = wcfg["out_dir"].rstrip("/") + "/"
    for p in refs.files(MAIN):
        if p.startswith(pre) and p.endswith(".json"):
            t = _run_utc(p[len(pre):-5])
            if t and _local(t, wcfg).date() == today:
                return False
    return True


def step_cards(st: dict, now: datetime) -> dict | None:
    wcfg = settings()
    batch = _root() / "out" / BATCH
    batch.unlink(missing_ok=True)
    took = st.get("took_over")
    for d in st["findings"]:
        f = Finding(d["run"], d["slot"], d["status"], cards.parse_utc(d["due_utc"], "due_utc"), d["what"], d["push"],
                    d.get("detail", ""), d.get("state_run"))
        cards.add_to_batch(batch, card(f, f"wd-{st['run'][1:]}".lower(), now, _why(d, took, wcfg), wcfg))
    for c in st.get("health", []):
        cards.add_to_batch(batch, health_card(c, f"wd-{st['run'][1:]}".lower(), now, wcfg))
    st["step"] = "cards_written"
    if not batch.is_file():
        st["step"] = "decide"
        return None
    return {"do": "write_cards", "batch": str(batch.relative_to(_root())),
            "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then call "
                   "next --cards written (or --cards failed)."}


KVILLE_RUNS = ("afternoon", "ladder")


def push_groups(found: list[dict], took: dict | None, wcfg: dict) -> list[dict]:
    """"""
    hits = [f for f in found if f["push"] and not f.get("recheck")]
    out = []
    for name, sel in (("kville", lambda f: f["run"] in KVILLE_RUNS), ("plans", lambda f: f["run"] == "plans"),
                      ("other", lambda f: f["run"] not in (*KVILLE_RUNS, "plans"))):
        g = [f for f in hits if sel(f)]
        if not g:
            continue
        kind = "watchdog"
        shift = None
        if name == "kville":
            ladder_only = all(f["run"] == "ladder" for f in g)
            kind = "watchdog_ladder" if ladder_only else "watchdog_kville"
            if ladder_only:
                from bb import ladder
                m = re.match(r"ld-(\d{8})-", g[0]["slot"])
                if m:
                    shift = cards.utc_text(ladder.shift_start(datetime.strptime(m.group(1), "%Y%m%d").date())
                                           .astimezone(timezone.utc))
        line = push_line(g, took, wcfg)
        if name == "plans":
            kind, line = "plans_check", wcfg["runs"]["plans"]["push_words"][g[0]["status"]]
        out.append({"kind": kind, "group": name, "keys": [f["key"] for f in g], "line": line,
                    "shift_start": shift})
    return out


def step_decide(st: dict, now: datetime) -> dict | None:
    from bb import pushtable, pushtaps, watchpush as wp
    wcfg = settings()
    if "groups" not in st:
        st["groups"] = push_groups(st["findings"], st.get("took_over"), wcfg)
        st["gi"], st["push_results"] = 0, []
    day = _local(now, wcfg).date()
    while st["gi"] < len(st["groups"]):
        g = st["groups"][st["gi"]]
        if (_root() / "ops" / "PAUSE").exists():
            st["push_results"].append("none (ops/PAUSE exists)")
            st["gi"] += 1
            continue
        mode = wp.mode_of(g["kind"], now=now)
        hist = wp.counted(wp.history(_root()), mode)
        shift = cards.parse_utc(g["shift_start"], "shift_start") if g.get("shift_start") else None
        if g["kind"] == "watchdog_ladder" and shift is None:
            g["kind"] = "watchdog_kville"
        if st.get("taps") is None:
            ok, why = pushtable.check(g["kind"], hist, now, _root(), shift_start=shift)
            if not ok:        # quiet hours or the day's push used: no need to read the app's pause
                st["push_results"].append(f"NO PUSH: {why}")
                st["gi"] += 1
                continue
            st["step"] = "taps"
            return dict(pushtaps.LIST)
        app = pushtaps.load(st["taps"], _root())
        ok, why = pushtable.check(g["kind"], hist, now, _root(), shift_start=shift, appstate=app)
        aid = {"other": "watchdog", "plans": "plans-check"}.get(g["group"], "watchdog-kville") + f"-{day:%Y%m%d}"
        family = pushtable.table()[g["kind"]]["family"]
        push = {"ok": ok, "why": why, "kind": g["kind"], "family": family, "mode": mode, "line": g["line"],
                "alert_id": aid, "local_date": day.isoformat(), "keys": g["keys"]}
        code, msg = wp.record(push, st["run"], now, _root(), do_commit=not st.get("no_commit"))
        st["gi"] += 1
        if code == wp.SENT and msg.startswith("PUSH: "):
            st["alert"] = aid
            st["step"] = "pushed"
            return {"do": "push", "message": f"<routine_summary>{msg[len('PUSH: '):]}</routine_summary>",
                    "status": "proactive", "say": "Call PushNotification once with this message and status, then "
                                                  "call next with --pushed sent (or --pushed failed)."}
        st["push_results"].append(msg)
    if st["push_results"]:
        st["push"] = "; ".join(st["push_results"])
    st["step"] = "records"
    return None


def _claim_findings(st: dict) -> None:
    """"""
    save(st)
    if st.get("no_commit"):
        return
    from bb.dispatchnext import _run as run_mod
    run_mod("commit", ["-m", f"Watchdog {st['run']}: taking over {st['took_over']['run']} "
                             f"{st['took_over']['slot']}", "--branch", "main", "--run", st["run"],
                       "--slot", st["run"], settings()["out_dir"]])


REFRESH = None          # tests and drills may set a fake; None = bb.nowrefresh.run (live runs only, never a rehearsal)
REFRESH_BATCH = "now_refresh_batch.json"
MODELS = None           # tests set a fake: fn(now, root) -> {model: {status, ...}}; None = bb.modelcheck.check


def step_models(st: dict, now: datetime) -> None:
    """Every model pulled when its new run is out (bb.modelcheck"""
    if not (settings().get("model_check") or {}).get("enabled"):
        st["models"] = {"result": "off"}
        return
    fn = MODELS
    if fn is None:
        if st.get("no_commit"):
            st["models"] = {"result": "not run (rehearsal)"}
            return
        from bb import modelcheck

        def fn(t, root):
            return modelcheck.check(t, root)
    try:
        res = fn(now, _root())
    except Exception as e:  # noqa: BLE001 - the model check never breaks the watchdog
        st["models"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return
    from bb import modelcheck
    new = sorted(m for m, r in res.items() if r.get("status") == "new")
    st["models"] = {"result": modelcheck.summary_line(res), "new": new,
                    "status": {m: r.get("status") for m, r in res.items()},
                    "why": {m: str(r.get("detail"))[:200] for m, r in res.items() if r.get("status") in ("gap", "late")}}


OFFICIALS = None        # tests set a fake: fn(now, run) -> {"ok", "path", "lines", "errors"} or {"skipped"}; None = bb.officiallog


def step_officials(st: dict, now: datetime) -> None:
    """Once a day (first run after config/officiallog.yaml daily.after_local), the scoring log"""
    fn = OFFICIALS
    if fn is None:
        if st.get("no_commit"):
            st["officials"] = {"result": "not run (rehearsal)"}
            return
        from bb import officiallog

        def fn(t, run):
            if not officiallog.daily_due(t):
                return {"skipped": "not due"}
            path, n, bad = officiallog.write("daily", run, t, officiallog.logged_places(t))
            return {"ok": True, "path": str(path.relative_to(config.ROOT)), "lines": n, "errors": bad}
    try:
        out = fn(now, st["run"])
    except Exception as e:  # noqa: BLE001 - the scoring log never breaks the watchdog
        st["officials"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return
    st["officials"] = ({"result": "not due"} if out.get("skipped") else
                       {"result": f"{out.get('lines')} line(s), {out.get('errors')} with a gap", "written": True})


OUTSIDE = None          # tests set a fake: fn(now, run) -> {log: {"lines", "errors"}}; None = bb.outsidelog.due_now


def step_outside(st: dict, now: datetime) -> None:
    """The outside yardsticks (bb.outsidelog; step 1 F6): Kalshi's Boston temperature prices every few hours,
    Open-Meteo's default forecast once a day, the WxChallenge station before each contest deadline. Code only,
    nothing on the app; a failure is noted, never the run's."""
    fn = OUTSIDE
    if fn is None:
        if st.get("no_commit"):
            st["outside"] = {"result": "not run (rehearsal)"}
            return
        from bb import outsidelog
        fn = outsidelog.due_now
    try:
        out = fn(now, st["run"])
    except Exception as e:  # noqa: BLE001 - the outside logs never break the watchdog
        st["outside"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return
    if not out:
        st["outside"] = {"result": "not due"}
        return
    st["outside"] = {"result": ", ".join(f"{k} {v.get('lines')} line(s), {v.get('errors')} with a gap"
                                         for k, v in sorted(out.items())), "written": True}


MINUTE = None           # tests set a fake: fn(now, run, appstate=...) -> bb.minutelink.sync's answer


def quiet_card(problem: str, run: str, now: datetime) -> dict:
    """The app's notice while the minute alerts can't be trusted. Each hourly run renews it, so it goes about when the trouble does."""
    return hour_card({"id": "minute-alerts", "title": "Rain and storm alerts may not be reaching you",
                      "why": problem[0].upper() + problem[1:] + ". Your briefings are not affected."}, run, now)


def hour_card(doc: dict, run: str, now: datetime) -> dict:
    c = health_card(doc, run, now, settings())
    until = cards.utc_text(now + timedelta(minutes=90))
    return cards.validate_card({**c, "stale_after_utc": until, "payload": {**c["payload"], "hide_after_utc": until}})


def step_minute(st: dict, now: datetime) -> dict | None:
    """The minute alerts' hourly exchange (bb.minutelink"""
    from bb import minutelink, pushtaps
    fn = MINUTE
    if fn is None and (st.get("no_commit") or not minutelink.cfg().get("host")):
        st["minute_done"] = True
        return None
    if st.get("early"):                     # an early run leaves the exchange to the scheduled one, but may bring a fresh sky
        st["minute_done"] = True
        _minute_batch(st, step_sky(st, now))
        return None
    if st.get("taps") is None:
        st["step"] = "requests_taps"
        return dict(pushtaps.LIST)
    st["minute_done"] = True
    try:
        out = (fn or minutelink.sync)(now, st["run"], appstate=pushtaps.load(st["taps"], _root()))
    except Exception as e:  # noqa: BLE001
        out = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
    card = (out or {}).pop("card", None)
    if out:
        st["minute"] = out
    made = [card] if card else []
    made += [hour_card(n, st["run"], now) for n in (out or {}).pop("notices", None) or []]
    if out and (out.get("problem") or str(out.get("result", "")).startswith("failed")):
        made.append(quiet_card(out.get("problem") or "the hourly check of the minute alerts failed", st["run"], now))
    if out and not str(out.get("result", "")).startswith("failed"):
        made += step_sky(st, now)
    _minute_batch(st, made)
    return None


SKIES = None            # tests set a fake: fn(now, run) -> bb.minutelink.skies' answer


def step_sky(st: dict, now: datetime) -> list[dict]:
    """The live sky's cards (bb.minutelink.skies), from the alert server. A failure is noted; the app keeps the last one, with its age."""
    from bb import minutelink
    if SKIES is None and MINUTE is not None:
        return []                           # a test of the alerts alone
    kept = _root() / minutelink.cfg()["out_dir"] / "sky.json"
    was = kept.read_bytes() if kept.exists() else None
    try:
        got, bad = (SKIES or minutelink.skies)(now, st["run"])
    except Exception as e:  # noqa: BLE001 - a drawing never breaks the watchdog
        got, bad = [], [f"{type(e).__name__}: {str(e)[:80]}"]
    st["sky"] = {"result": f"{len(got)} live sky look(s)" + (", failed: " + "; ".join(bad)[:160] if bad else ""),
                 "written": kept.exists() and kept.read_bytes() != was}
    return got


def _minute_batch(st: dict, made: list[dict]) -> None:
    if not made:
        return
    path = _root() / "out" / "minute_batch.json"
    path.unlink(missing_ok=True)
    for c in made:
        cards.add_to_batch(path, c)
    defer(st, "minute", path)


DAYTRUTH = None         # tests set a fake: fn(now, run) -> [paths written]; None = bb.dayscore and bb.words


def step_daytruth(st: dict, now: datetime) -> None:
    """Once a day, in the hour the Scorecard is written"""
    fn = DAYTRUTH
    try:
        if fn is None:
            from bb import dayscore, placemodels, scoretab, words
            if st.get("no_commit") or not scoretab.due(now, _root()):
                return

            def fn(t, run):
                got = [p for p in (dayscore.write_truth(_root(), t, run), words.write(_root(), t, run)) if p]
                try:
                    got += placemodels.daily(_root(), t, run)
                except Exception as e:  # noqa: BLE001
                    st["placemodels"] = f"failed: {type(e).__name__}: {str(e)[:120]}"
                try:                            # which way a passed storm went, and who called it: NOAA's analyses and an airport
                    from bb import stormscore
                    got += stormscore.update(_root(), t)
                except Exception as e:  # noqa: BLE001
                    st["stormscore"] = f"failed: {type(e).__name__}: {str(e)[:120]}"
                try:                            # Europe's AI model silently beside K-ville's logged numbers (a test; nothing reads it)
                    from bb import kvaifs
                    got += kvaifs.daily(_root(), now, run)
                except Exception as e:  # noqa: BLE001
                    st["kvaifs"] = f"failed: {type(e).__name__}: {str(e)[:120]}"
                return got
        paths = fn(now, st["run"])
    except Exception as e:  # noqa: BLE001 - the scores never break the watchdog
        st["daytruth"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return
    if paths:
        st["daytruth"] = {"result": f"{len(paths)} file(s) written",
                          "written": [str(Path(p).relative_to(_root())) for p in paths]}


RECEIPTS = None         # tests set a fake: fn(now) -> [plan ids changed]; None = bb.receipt.update


def step_receipts(st: dict, now: datetime) -> None:
    """How a trip turned out (bb.receipt; combined plan step 0): once a configured trip has ended, its receipt is
    written and refreshed hourly until every snow report is in. The sweep then puts it on the trip's card. Never
    pushes; a failure is noted, never the run's."""
    fn = RECEIPTS
    if fn is None:
        if st.get("no_commit"):
            return
        from bb import receipt
        fn = receipt.update
    try:
        ch = fn(now)
    except Exception as e:  # noqa: BLE001 - a receipt never breaks the watchdog
        st["receipts"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return
    if ch:
        st["receipts"] = {"result": f"written {', '.join(ch)}", "written": True}


HOUR_BATCH = "hour_batch.json"
PARTS = {"refresh": "refresh", "sweep": "sweep", "dashboard": "dashboard", "minute": "minute"}


def defer(st: dict, key: str, batch: Path) -> None:
    """"""
    st.setdefault("deferred", []).append({"key": key, "batch": str(batch)})
    st.setdefault(PARTS[key], {})["cards"] = "pending"


def merge_deferred(st: dict) -> list[dict]:
    """-> the batches to write: one per writer (a run writes all its cards under its own id, so normally one), split
    where a writer has more than cards.MAX_WRITES. Later parts win on the same document. Each: {"keys", "path"}."""
    groups: dict[str, dict] = {}
    alone = []
    for d in st.get("deferred") or []:
        p = Path(d["batch"])
        if not p.is_file():
            continue
        try:
            b = cards.validate_batch(json.loads(p.read_text()))
        except (ValueError, cards.Invalid, KeyError, TypeError):
            alone.append({"keys": [d["key"]], "path": str(p.relative_to(_root()))})   # written as it is, by itself
            continue
        g = groups.setdefault(b["writer"], {"keys": [], "writes": {}})
        g["keys"].append(d["key"])
        for w in b["writes"]:
            g["writes"].pop(w["doc_id"], None)
            g["writes"][w["doc_id"]] = w
    out = []
    for i, (writer, g) in enumerate(groups.items()):
        ws = list(g["writes"].values())
        for j in range(0, len(ws), cards.MAX_WRITES):
            path = _root() / "out" / (HOUR_BATCH if not out else f"hour_batch_{i}_{j}.json")
            cards.write_json(path, cards.validate_batch({"writer": writer, "writes": ws[j:j + cards.MAX_WRITES]}))
            out.append({"keys": g["keys"], "path": str(path.relative_to(_root()))})
    return out + alone


def step_hour_cards(st: dict, result: str | None) -> dict | None:
    """Write the deferred batches one by one; record each part's result (a part fails if any of its batches did)."""
    h = st.setdefault("hour_cards", {"todo": None, "i": 0, "failed": []})
    if h["todo"] is None:
        h["todo"] = merge_deferred(st)
    elif result is not None:
        if result != "written":
            h["failed"] += h["todo"][h["i"]]["keys"]
        h["i"] += 1
    if h["i"] < len(h["todo"]):
        st["step"] = "hour_cards"
        return {"do": "write_cards", "batch": h["todo"][h["i"]]["path"],
                "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then call "
                       "next --cards written (or --cards failed)."}
    for d in st.get("deferred") or []:
        st[PARTS[d["key"]]]["cards"] = "failed" if d["key"] in h["failed"] else "written"
    st["deferred_done"] = True
    st["step"] = "records"
    step_usercheck(st, [_root() / t["path"] for t in h["todo"]] if not h["failed"] else [])
    return None


WIDGET_IN_REHEARSAL = False      # tests


def step_widget(st: dict, now: datetime) -> dict | None:
    """Step 4 V3: code writes the Home Screen widget's one data file from this hour's records; the session
    publishes that file, unchanged. Off until config widget.url is set; a rehearsal skips it. Never breaks the run."""
    from bb import widgetfeed
    w = st.setdefault("widget", {})
    w["done"] = True
    if (st.get("no_commit") and not WIDGET_IN_REHEARSAL) or not widgetfeed.cfg().get("url"):
        w["result"] = "off"
        return None
    try:
        f = widgetfeed.write(now, _root())
    except Exception as e:  # noqa: BLE001 - the widget keeps its last numbers and shows how old they are
        w["result"] = f"failed: {type(e).__name__}: {str(e)[:120]}"
        widget_record(st, now)
        return None
    st["step"] = "widget"
    return {"do": "publish_widget", "url": widgetfeed.cfg()["url"], "file_path": str(f), "root": str(f.parent),
            "say": "Publish the widget's data file as the run step's `publish_widget` says, then call next "
                   "--widget published (or --widget failed)."}


def widget_record(st: dict, now: datetime) -> None:
    from bb import widgetfeed
    try:
        st["widget"]["written"] = widgetfeed.record(st["run"], now, st["widget"]["result"], _root())
    except Exception as e:  # noqa: BLE001
        st["widget"]["result"] += f"; no record ({type(e).__name__})"


USERCHECK = None        # tests set a fake: fn(run, now, root, batches) -> dict; None = bb.usercheck.run


def step_usercheck(st: dict, batches: list[Path], now: datetime | None = None) -> None:
    """"""
    if st.get("no_commit"):
        return
    fn = USERCHECK
    if fn is None:
        from bb import usercheck
        fn = usercheck.run
    try:
        st["usercheck"] = fn(st["run"], now or datetime.now(timezone.utc), _root(), batches)
    except Exception as e:  # noqa: BLE001
        st["usercheck"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}


def step_refresh(st: dict, now: datetime) -> dict | None:
    """The hourly Now refresh (bb.nowrefresh"""
    st["refresh_done"] = True
    from bb import sameday
    if sameday.on("high") or sameday.on("rain"):          # the day list is written from it a moment later
        step_sameday_end(st)
    step_models(st, now)
    step_officials(st, now)
    step_outside(st, now)
    step_daytruth(st, now)
    step_receipts(st, now)
    if not (settings().get("now_refresh") or {}).get("enabled"):
        st["refresh"] = {"result": "off"}
        return None
    fn = REFRESH
    if fn is None:
        if st.get("no_commit"):
            st["refresh"] = {"result": "not run (rehearsal)"}
            return None
        from bb import nowrefresh
        fn = nowrefresh.run
    try:
        out = fn(now, st["run"], _root(), _root() / "out" / REFRESH_BATCH)
    except Exception as e:  # noqa: BLE001 - the Now refresh never breaks the watchdog
        st["refresh"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return None
    st["refresh"] = dict(out, result="skipped" if out.get("skipped") else
                         "changed" if out.get("changed") else "no change")
    if (settings().get("now_refresh") or {}).get("warning_push", True) and not st.get("early"):
        st["refresh_push"] = {"record": out["record"] if out.get("changed") else None, "i": 0, "results": []}
    if out.get("batch"):
        defer(st, "refresh", _root() / out["batch"])
    return None


def step_refresh_push(st: dict, now: datetime) -> dict | None:
    """What this hour may push (bb.watchpush hourly)"""
    from bb import planpush, pushtaps, watchpush as wp
    rp = st["refresh_push"]
    if "pushes" not in rp:
        try:
            path = _root() / rp["record"] if rp["record"] else None
            rec = json.loads(path.read_text()) if path and path.is_file() else planpush.newest(now, _root())
            due = [] if (_root() / "ops" / "PAUSE").exists() else wp.hourly(rec, wp.history(_root()), now, _root())
            if any(p["ok"] and p["mode"] == "on" for p in due):
                if st.get("taps") is None:
                    st["step"] = "requests_taps"
                    return dict(pushtaps.LIST)
                due = wp.hourly(rec, wp.history(_root()), now, _root(), pushtaps.load(st["taps"], _root()))
            rp["pushes"] = due
        except Exception as e:  # noqa: BLE001 - never breaks the watchdog
            rp["results"].append(f"warning push check failed: {type(e).__name__}: {str(e)[:100]}")
            rp["pushes"] = []
    while rp["i"] < len(rp["pushes"]):
        p = rp["pushes"][rp["i"]]
        rp["i"] += 1
        code, msg = wp.record(p, st["run"], now, _root(), do_commit=not st.get("no_commit"))
        if code == wp.SENT and msg.startswith("PUSH: "):
            rp["alert"] = p["alert_id"]
            st["step"] = "refresh_pushed"
            return {"do": "push", "message": f"<routine_summary>{msg[len('PUSH: '):]}</routine_summary>",
                    "status": "proactive", "say": "Call PushNotification once with this message and status, then "
                                                  "call next with --pushed sent (or --pushed failed)."}
        rp["results"].append(msg)
    rp["done"] = True
    return None


SWEEP = None            # tests set a fake: fn(now, run, root, batch, no_commit) -> dict; None = bb.sweep.run
SWEEP_BATCH = "sweep_batch.json"


def step_sweep(st: dict, now: datetime) -> dict | None:
    """Briefings that always arrive (bb.sweep; level R1 segment 7): settle requests, re-run a missed 7 am
    briefing or a stuck case once, then publish code's own answer; schedule and reliability cards. Never pushes;
    a failure is noted in the closing, never the run's."""
    st["sweep_done"] = True
    if not (settings().get("sweep") or {}).get("enabled"):
        st["sweep"] = {"result": "off"}
        return None
    fn = SWEEP
    if fn is None:
        if st.get("no_commit"):
            st["sweep"] = {"result": "not run (rehearsal)"}
            return None
        from bb import sweep
        def fn(now, run, root, batch, no_commit, findings=None):  # noqa: E306
            return sweep.run(now, run, root, batch, no_commit=no_commit, no_fire=no_commit, findings=findings,
                             act=not st.get("early"))
    try:
        out = fn(now, st["run"], _root(), _root() / "out" / SWEEP_BATCH, bool(st.get("no_commit")),
                 findings=_still(st))
    except Exception as e:  # noqa: BLE001 - the sweep never breaks the watchdog
        st["sweep"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return None
    acts = out.get("actions") or []
    st["sweep"] = {"result": ", ".join(f"{a['action']} {a.get('case')}" + ("" if a.get("ok") else " (failed)")
                                       for a in acts) or "nothing stuck",
                   "settled": out.get("settled") or [], "reliability": out.get("reliability"),
                   "changed": bool(acts or out.get("settled"))}
    if out.get("batch") and Path(out["batch"]).is_file():
        defer(st, "sweep", Path(out["batch"]))      # written with the hour's other cards, in one batch
    return None


REQUESTS_IN_REHEARSAL = False   # tests set True; a rehearsal (--no-commit) otherwise skips the requests check
REQUESTS_DIR = "out/requests"


def step_requests(st: dict, now: datetime) -> dict | None:
    """"""
    try:
        return _step_requests(st, now)
    except Exception as e:  # noqa: BLE001 - never breaks the watchdog
        rq = st.setdefault("requests", {"results": []})
        rq["result"], rq["done"] = f"failed: {type(e).__name__}: {str(e)[:100]}", True
        if st.get("step", "").startswith("requests_"):
            st["step"] = "records"
        return None


def _frame_instant(docs: list[dict], st: dict, now: datetime) -> list[dict]:
    """Chat questions the page answered at once become forecasts the Scorecard can check (bb.chatcast; code only). Its
    own guard: a failure here never holds back a lost-request push."""
    from bb import chatcast
    try:
        return chatcast.from_docs(docs, st["run"], now, _root())
    except Exception as e:  # noqa: BLE001
        return [{"id": "", "why": f"failed: {type(e).__name__}: {str(e)[:100]}"}]


def _plan_found(st: dict, now: datetime) -> list[dict]:
    """"""
    from bb import plans, watchpush as wp
    try:
        told: dict[str, str] = {}
        for h in wp.history(_root()):
            if h.get("kind") == "plan_found" and h.get("status") != "failed":
                at = str(h.get("sent_utc") or h.get("sending_utc") or h.get("shadow_utc") or "")
                told.update({i: max(at, told.get(i, "")) for i in h.get("plans") or []})
        p = plans.ask_push(told, now, _root())
    except Exception as e:  # noqa: BLE001
        st["requests"]["plan_found"] = f"failed: {type(e).__name__}: {str(e)[:100]}"
        return []
    return [{"kind": "plan_found", **p}] if p else []


def _receipts_push(st: dict, now: datetime) -> list[dict]:
    """One push for each trip whose receipt is finished (bb.tripreceipt"""
    from bb import tripreceipt, watchpush as wp
    try:
        told = {h.get("case") for h in wp.history(_root()) if h.get("kind") == "trip_receipt" and h.get("status") != "failed"}
        return [{"kind": "trip_receipt", **p} for p in tripreceipt.pushable(told, now, _root())]
    except Exception as e:  # noqa: BLE001 - never breaks the watchdog
        st["requests"]["trip_receipt"] = f"failed: {type(e).__name__}: {str(e)[:100]}"
        return []


def _step_requests(st: dict, now: datetime) -> dict | None:
    """Requests that didn't come back (step 3 C1"""
    from bb import pushtable, pushtaps, requestwatch as rw, watchpush as wp
    rq = st.setdefault("requests", {"results": []})
    if st.get("early"):
        rq["result"], rq["done"] = "left to the scheduled run", True
        return None
    if "pushes" not in rq:
        if "listing" not in rq:
            if not rw.cfg().get("overdue_push", False):
                rq["result"], rq["done"] = "off", True
                return None
            if st.get("no_commit") and not REQUESTS_IN_REHEARSAL:
                rq["result"], rq["done"] = "not run (rehearsal)", True
                return None
            if (_root() / "ops" / "PAUSE").exists() or pushtable.quiet("request_overdue", now):
                rq["result"], rq["done"] = "skipped (quiet hours or paused)", True
                return None
            st["step"] = "requests_listed"
            return {"do": "list_requests", "out_dir": REQUESTS_DIR,
                    "say": "Read the app's requests as 'Reading a collection' in ops/run-steps/app-tools.md says. Then call next "
                           "--requests listed (or --requests failed if the call failed)."}
        if rq["listing"] != "listed":
            rq["result"], rq["done"] = "requests list failed", True
            return None
        try:
            docs = rw.listing(_root() / REQUESTS_DIR / "requests")
            rq["framed"] = _frame_instant(docs, st, now)
            rq["pushes"] = [{"kind": "request_overdue", "request_id": d["request_id"], "line": rw.message(d)}
                            for d in rw.pushable(docs, now)] + _plan_found(st, now) + _receipts_push(st, now)
        except Exception as e:  # noqa: BLE001 - never breaks the watchdog
            rq["result"], rq["done"] = f"failed: {type(e).__name__}: {str(e)[:100]}", True
            return None
        rq["i"] = 0
        if not rq["pushes"]:
            rq["result"], rq["done"] = "none overdue", True
            return None
    if rq["pushes"] and st.get("taps") is None:      # the app's pause switch, read once per run
        st["step"] = "requests_taps"
        return dict(pushtaps.LIST)
    if st.get("taps") != "listed":
        rq["result"], rq["done"] = f"{len(rq['pushes'])} waiting, not pushed: the app's pause switch couldn't be read", True
        return None
    app = pushtaps.load(st.get("taps"), _root()) if st.get("taps") == "listed" else None
    day = _local(now, settings()).date()
    while rq["i"] < len(rq["pushes"]):
        p = rq["pushes"][rq["i"]]
        rq["i"] += 1
        kind, rid = p["kind"], p.get("request_id")
        try:
            mode = wp.mode_of(kind, now=now)
            hist = wp.counted(wp.history(_root()), mode)
            trip = p.get("plan")
            ok, why = pushtable.check(kind, hist, now, _root(), key=rid or trip, appstate=app)
            push = {"ok": ok, "why": why, "kind": kind, "family": pushtable.table()[kind]["family"],
                    "mode": mode, "line": p["line"], "alert_id": f"request-{rid}" if rid else f"receipt-{trip}-{st['run']}" if trip else f"plan-found-{st['run']}",
                    "local_date": day.isoformat(), **({"request": rid} if rid else {"case": trip} if trip else {"plans": p["plans"]})}
            code, msg = wp.record(push, st["run"], now, _root(), do_commit=not st.get("no_commit"))
        except Exception as e:  # noqa: BLE001
            rq["results"].append(f"{rid or kind}: failed: {type(e).__name__}: {str(e)[:80]}")
            continue
        if code == wp.SENT and msg.startswith("PUSH: "):
            rq["alert"], rq["current"] = push["alert_id"], rid
            st["step"] = "requests_pushed"
            return {"do": "push", "message": f"<routine_summary>{msg[len('PUSH: '):]}</routine_summary>",
                    "status": "proactive", "say": "Call PushNotification once with this message and status, then "
                                                  "call next with --pushed sent (or --pushed failed)."}
        if code == wp.SENT and rid:                  # shadow: recorded, never sent, never again
            rw.mark_pushed({"request_id": p["request_id"]}, st["run"], now, _root())
            rq["marked"] = True
        rq["results"].append(f"{rid or kind}: {msg}")
    rq["result"], rq["done"] = "; ".join(rq["results"])[:240] or "none pushed", True
    return None


DASH_BATCH = "dashboard_batch.json"


CHARTS = None          # tests set a fake: fn(run, now) -> hours cards; None = bb.pictures.build


def step_charts(st: dict, now: datetime) -> dict | None:
    """Step 4 V4: the hour-by-hour charts (bb.pictures), written straight from files, and only the ones drawn from
    other model runs than the app has. Code only, never pushes; a failure is noted and tried again next hour."""
    st["charts_done"] = True
    fn = CHARTS
    if fn is None:
        if st.get("no_commit"):
            st["charts"] = {"result": "not run (rehearsal)"}
            return None

        def fn(run, t):
            from bb import pictures, planpage, watch
            screened = watch.places(t, _root())[0]
            return pictures.build(screened + planpage.own_places(t, _root(), screened), t, run, _root())
    try:
        from bb import pictures
        had = _charts_written(now)
        due = [c for c in fn(st["run"], now) if had.get(c["card_id"]) != pictures.runs_of(c)][:cards.MAX_WRITES]
        docs = pictures.write_files(due, _root())
    except Exception as e:  # noqa: BLE001 - a chart never breaks the watchdog
        st["charts"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return None
    if not docs:
        st["charts"] = {"result": "nothing new"}
        return None
    st["charts"] = {"result": "pending", "runs": {c["card_id"]: pictures.runs_of(c) for c in due}}
    st["step"] = "charts"
    return {"do": "write_files", "docs": docs,
            "say": "Write each file to the app as the run step's `write_files` says (never open or paste a file's "
                   "content), then call next --files written (or --files failed if any write failed)."}


def _charts_written(now: datetime) -> dict[str, str]:
    """{card_id: model runs} from the last day's records whose writes went through."""
    out: dict[str, str] = {}
    since = (now - timedelta(hours=24)).strftime("w%Y%m%dT%H%M%SZ")
    for p in sorted((_root() / settings()["out_dir"]).glob("w*.json")):
        if p.stem >= since:
            try:
                ch = json.loads(p.read_text()).get("charts") or {}
            except (OSError, ValueError):
                continue
            if ch.get("result") == "written":
                out.update(ch["runs"])
    return out


LAND = None            # tests set a fake: fn(run, now) -> bb.land.due's result; None = bb.land.due
COLUMN = None          # tests set a fake: fn(run, now) -> bb.columnrun.bake's result; None = bb.columnrun.bake


def step_column(st: dict, now: datetime) -> dict | None:
    """"""
    st["column_done"] = True
    from bb import columnrun
    if not columnrun.settings().get("enabled"):
        st["column"] = {"result": "off"}
        return None
    fn = COLUMN
    if fn is None:
        if st.get("no_commit"):
            st["column"] = {"result": "not run (rehearsal)"}
            return None
        fn = lambda run, t: columnrun.bake(run, t, log=lambda *a: None)      # noqa: E731
    try:
        res = fn(st["run"], now)
    except Exception as e:  # noqa: BLE001 - the Column never breaks the watchdog
        st["column"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return None
    try:                            # the land under any new place (bb.land), in the same writes as a new sky and before it
        if LAND is not None or COLUMN is None:
            from bb import land
            docs, errs = (LAND or (lambda run, t: land.due(t, _root() / "out" / "land" / run, _root())))(st["run"], now)
            if docs:
                res.update(docs=docs + list(res.get("docs") or []), land=[d["doc_id"] for d in docs])
            if errs:
                res["land_errors"] = errs
    except Exception as e:  # noqa: BLE001 - a drawing never breaks the watchdog
        res["land_errors"] = [f"{type(e).__name__}: {str(e)[:120]}"]
    st["column"] = {"res": res, "wrote": {}, "result": "nothing due" if not res.get("docs") else "baked"}
    if not res.get("docs") and res.get("batch"):        # a re-check only: the card again, with the new checks
        st["column"]["result"] = "re-checked"
        st["column"]["wrote"]["parts"] = "written"      # nothing new to write before the card
        st["step"] = "column_cards"
        return {"do": "write_cards", "batch": str(Path(res["batch"]).relative_to(_root())),
                "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then "
                       "call next --cards written (or --cards failed)."}
    if not res.get("docs"):
        _column_finish(st, now)
        return None
    st["step"] = "column_parts"
    docs = [{"doc_id": d["doc_id"], "file_path": d["file"]} for d in res["docs"]]
    p = _root() / "out" / "scenes.json"                       # what `python -m bb.appdb calls` reads
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(docs, indent=1) + "\n")
    return {"do": "write_scenes", "docs": docs,
            "say": "Write each file to the app as the run step's `write_scenes` says (never open or paste a file's "
                   "content). Then call next --scenes written (or --scenes failed if any write failed)."}


def _column_finish(st: dict, now: datetime) -> None:
    c = st["column"]
    res, wrote = c.get("res") or {}, c.get("wrote") or {}
    names = ", ".join(b["name"] for b in res.get("baked", []))
    if res.get("errors"):
        c["result"] = "failed: " + "; ".join(res["errors"])[:160]
    elif res.get("baked"):
        ok = wrote.get("parts") == "written" and wrote.get("cards") == "written"
        c["result"] = (f"3D sky over {names} on the page" if ok else f"3D sky over {names} not written ({wrote})")
    elif res.get("rechecked"):
        again = ", ".join(r["key"] for r in res["rechecked"])
        c["result"] = (f"3D sky checks updated for {again}" if wrote.get("cards") == "written"
                       else f"3D sky checks for {again} not written")
    if res.get("land") or res.get("land_errors"):
        said = (f"land for {len(res['land'])} new place(s) " + ("on the page" if wrote.get("parts") == "written" else "not written")) if res.get("land") else ""
        said = "; ".join(x for x in (said, "land failed: " + "; ".join(res["land_errors"])[:160] if res.get("land_errors") else "") if x)
        c["result"] = said if c["result"] in ("baked", "nothing due") else f"{c['result']}; {said}"
    if not st.get("no_commit") and (res.get("baked") or res.get("errors") or res.get("rechecked") or res.get("land")):
        from bb import columnrun
        columnrun.record(st["run"], now, res, wrote)
        c["record"] = True
    c.pop("res", None) if not c.get("record") else None
    st["step"] = "records"


STORM = None           # tests set a fake: fn(run, now) -> bb.stormrun.bake's result; None = that command in its own process
_BEGAN = monotonic()      # when this `next` call began (next_instruction sets it)


def _storm(run: str, now: datetime) -> dict:
    """bb.stormrun in its own process, so that a slow or broken read can be cut off and never holds the run's records."""
    from bb import stormrun
    p = subprocess.run([sys.executable, "-m", "bb.stormrun", "bake", "--run", run, "--now", cards.utc_text(now)],
                       cwd=config.ROOT, capture_output=True, text=True, timeout=float(stormrun.settings()["seconds"]))
    if p.returncode:
        raise RuntimeError((p.stderr.strip().splitlines() or ["no reason given"])[-1][:120])
    return json.loads(p.stdout)


def step_storm(st: dict, now: datetime) -> dict | None:
    """"""
    from bb import stormrun
    s = stormrun.settings()
    st["storm_done"] = True
    if not s.get("enabled"):
        st["storm"] = {"result": "off"}
        return None
    if STORM is None and st.get("no_commit"):
        st["storm"] = {"result": "not run (rehearsal)"}
        return None
    if monotonic() - _BEGAN > float(s["late_s"]):
        st["storm"] = {"result": "left for the next hour (this one ran late)"}
        return None
    st["storm"] = {"result": "failed: cut off before it was done"}
    save(st)
    try:
        res = (STORM or _storm)(st["run"], now)
    except subprocess.TimeoutExpired:
        kept = not st.get("no_commit") and stormrun.salvage(st["run"], now, _root())
        st["storm"] = {"result": f"failed: not done in {s['seconds']} seconds" + (" (what it read is kept)" if kept else ""), "record": kept}
        return _storm_save(st)
    except Exception as e:  # noqa: BLE001 - the Storm Table never breaks the watchdog
        st["storm"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return _storm_save(st)
    st["storm"] = {"res": res, "wrote": {}, "result": res["result"]}
    return _storm_next(st)


def _storm_save(st: dict) -> None:
    """The storm's own commit: its record and this run's, which was already pushed once without it."""
    from bb import stormrun
    from bb.dispatchnext import _run as run_mod
    st["step"] = "done"
    save(st)
    if st.get("no_commit"):
        return
    code, _ = run_mod("commit", ["-m", f"Storm table {st['run']}", "--branch", "main", "--run", st["run"], "--slot", st["run"],
                                 *([str(stormrun.RECORDS) + "/"] if st["storm"].get("record") else []), settings()["out_dir"]])
    if code:
        st["storm"]["result"] += f" (its record was not saved: {code})"


def _storm_next(st: dict) -> dict | None:
    """The next thing to write, in an order that never leaves a card pointing at parts that aren't there: the parts, the card,
    then the old parts' deletes. A failed write ends it; the next hour makes the table again."""
    c = st["storm"]
    res, wrote = c["res"], c["wrote"]
    if "failed" not in wrote.values():
        if res.get("docs") and "parts" not in wrote:
            st["step"] = "storm_parts"
            docs = [{"doc_id": d["doc_id"], "file_path": d["file"]} for d in res["docs"]]
            p = _root() / "out" / "scenes.json"                       # what `python -m bb.appdb calls` reads
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(docs, indent=1) + "\n")
            return {"do": "write_scenes", "docs": docs,
                    "say": "Write each file to the app as the run step's `write_scenes` says (never open or paste a file's "
                           "content). Then call next --scenes written (or --scenes failed if any write failed)."}
        if res.get("batch") and "cards" not in wrote:
            st["step"] = "storm_cards"
            return {"do": "write_cards", "batch": str(Path(res["batch"]).relative_to(_root())),
                    "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then "
                           "call next --cards written (or --cards failed)."}
        if res.get("deletes") and "deletes" not in wrote:
            st["step"] = "storm_deletes"
            return {"do": "delete_scenes", "batch": str(Path(res["deletes"]).relative_to(_root())),
                    "say": "Delete the batch's documents as the run step's `delete_scenes` says. Then call next --scenes written (or --scenes failed)."}
    if "failed" in (wrote.get("parts"), wrote.get("cards")):
        c["result"] += " (not written; made again next hour)"
    if not st.get("no_commit"):
        from bb import stormrun
        c["record"] = bool(stormrun.record(res, wrote, _root()))
    c.pop("res")
    st["step"] = "done"
    if c.get("record"):
        _storm_save(st)
    return None


TREND = None           # tests set a fake: fn(run, now) -> bb.stormtrend.bake's result; None = that command in its own process


def _trend(run: str, now: datetime) -> dict:
    from bb import stormtrend
    p = subprocess.run([sys.executable, "-m", "bb.stormtrend", "bake", "--grade", "--run", run, "--now", cards.utc_text(now)],
                       cwd=config.ROOT, capture_output=True, text=True, timeout=float(stormtrend.cfg()["seconds"]))
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[-160:])
    return json.loads(p.stdout)


def step_storm_trend(st: dict, now: datetime) -> dict | None:
    """How each model's main run has moved on the coming storms, and the grades of storms that are over (bb.stormtrend, bb.stormgrade).
    After the Storm Table and before the team's take, which reads it. Code only, never pushes, never breaks the run."""
    from bb import stormrun, stormtrend
    if st.get("stormtrend"):
        return None
    st["stormtrend"] = {"result": "failed: cut off before it was done"}
    if not stormrun.settings()["enabled"] or not stormtrend.cfg()["enabled"] or (TREND is None and st.get("no_commit")):
        st["stormtrend"] = {"result": "not run"}
        return None
    save(st)
    try:
        res = (TREND or _trend)(st["run"], now)
    except subprocess.TimeoutExpired:
        res = {"result": "failed: out of time (the runs it read are kept)", "batch": None, "read": ["?"]}
    except Exception as e:  # noqa: BLE001 - the trend never breaks the watchdog
        st["stormtrend"] = {"result": f"failed: {type(e).__name__}: {str(e)[:120]}"}
        return None
    st["stormtrend"] = {k: v for k, v in res.items() if k != "batch"}
    if res.get("batch"):
        st["step"] = "storm_trend_cards"
        return {"do": "write_cards", "batch": res["batch"], "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then "
                                                                   "call next --cards written (or --cards failed)."}
    if res.get("read") or res.get("graded"):
        _storm_trend_save(st)
    return None


def _storm_trend_save(st: dict) -> None:
    from bb import stormgrade, stormtrend
    from bb.dispatchnext import _run as run_mod
    save(st)
    if st.get("no_commit"):
        return
    paths = [str(p) + "/" for p in (stormtrend.MAIN, stormgrade.OUT) if (_root() / p).is_dir()]
    code, _ = run_mod("commit", ["-m", f"Storm models {st['run']}", "--branch", "main", "--run", st["run"], "--slot", st["run"], *paths, settings()["out_dir"]])
    if code:
        st["stormtrend"]["result"] += f" (not saved: {code})"


def step_storm_team(st: dict, now: datetime, agents: dict[str, str]) -> dict | None:
    """The team's take on each coming storm (bb.stormteam): when the ways have changed, two forecasters read a brief code wrote and pick
    the way they expect; code checks the words (one resume each) and writes the card. The run's very last step, after its records and the
    Storm Table are saved. Never pushes, never breaks the run."""
    from bb import stormteam as T
    d, root = st.setdefault("stormteam", {"state": "none", "seats": {}, "problems": {}}), _root()
    try:
        if d["state"] == "none":
            rec = None if st.get("no_commit") else T.due(now, root)
            if rec is None:
                d["state"] = "not due"
                return None
            d["briefs"] = T.write_briefs(st["run"], now, rec, root)
            d["state"] = "spawned"
            models = T.settings()["models"]
            return {"do": "spawn", "seats": [{"seat": k, "brief": b, "model": models[k]} for k, b in d["briefs"].items()],
                    "say": "Spawn each listed seat at the same time: one Agent call each, subagent_type = its seat, prompt = its brief path only, "
                           "model as printed. Wait for them all, then call next with --agent SEAT=AGENT_ID for each. Leave out one that couldn't start."}
        if d["state"] in ("spawned", "resumed"):
            d["seats"] |= {k: v for k, v in agents.items() if k in d["briefs"]}
            got, again = {}, []
            for seat, aid in d["seats"].items():
                got[seat], probs = T.from_agent(st["run"], seat, aid, root)
                d["problems"][seat] = probs
                if probs and d["state"] == "spawned":
                    again.append({"seat": seat, "agent_id": aid, "message": T.RESUME.format(problems="; ".join(probs)[:800])})
            if again:
                d["state"] = "resumed"
                return {"do": "resume", "seats": again,
                        "say": "SendMessage each listed agent its message, wait for their replies, then call next with --agent SEAT=AGENT_ID for each."}
            doc = T.keep(st["run"], now, got, d["seats"], root)
            batch = T.write_batch(st["run"], doc, now, root)
            if batch:
                d["state"], st["step"] = "said", "storm_team_cards"
                return {"do": "write_cards", "batch": batch, "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then "
                                                                    "call next --cards written (or --cards failed)."}
            d["state"] = "nothing usable"
            _storm_team_save(st)
    except Exception as e:  # noqa: BLE001 - the team's words never break the watchdog
        d.update(state="failed", error=f"{type(e).__name__}: {str(e)[:120]}")
    return None


def _storm_team_save(st: dict) -> None:
    from bb import stormteam as T
    from bb.dispatchnext import _run as run_mod
    st["step"] = "done"
    save(st)
    if st.get("no_commit"):
        return
    code, _ = run_mod("commit", ["-m", f"Storm team {st['run']}", "--branch", "main", "--run", st["run"], "--slot", st["run"],
                                 str(T.TAKES) + "/", str(T.BRIEFS) + "/", settings()["out_dir"]])
    if code:
        st["stormteam"]["error"] = f"not saved: {code}"


def step_dashboard(st: dict, now: datetime, agents: dict[str, str]) -> dict | None:
    """The Dashboard Editor (bb.dashboard"""
    from bb import dashboard
    d = st.setdefault("dashboard", {"state": "none"})
    root = _root()
    batch = root / "out" / DASH_BATCH
    sweep_batch = root / "out" / SWEEP_BATCH
    try:
        if d["state"] == "none":
            if st.get("no_commit") or not dashboard.due(now, root):     # rehearsals skip it, as the refresh
                d["state"] = "skipped"
                return None
            seat_ready = (root / ".claude" / "agents" / f"{dashboard.SEAT}.md").is_file()
            held = dashboard.held_top(now, root, sweep_batch) if seat_ready else None
            if held is not None:     # step 3 Q0: nothing it reads changed; its last words stand (no agent)
                top = held
                d.update(state="held", held_from=held["held_from"])
                seat_ready = False
            if seat_ready:
                path = dashboard.write_brief(st["run"], now, root, sweep_batch)
                d.update(state="spawned", brief=str(path.relative_to(root)))
                return {"do": "spawn", "seats": [{"seat": dashboard.SEAT, "brief": d["brief"],
                                                  "model": dashboard.settings()["model"]}],
                        "say": "Spawn the Dashboard Editor: one Agent call, subagent_type dashboard-editor, prompt = "
                               "its brief path only, model sonnet. Wait for it, then call next with "
                               "--agent dashboard-editor=AGENT_ID."}
            if held is None:
                top = dashboard.fallback_top(now, root, sweep_batch)
                d["state"] = "code"
        elif d["state"] in ("spawned", "resumed"):
            aid = agents.get(dashboard.SEAT) or d.get("agent_id")
            top, probs = dashboard.from_agent(st["run"], aid) if aid else (None, ["the seat was not spawned"])
            d["agent_id"] = aid
            if top is None and d["state"] == "spawned" and aid:
                d.update(state="resumed", problems=probs)
                try:                                    # the second try is happening anyway: the plans' words get theirs too
                    more = dashboard.plan_problems(st["run"], aid, root)
                except Exception:  # noqa: BLE001
                    more = []
                return {"do": "resume", "seats": [{"seat": dashboard.SEAT, "agent_id": aid,
                                                   "message": dashboard.RESUME.format(problems="; ".join(probs)[:800] + ("; and in plans: " + "; ".join(more)[:600] if more else ""))}],
                        "say": "SendMessage the Dashboard Editor its message, wait for its reply, then call next "
                               f"with --agent dashboard-editor={aid}."}
            if top is None:
                d["problems"] = probs
                top = dashboard.fallback_top(now, root, sweep_batch)
            d["state"] = "editor" if top.get("by") == "editor" else "code"
            if d["state"] == "editor":
                dashboard.keep_top(top, now, root, sweep_batch)
        else:
            return None
        batch.unlink(missing_ok=True)
        cards.add_to_batch(batch, dashboard.card(st["run"], now, top, st["run"]))
        if d["state"] in ("editor", "code") and d.get("agent_id"):       # its words on each plan's own page (bb.planpage)
            try:
                pages, d["plan_problems"] = dashboard.plan_cards(st["run"], d["agent_id"], now, root, sweep_batch)
                for c in pages:
                    cards.add_to_batch(batch, c)
                d["plans_worded"] = len(pages)
            except Exception as e:  # noqa: BLE001 - code's words are already on those pages
                d["plan_problems"] = [f"{type(e).__name__}: {str(e)[:120]}"]
        d["headline"] = top["headline"]
        defer(st, "dashboard", batch)
        return None
    except Exception as e:  # noqa: BLE001 - the Dashboard never breaks the watchdog
        d.update(state="failed", error=f"{type(e).__name__}: {str(e)[:120]}")
        return None


def app_writes(st: dict) -> list[str]:
    """How this run's writes to the app went ("written" | "failed"), one per part that had something to write."""
    got = [(st.get(k) or {}).get("cards") for k in sorted(set(PARTS.values()))]
    got.append(((st.get("column") or {}).get("wrote") or {}).get("cards"))
    got.append(st.get("cards"))
    return [g for g in got if g in ("written", "failed")]


def app_frozen(st: dict) -> bool | None:
    """True when the run had cards to write and none reached the app"""
    got = app_writes(st)
    return None if not got else "written" not in got


def last_good_write(run: str, root: Path) -> tuple[int, datetime | None]:
    """Looking back from this run: (failed runs in a row before it, when the app last took a card)."""
    failed = 0
    for p in sorted((root / settings()["out_dir"]).glob("w*.json"), reverse=True):
        if p.stem >= run:
            continue
        try:
            fr = app_frozen(json.loads(p.read_text()))
        except (OSError, ValueError, AttributeError):
            continue
        if fr is False:
            return failed, _run_utc(p.stem)
        failed += fr is True
    return failed, None


def step_frozen(st: dict, now: datetime) -> dict | None:
    """"""
    st["frozen_done"] = True
    if not app_frozen(st):
        return None
    st["cards"] = "failed"
    before, good = last_good_write(st["run"], _root())
    what = settings()["app"]["what"]
    st["findings"].append({"run": "app", "slot": st["run"], "key": f"app:{st['run']}", "status": "failed", "push": before > 0,
                           "due_utc": cards.utc_text(now), "what": what, "state_run": st["run"],
                           "detail": f"no card reached the app, {before + 1} run(s) in a row"})
    if not before or st.get("early"):
        return None
    try:
        from bb import pushtable, pushtaps, watchpush as wp
        kind, day = "app_frozen", _local(now, settings()).date()
        mode = wp.mode_of(kind, now=now)
        app = pushtaps.load("listed", _root()) if st.get("taps") == "listed" else None
        ok, why = pushtable.check(kind, wp.counted(wp.history(_root()), mode), now, _root(), appstate=app)
        words = settings()["app"]
        since = _clock(good, settings()) if good else ""
        if good and _local(good, settings()).date() != day:
            since += f" on {_local(good, settings()):%A}"
        line = words["push"].format(since=since) if good else words["push_no_time"]
        code, msg = wp.record({"ok": ok, "why": why, "kind": kind, "family": pushtable.table()[kind]["family"], "mode": mode,
                               "line": line, "alert_id": f"app-frozen-{day:%Y%m%d}", "local_date": day.isoformat()},
                              st["run"], now, _root(), do_commit=not st.get("no_commit"))
    except Exception as e:  # noqa: BLE001 - never loses the run's records
        st["frozen"] = f"push check failed: {type(e).__name__}: {str(e)[:120]}"
        return None
    if code == wp.SENT and msg.startswith("PUSH: "):
        st["frozen_alert"] = f"app-frozen-{day:%Y%m%d}"
        st["step"] = "frozen_pushed"
        return {"do": "push", "message": f"<routine_summary>{msg[len('PUSH: '):]}</routine_summary>",
                "status": "proactive", "say": "Call PushNotification once with this message and status, then "
                                              "call next with --pushed sent (or --pushed failed)."}
    st["frozen"] = msg
    return None


def step_records(st: dict) -> None:
    st["step"] = "done"
    step_sameday_end(st)
    rr = (st.get("refresh") or {}).get("record")
    sw = (st.get("sweep") or {}).get("changed")
    mn = (st.get("models") or {}).get("new")
    ol = (st.get("officials") or {}).get("written")
    rc = (st.get("receipts") or {}).get("written")
    ou = (st.get("outside") or {}).get("written")
    dt = (st.get("daytruth") or {}).get("written")
    cr = (st.get("column") or {}).get("record")
    rm = (st.get("requests") or {}).get("marked")
    mi = (st.get("minute") or {}).get("written") or (st.get("sky") or {}).get("written")
    wi = (st.get("widget") or {}).get("written")
    ch = (st.get("charts") or {}).get("runs")
    cf = (st.get("requests") or {}).get("framed")
    if not rm and not mi and not wi and not cf and not st["findings"] and not st.get("health") and not st.get("first_today") and not rr \
            and not sw and not mn and not ol and not rc and not ou and not dt and not cr and not ch:
        st["records"] = "none needed (all due runs present)"
        return
    save(st)
    if st.get("no_commit"):
        st["records"] = "not committed (rehearsal)"
        return
    from bb.dispatchnext import _run as run_mod
    run_mod("usage", ["snapshot"])     # 5.2 shadow week: the watchdog's own cost (S7), committed with its records
    paths = [settings()["out_dir"], "alerts/", "ops/runs/usage/"] + (["watch/refresh/", "answers/"] if rr else []) + (["watch/models/"] if mn else []) \
        + (["ops/runs/sweep/", "cases/", "requests/", "memory/"] if sw else ["cases/", "requests/"] if cf else []) \
        + (["ops/runs/dashboard/"] if (st.get("dashboard") or {}).get("brief") or (st.get("dashboard") or {}).get("state") == "held" else []) \
        + ([config.load("officiallog")["out_dir"] + "/"] if ol else []) \
        + ([config.load("receipts")["out_dir"] + "/"] if rc else []) \
        + ([config.load("outsidelog")["out_dir"] + "/"] if ou else []) \
        + (dt or []) \
        + (["ops/runs/column/"] if cr else []) \
        + (["ops/runs/requests/"] if rm else []) \
        + ([config.load("minuteserver")["out_dir"] + "/"] if mi else []) \
        + ([config.load("widget")["out_dir"] + "/"] if wi else []) \
        + (["ops/runs/usercheck/"] if (st.get("usercheck") or {}).get("record") else [])
    code, out = run_mod("commit", ["-m", f"Watchdog {st['run']}: {len(st['findings'])} finding(s)"
                                   + (" + Now refresh" if rr else "") + (f" + models {','.join(mn)}" if mn else "") + (" + official log" if ol else "") + (" + receipt" if rc else "") + (" + outside logs" if ou else "") + (" + 3D sky" if cr else "") + (" + lost-request push" if rm else ""),
                                   "--branch",
                                   "main", "--run", st["run"], "--slot", st["run"], *paths])
    st["records"] = "pushed" if code == 0 else f"failed ({code})"


def _refresh_note(st: dict) -> str:
    r, w = st.get("refresh"), st.get("sweep")
    out = ""
    m = st.get("models")
    if m:
        out += f" · {m.get('result')}"
    o = st.get("officials") or {}
    if o.get("written") or str(o.get("result", "")).startswith("failed"):
        out += f" · official log: {o['result']}"
    ou = st.get("outside") or {}
    if ou.get("written") or str(ou.get("result", "")).startswith("failed"):
        out += f" · outside logs: {ou['result']}"
    if st.get("receipts"):
        out += f" · receipt: {st['receipts']['result']}"
    if st.get("sameday"):
        out += f" · today's numbers: {st['sameday']['result']}"
    mi = st.get("minute") or {}
    if mi.get("written") or mi.get("problem") or str(mi.get("result", "")).startswith("failed"):
        out += f" · minute alerts: {mi['result']}" + (f" ({mi['problem']})" if mi.get("problem") else "")
    if "failed" in str((st.get("sky") or {}).get("result", "")):
        out += f" · live sky: {st['sky']['result']}"
    wi = str((st.get("widget") or {}).get("result", ""))
    if wi.startswith("failed"):
        out += f" · widget: {wi}"
    if r:
        out += f" · now: {r.get('result')}" + (f", cards {r['cards']}" if r.get("cards") else "")
    rp = st.get("refresh_push") or {}
    if rp.get("results"):
        out += " · warning push: " + "; ".join(rp["results"])[:200]
    if w:
        out += f" · sweep: {w.get('result')}" + (f", settled {len(w['settled'])}" if w.get("settled") else "")
    rq = st.get("requests") or {}
    if rq.get("result") not in (None, "off", "not run (rehearsal)", "none overdue", "skipped (quiet hours or paused)", "left to the scheduled run"):
        out += f" · requests: {rq['result']}"
    col = st.get("column") or {}
    if col.get("result") not in (None, "off", "nothing due", "not run (rehearsal)"):
        out += f" · 3D sky: {col['result']}"
    so = st.get("storm") or {}
    if so.get("result") not in (None, "off", "nothing due", "not run (rehearsal)", "in the air", "no storm in reach"):
        out += f" · storm table: {so['result']}"
    tr = st.get("stormtrend") or {}
    if tr.get("result") not in (None, "not run", "in the air", "no storm on the page", "nothing new", "no runs to compare yet"):
        out += f" · storm models: {tr['result']}"
    tm = st.get("stormteam") or {}
    if tm.get("state") not in (None, "none", "not due"):
        out += f" · storm team: {tm['state']}" + (f" ({tm['error']})" if tm.get("error") else "")
    uc = st.get("usercheck") or {}
    if uc.get("result") not in (None, "clean", "off", "no listing"):
        out += f" · as he'd see it: {uc['result']}" + (" (quiet week)" if uc.get("quiet") else "")
    hc = st.get("charts") or {}
    if str(hc.get("result", "")).startswith(("written", "failed")):
        out += f" · hour charts: {hc['result']}"
    d = st.get("dashboard") or {}
    if d.get("state") not in (None, "none", "skipped"):
        out += f" · dashboard: {d['state']}" + (f" ({d['error']})" if d.get("error") else "")
    return out


def closing(st: dict) -> str:
    notes = "".join(f" · {c['title']}" for c in st.get("health", [])) + _refresh_note(st)
    if not st["findings"]:
        return f"{st['run']}: all due runs present{notes} · cards: {st['cards']} · records: {st['records']}"
    names = "; ".join(f"{f['run']} {f['slot']} {f['status']}" for f in st["findings"])
    tk = st.get("took_over")
    took = f" · took over {tk['run']} {tk['slot']}: {tk.get('result')}" + \
        (f" ({tk['detail']})" if tk and tk.get("detail") else "") if tk else ""
    return f"{st['run']}: {names}{took} · cards: {st['cards']} · push: {st['push']}" + \
        (f" · app not updating: {st['frozen']}" if st.get("frozen") else "") + f" · records: {st['records']}"


def _part(st: dict) -> str:
    """The first of the hour's parts that isn't over yet."""
    if not st.get("refresh_done"):
        return "refresh"
    if st.get("refresh_push") and not st["refresh_push"].get("done"):
        return "refresh_push"
    if not st.get("sweep_done"):
        return "sweep"
    if not (st.get("requests") or {}).get("done"):
        return "requests"
    if not st.get("minute_done"):
        return "minute"
    if not st.get("column_done"):
        return "column"
    if (st.get("dashboard") or {}).get("state") in (None, "none", "spawned", "resumed"):
        return "dashboard"
    if st.get("deferred") and not st.get("deferred_done"):
        return "hour_cards"
    if not st.get("charts_done"):
        return "charts"
    if not (st.get("widget") or {}).get("done"):
        return "widget"
    return "frozen" if not st.get("frozen_done") else "records"


def _next_part(st: dict, part: str, clock: datetime, agents: dict[str, str]) -> dict | None:
    if part == "dashboard":
        ins = step_dashboard(st, clock, agents)
        if ins is None and (st.get("dashboard") or {}).get("state") in ("none", "spawned", "resumed"):
            st["dashboard"]["state"] = "failed"
        return ins
    if part == "hour_cards":
        return step_hour_cards(st, None)
    if part == "records":
        step_records(st)
        st["step"] = "storm"
        return None
    return {"refresh": step_refresh, "refresh_push": step_refresh_push, "sweep": step_sweep, "requests": step_requests,
            "minute": step_minute, "column": step_column, "charts": step_charts, "widget": step_widget,
            "frozen": step_frozen}[part](st, clock)


def _skip_part(st: dict, part: str, e: BaseException) -> None:
    """A part that broke is over, says so in the closing line, and the hour goes on with the next one (JC-FD-1: a missing password
    ended the whole run, and with it every card of that hour)."""
    said = f"failed: {type(e).__name__}: {str(e)[:120]}"
    st["step"] = "records"
    if part in ("refresh", "sweep", "minute", "column", "charts"):
        st[f"{part}_done"] = True
        st.setdefault(part, {}).setdefault("result", said)
    elif part in ("refresh_push", "requests", "widget"):
        d = st.setdefault(part, {})
        d["done"] = True
        d.setdefault("results", []).append(said)
        d.setdefault("result", said)
    elif part == "dashboard":
        st.setdefault("dashboard", {}).update(state="failed", result=said)
    elif part == "hour_cards":
        for d in st.get("deferred") or []:
            st[PARTS[d["key"]]]["cards"] = "failed"
        st["deferred_done"] = True
    elif part == "frozen":
        st["frozen_done"] = True
    else:
        st["records"], st["step"] = said, "storm"
    st["notes"].append(f"{part.replace('_', ' ')} {said}")


def next_instruction(run: str, *, took_over: str | None = None, taps: str | None = None,
                     cards_result: str | None = None, pushed: str | None = None, now: datetime | None = None,
                     no_commit: bool = False, refs=None, agents: dict[str, str] | None = None,
                     scenes: str | None = None, requests_listed: str | None = None,
                     widget: str | None = None, files: str | None = None) -> dict:
    st = load(run)
    st["no_commit"] = st.get("no_commit") or no_commit
    clock = now or datetime.now(timezone.utc)
    global _BEGAN
    _BEGAN = monotonic()
    for _ in range(24):
        s = st["step"]
        ins = None
        if s == "start":
            step_start(st, clock, refs if refs is not None else _refs(no_fetch=False))
        elif s == "follow":
            if st.get("followed"):
                wcfg = settings()
                tk = st["took_over"]
                tk["session"] = took_over if took_over in ("done", "failed") else "failed"
                tk["result"], tk["detail"] = takeover_result(
                    tk, _run_utc(st["run"]) or clock, tk["session"], wcfg)
                tk["at"] = _clock(clock, wcfg)
                apply_takeover(st["findings"], tk, wcfg)
                st["step"] = "cards"
            else:
                st["followed"] = True
                tk = st["took_over"]
                _claim_findings(st)
                ins = {"do": "follow", "file": tk["file"], "takes_over": f"{tk['run']} {tk['slot']}",
                       "say": "Read the file and do its numbered steps exactly, as that run would (its "
                              "'Writing cards to the app' too). Where it says to reply or stop, do not reply: "
                              "call next again adding --took-over done if its driver printed done (or its last "
                              "step finished), else --took-over failed."}
        elif s == "cards":
            ins = step_cards(st, clock)
        elif s == "cards_written":
            st["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            st["step"] = "decide"
        elif s == "decide":
            try:
                ins = step_decide(st, clock)
            except Exception as e:  # noqa: BLE001 - a broken push table (config) never hides the cards
                st["push"] = f"push check failed: {type(e).__name__}: {str(e)[:120]}"
                st["step"] = "records"
        elif s == "taps":
            st["taps"] = "listed" if taps == "listed" else "failed"
            taps = None
            st["step"] = "decide"
        elif s == "refresh_pushed":
            from bb import watchpush as wp
            res = pushed if pushed in ("sent", "failed") else "failed"
            pushed = None
            rp = st["refresh_push"]
            wp.done(st["run"], rp["alert"], res, clock, _root(), do_commit=not st.get("no_commit"))
            rp["results"].append(f"{rp['alert']}: {res}")
            st["step"] = "records"
        elif s == "requests_listed":
            st["requests"]["listing"] = "listed" if requests_listed == "listed" else "failed"
            requests_listed = None
            st["step"] = "records"
        elif s == "requests_taps":
            st["taps"] = "listed" if taps == "listed" else "failed"
            taps = None
            st["step"] = "records"
        elif s == "requests_pushed":
            from bb import requestwatch as rw, watchpush as wp
            res = pushed if pushed in ("sent", "failed") else "failed"
            pushed = None
            rq = st["requests"]
            wp.done(st["run"], rq["alert"], res, clock, _root(), do_commit=not st.get("no_commit"))
            if rq["current"]:
                rw.mark_pushed({"request_id": rq["current"]}, st["run"], clock, _root())   # never again, sent or not
                rq["marked"] = True
            rq["results"].append(f"{rq['alert']}: {res}")
            st["step"] = "records"
        elif s == "pushed":
            from bb import watchpush as wp
            res = pushed if pushed in ("sent", "failed") else "failed"
            pushed = None
            code, _ = wp.done(st["run"], st["alert"], res, clock, _root(), do_commit=not st.get("no_commit"))
            st.setdefault("push_results", []).append(f"{st['alert']}: {res}")
            st["step"] = "decide"
        elif s == "records":
            part = _part(st)
            try:
                ins = _next_part(st, part, clock, agents or {})
            except (Exception, SystemExit) as e:  # noqa: BLE001 - one broken part never takes the rest of the hour with it
                _skip_part(st, part, e)
        elif s == "storm":
            if not st.get("storm_done"):
                ins = step_storm(st, clock)
            if ins is None:
                st["step"] = "storm_trend"
        elif s == "storm_trend":
            ins = step_storm_trend(st, clock)
            if ins is None:
                st["step"] = "storm_team"
        elif s == "storm_trend_cards":
            from bb import stormtrend
            st["stormtrend"]["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            if st["stormtrend"]["cards"] == "written" and not st.get("no_commit"):
                stormtrend.written(st["run"], _root())
            _storm_trend_save(st)
            st["step"] = "storm_team"
        elif s == "storm_team":
            ins = step_storm_team(st, clock, agents or {})
            if ins is None:
                st["step"] = "done"
        elif s == "storm_team_cards":
            st["stormteam"]["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            _storm_team_save(st)
        elif s == "frozen_pushed":
            from bb import watchpush as wp
            res = pushed if pushed in ("sent", "failed") else "failed"
            pushed = None
            wp.done(st["run"], st["frozen_alert"], res, clock, _root(), do_commit=not st.get("no_commit"))
            st["frozen"] = f"{st['frozen_alert']}: {res}"
            st["step"] = "records"
        elif s == "widget":
            st["widget"]["result"] = "published" if widget == "published" else "failed: the publish call failed"
            widget = None
            widget_record(st, clock)
            st["step"] = "records"
        elif s == "charts":
            st["charts"]["result"] = "written" if files == "written" else "failed"
            files = None
            st["step"] = "records"
        elif s == "hour_cards":
            ins = step_hour_cards(st, cards_result if cards_result in ("written", "failed") else "failed")
            cards_result = None
        elif s == "refresh_cards":
            st["refresh"]["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            st["step"] = "records"
        elif s == "dashboard_cards":
            st["dashboard"]["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            st["step"] = "records"
        elif s == "column_parts":
            c = st["column"]
            c["wrote"]["parts"] = "written" if scenes == "written" else "failed"
            scenes = None
            res = c.get("res") or {}
            if (c["wrote"]["parts"] == "written" or (res.get("land") and not res.get("baked"))) and res.get("batch"):      # new land isn't part of the card: only a new sky's own parts hold it
                st["step"] = "column_cards"
                ins = {"do": "write_cards", "batch": str(Path(c["res"]["batch"]).relative_to(_root())),
                       "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then "
                              "call next --cards written (or --cards failed)."}
            else:
                _column_finish(st, clock)
        elif s == "column_cards":
            c = st["column"]
            c["wrote"]["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            if c["wrote"]["cards"] == "written" and (c.get("res") or {}).get("deletes"):
                st["step"] = "column_deletes"
                ins = {"do": "delete_scenes", "batch": str(Path(c["res"]["deletes"]).relative_to(_root())),
                       "say": "Delete the batch's documents as the run step's `delete_scenes` says. Then call next --scenes written (or --scenes failed)."}
            else:
                _column_finish(st, clock)
        elif s == "column_deletes":
            st["column"]["wrote"]["deletes"] = "written" if scenes == "written" else "failed"
            scenes = None
            _column_finish(st, clock)
        elif s in ("storm_parts", "storm_cards", "storm_deletes"):
            said = cards_result if s == "storm_cards" else scenes
            st["storm"]["wrote"][s.removeprefix("storm_")] = "written" if said == "written" else "failed"
            cards_result = scenes = None
            ins = _storm_next(st)
            if ins is None:
                st["step"] = "storm_trend"
        elif s == "sweep_cards":
            st["sweep"]["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            st["step"] = "records"
        elif s == "done":
            ins = {"do": "done", "closing": closing(st), "say": "The run is over. Reply with `closing` exactly."}
        if ins is not None:
            st["last"] = ins["do"]
            save(st)
            return ins
    save(st)
    raise RuntimeError("watchdog driver looped without an instruction")


# ---- CLI -------------------------------------------------------------------------------------------

def _refs(no_fetch: bool):
    refs = triage.GitRefs()
    if not no_fetch:   # pragma: no cover - network
        refs.fetch(sorted({r["ref"] for r in triage.settings()["runs"].values()}))
    return refs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.watchdog", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--now")
    c.add_argument("--no-fetch", action="store_true")
    c.add_argument("--json", action="store_true")
    n = sub.add_parser("next")
    n.add_argument("--run", required=True)
    n.add_argument("--took-over", choices=["done", "failed"])
    n.add_argument("--taps", choices=["listed", "failed"])
    n.add_argument("--cards", choices=["written", "failed"])
    n.add_argument("--pushed", choices=["sent", "failed"])
    n.add_argument("--scenes", choices=["written", "failed"], help="the Column's scene parts (or deletes) written")
    n.add_argument("--requests", choices=["listed", "failed"], help="the app's requests collection listed")
    n.add_argument("--widget", choices=["published", "failed"], help="the Home Screen widget's data file published")
    n.add_argument("--files", choices=["written", "failed"], help="the hour-by-hour charts written from their files")
    n.add_argument("--agent", action="append", default=[], help="SEAT=AGENT_ID (the Dashboard Editor)")
    n.add_argument("--now")
    n.add_argument("--no-commit", action="store_true")
    n.add_argument("--no-fetch", action="store_true")
    n.add_argument("--live-refresh", action="store_true",
                   help="with --no-commit: still run the model check and Now refresh for real (a practice run; nothing "
                        "is committed)")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(timezone.utc)
    if a.cmd == "next":
        global REFRESH, MODELS
        if a.live_refresh and REFRESH is None:
            from bb import nowrefresh
            REFRESH = nowrefresh.run
        if a.live_refresh and MODELS is None:          # the model check too (records stay uncommitted)
            from bb import modelcheck
            MODELS = lambda t, r: modelcheck.check(t, r)      # noqa: E731
        if not NEXT_RE.match(a.run):
            print(json.dumps({"ok": False, "error": f"run id {a.run!r} is not wYYYYMMDDTHHMMSSZ"}))
            return 1
        st = load(a.run)
        if st["step"] == "start" and not (st.get("early") or a.now or a.no_fetch or a.no_commit):
            from bb import earlyrun
            earlyrun.wait_clear()
        ins = next_instruction(a.run, took_over=a.took_over, taps=a.taps, cards_result=a.cards, pushed=a.pushed,
                               scenes=a.scenes, requests_listed=a.requests, widget=a.widget, files=a.files,
                               now=now if a.now else None, no_commit=a.no_commit,
                               refs=_refs(a.no_fetch) if load(a.run)["step"] == "start" else None,
                               agents=dict(x.split("=", 1) for x in a.agent if "=" in x))
        print(json.dumps(ins, indent=1))
        return 0
    found = check(now, _refs(a.no_fetch))
    if a.json:
        print(json.dumps([f.as_dict() for f in found], indent=1))
    else:
        for f in found:
            print(f"{f.status:8} {f.run:10} {f.slot:18} {title(f)} ({f.detail})")
        if not found:
            print("all due runs present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
