"""`python -m bb.morningnext`: code runs the 7:12 am morning run (level 4.5 segment 7; Product Document
section 24 table, `dispatch-morning`: "Snapshots, Standing Watch screen, plan re-checks, open cases").

The run step (ops/run-steps/dispatch-morning.md) calls this until it prints `done`, doing exactly the
one thing each call asks, as the afternoon driver (bb/dispatchnext.py, rule B1):

    python -m bb.morningnext --run RUN [--cards written|failed] [--pushed sent|failed]
                             [--now UTC] [--no-commit]

The sequence: slot and claim (`dm-YYYYMMDD`, takeover after 20 minutes as B4); snapshots for the
home base and plans (`bb.snapshot`); the screen (`bb.watch`); the Now tab cards (`bb.watchcards` plus
the footer start card); the push decision (`bb.watchpush`: shadow records, or real pushes one at a
time); records to main; the final footer card. Nothing here is K-ville's: a failure turns the footer
red and names itself in the closing line; it never pushes (failure pushes for this slot are the 5.1
watchdog's). Exit 0 whenever an instruction was printed.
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

from bb import cards, config, dispatchnext as dn  # noqa: E402

RUN_RE = re.compile(r"^m\d{8}T\d{6}Z$")
NAME = "morning"
BATCH = "morning_batch.json"


def step_start(st: dict, now: datetime) -> None:
    from bb import heartbeat
    code, out = dn._run("dispatch", ["slot", "--name", NAME, "--at", cards.utc_text(now)])
    dn._log(st, "slot", code)
    try:
        st["slot"] = json.loads(out)["slot"]
    except (ValueError, KeyError, TypeError):
        st.update(status="failed", reason="claim_failed", step="done")
        st["notes"].append(f"no slot: {dn._last(out)}")
        return
    if st.get("no_commit"):
        code, out = 0, "claim skipped (rehearsal)"
    else:
        code, out = dn._run("dispatch", ["claim", "--name", NAME, "--run", st["run"], "--slot", st["slot"]])
    dn._log(st, "claim", code)
    if code == heartbeat.NOTHING:
        ok, why = dn.takeover_ok(st["slot"], st["run"], out, now, NAME)
        if not ok:
            st.update(status="skipped", step="done")
            st["notes"].append(why)
            return
        st["took_over"] = why
    elif code:
        st.update(status="failed", reason="claim_failed", step="done")
        st["notes"].append(dn._last(out))
        return
    if not st.get("no_commit"):
        dn.save(st)
        dn._commit(st, f"Morning run {st['run']}: claimed ({st['slot']})", [str(dn.STATE_DIR / f"{st['run']}.json")])
    st["step"] = "snapshot"


def step_snapshot(st: dict) -> None:
    code, out = dn._run("snapshot", ["write", "--run", st["run"]])
    dn._log(st, "snapshot", code)
    if code:
        st["partial"].append(f"snapshots: {dn._last(out)}")
    st["step"] = "screen"


def step_screen(st: dict, now: datetime) -> None:
    code, out = dn._run("watch", ["screen", "--run", st["run"], "--at", cards.utc_text(now)])
    dn._log(st, "screen", code)
    p = config.ROOT / config.load("tripwires")["watch"]["out_dir"] / f"{st['run']}.json"
    if not p.is_file():
        st.update(status="failed", reason="screen_failed")
        st["notes"].append(f"screen: {dn._last(out)}")
        st["step"] = "records"
        return
    if code:
        st["partial"].append("screen gaps: " + "; ".join(json.loads(p.read_text()).get("gaps", []))[:200])
    st["screen"] = st["run"]
    st["step"] = "cards"


def step_cards(st: dict, now: datetime) -> dict | None:
    batch = dn._out(BATCH)
    code, out = dn._run("watchcards", ["batch", "--screen", st["run"], "--slot", st["slot"],
                                       "--batch", str(batch.relative_to(dn._root())), "--at", cards.utc_text(now)])
    dn._log(st, "watch cards", code)
    if code:
        st["partial"].append(f"cards: {dn._last(out)}")
        st["step"] = "decide"
        return None
    code, out = dn._run("dispatch", ["cards", "--name", NAME, "--run", st["run"], "--slot", st["slot"],
                                     "--stage", "start", "--batch", str(batch)])
    dn._log(st, "start card", code)
    st["step"] = "cards_written"
    return dn._write(batch, "Publish the cards before any push.")


def step_decide(st: dict, now: datetime, taps: str | None = None) -> dict | None:
    """Every push due from this screen"""
    from bb import pushtaps, watch, watchpush as wp
    root = dn._root()
    rec = watch.latest(root) if st.get("screen") is None else \
        json.loads((watch.runs_dir(root) / f"{st['screen']}.json").read_text())
    prev = watch.latest(root, before=rec["run"])
    st["queue"], st["shadow"] = [], []
    try:
        due = wp.decide(rec, prev, wp.history(root), now, root)
        if not st.get("no_commit") and any(p["ok"] and p["mode"] == "on" for p in due):
            if taps is None:
                st["step"] = "taps"
                return dict(pushtaps.LIST)
            app = pushtaps.load(taps, root)
            if app is None:
                st["notes"].append("the app's pause and daily limit could not be read; pushes went by config")
            due = wp.decide(rec, prev, wp.history(root), now, root, app)
        for p in due:
            if not p.get("ok"):
                st["notes"].append(f"no push for {p['case']}: {p['why']}")
                continue
            code, msg = wp.record(p, st["run"], now, root, do_commit=not st.get("no_commit"))
            dn._log(st, f"watchpush {p['alert_id']}", code)
            if code == wp.SENT and msg.startswith("SHADOW: "):
                st["shadow"].append(msg[len("SHADOW: "):])
            elif code == wp.SENT and msg.startswith("PUSH: "):
                st["queue"].append({"alert": p["alert_id"], "line": msg[len("PUSH: "):]})
            elif code == wp.FAILED:
                st["partial"].append(msg)
    except Exception as e:  # noqa: BLE001 - the push decision never crashes the run
        st["partial"].append(f"push decision: {type(e).__name__}: {e}"[:200])
    st["step"] = "push"
    return None


def step_push(st: dict) -> dict | None:
    if st.get("queue"):
        st["current"] = st["queue"].pop(0)
        st["step"] = "pushed"
        return dn._push(st["current"]["line"])
    st["step"] = "records"
    return None


def step_pushed(st: dict, pushed: str | None, now: datetime) -> None:
    from bb import watchpush as wp
    res = pushed if pushed in ("sent", "failed") else "failed"
    cur = st.pop("current", None)
    if cur:
        code, _ = wp.done(st["run"], cur["alert"], res, now, dn._root(), do_commit=not st.get("no_commit"))
        dn._log(st, f"push done {cur['alert']}", code)
        st.setdefault("pushes", []).append(f"{cur['alert']}: {res}")
    st["step"] = "push"


def step_outcomes(st: dict) -> None:
    """Level 5.3 (JC-180): what happened for every framed event whose window has closed, into the
    ledger. A rehearsal only reads (B10). A failure is partial, never the run's failure."""
    root = dn._root()
    screen = config.ROOT / config.load("tripwires")["watch"]["out_dir"] / f"{st.get('screen') or ''}.json"
    if st.get("screen") and screen.is_file():          # the screen's numbers as ledger issuers (JC-181)
        code, out = dn._run("watchledger", ["--run", st["run"], "--screen", str(screen), "--root", str(root / "ledger")]
                            + (["--dry-run"] if st.get("no_commit") else []))
        dn._log(st, "watch ledger", code)
        if code:
            st["partial"].append(f"watch ledger: {dn._last(out)}")
    args = ["--run", st["run"], "--cases", str(root / "cases"), "--root", str(root / "ledger")]
    code, out = dn._run("outcomes", args + (["--dry-run"] if st.get("no_commit") else []))
    dn._log(st, "outcomes", code)
    if code:
        st["partial"].append(f"outcomes: {dn._last(out)}")
    code, out = dn._run("skillscore", ["run", *args] + (["--dry-run"] if st.get("no_commit") else []))
    dn._log(st, "skill questions", code)                # step 3 C3 (JC-S3-22): the forecasters' side numbers
    if code:
        st["partial"].append(f"skill questions: {dn._last(out)}")
    code, out = dn._run("whatifs", args + (["--dry-run"] if st.get("no_commit") else []))
    dn._log(st, "what-ifs", code)                       # level P2 (JC-FR-4): did what the Wildcard raised happen
    if code:
        st["partial"].append(f"what-ifs: {dn._last(out)}")
    code, out = dn._run("failsigns", ["run"] + args + (["--dry-run"] if st.get("no_commit") else []))
    dn._log(st, "failure signs", code)                  # did the first sign of a failing forecast show (JC-NJ-4)
    if code:
        st["partial"].append(f"failure signs: {dn._last(out)}")
    if not st.get("no_commit"):                         # the live scorecard (JC-182)
        code, out = dn._run("scoring", ["--root", str(root / "ledger"), "--cases", str(root / "cases"),
                                        "--out", str(root / "reports" / "scorecard" / "live.json")])
        dn._log(st, "scoring", code)
        if code:
            st["partial"].append(f"scoring: {dn._last(out)}")
        code, out = dn._run("standings", ["run", "--root", str(root)])     # level P2: the record of everyone, and who is good at what
        dn._log(st, "forecaster records", code)
        if code:
            st["partial"].append(f"forecaster records: {dn._last(out)}")
        code, out = dn._run("misses", ["find"])         # big misses for the next card (JC-186)
        dn._log(st, "misses", code)
        if code:
            st["partial"].append(f"misses: {dn._last(out)}")
        from zoneinfo import ZoneInfo
        if datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York")).weekday() == 6:
            code, out = dn._run("scorecard", ["--write"])
            dn._log(st, "season scorecard", code)
            code, out = dn._run("seasonrules", ["--write"])  # Sunday: the pre-registered season rules (level 5.4)
            dn._log(st, "season rules", code)
            if code:
                st["partial"].append(f"season rules: {dn._last(out)}")


SK_RESUME = ("Code refused these lines (one more try): {problems}. Hand back the corrected JSON object only; "
             "a line is one sentence, at most 160 characters, with no digits.")


def step_scorekeeper(st: dict, agents: dict[str, str]) -> dict | None:
    """Level 5.3 segment 9 (JC-188): the Scorekeeper explains each unexplained miss of the last 36 hours.
    Code writes the brief, the run spawns the seat with only its path, code files the lines it hands back.
    One resume when code refuses a line; a miss left unexplained keeps "Why: not explained yet"."""
    from bb import scorekeep
    sk = st.setdefault("scorekeeper", {"state": "none"})
    if sk["state"] == "none":
        if st.get("no_commit") or not (config.ROOT / ".claude" / "agents" / "scorekeeper.md").is_file():
            sk["state"] = "skipped"
            return None
        try:
            clock = cards.parse_utc(st["now"], "now") if st.get("now") else datetime.now(timezone.utc)
            path = scorekeep.write_brief(st["run"], clock)
        except Exception as e:  # noqa: BLE001 - a brief failure is partial, never the run's failure
            st["partial"].append(f"scorekeeper brief: {type(e).__name__}")
            sk["state"] = "skipped"
            return None
        if path is None:
            sk["state"] = "nothing"
            return None
        sk.update(state="spawned", brief=str(path.relative_to(config.ROOT)))
        return {"do": "spawn", "seats": [{"seat": "scorekeeper", "brief": sk["brief"], "model": "sonnet"}],
                "say": "Spawn the Scorekeeper: one Agent call, subagent_type scorekeeper, prompt = its brief path "
                       "only, model sonnet. Wait for it, then call next with --agent scorekeeper=AGENT_ID."}
    if sk["state"] in ("spawned", "resumed"):
        aid = agents.get("scorekeeper") or sk.get("agent_id")
        if not aid:
            st["partial"].append("the Scorekeeper was not spawned; misses say 'not explained yet'")
            sk["state"] = "failed"
            return None
        sk["agent_id"] = aid
        res = scorekeep.apply(st["run"], aid)
        sk.setdefault("filed", [])
        sk["filed"] = sorted(set(sk["filed"]) | set(res["filed"]))
        sk["refused"], sk["unexplained"] = res["refused"], res["unexplained"]
        sk["lookbacks"] = sorted(set(sk.get("lookbacks") or []) | set(res.get("lookbacks") or []))
        if res["refused"] and sk["state"] == "spawned":
            sk["state"] = "resumed"
            problems = "; ".join(f"{r.get('event')}: {r.get('why')}" for r in res["refused"])[:900]
            return {"do": "resume", "seats": [{"seat": "scorekeeper", "agent_id": aid,
                                               "message": SK_RESUME.format(problems=problems)}],
                    "say": "SendMessage the Scorekeeper its message, wait for its reply, then call next with "
                           f"--agent scorekeeper={aid}."}
        if res["refused"]:
            st["partial"].append(f"scorekeeper: {len(res['refused'])} line(s) refused")
        sk["state"] = "done"
    return None


def step_records(st: dict, agents: dict[str, str] | None = None) -> dict | None:
    if not st.get("outcomes_done"):
        step_outcomes(st)
        st["outcomes_done"] = True
    ins = step_scorekeeper(st, agents or {})
    if ins is not None:
        return ins
    if not st.get("no_commit"):
        dn._run("usage", ["snapshot"])
    dn.archive_batches(st, [BATCH])
    dn.save(st)
    code = dn._commit(st, f"Morning run {st['run']} ({st['slot']})", ["watch/", "answers/", "data/snapshots/", "alerts/", "ledger/", "reports/scorecard", "reports/season", "reports/misses", "reports/lookback", "ops/runs"])
    st["records"] = "not committed (rehearsal)" if st.get("no_commit") else ("pushed" if code == 0 else "failed")
    if st["records"] == "failed":
        st.update(status="failed", reason=st.get("reason") or "records_failed")
    final = dn._out("final_batch.json")
    final.unlink(missing_ok=True)
    status = "failed" if st["status"] == "failed" else "ok"
    code, _ = dn._run("dispatch", ["cards", "--name", NAME, "--run", st["run"], "--slot", st["slot"],
                                   "--stage", "pushed", "--status", status, "--batch", str(final)])
    dn._log(st, "final card", code)
    if not st.get("no_commit"):                         # "Missed: ..." cards, last 36 hours (JC-186)
        code, out = dn._run("misses", ["cards", "--batch", str(final), "--slot", st["slot"]])
        dn._log(st, "miss cards", code)
    try:   # the footer's day strip reads ops/heartbeat/hb-<date> (level 1.8); this run now owns the morning
        from bb import heartbeat
        hb = heartbeat.slot_from_id("hb-" + st["slot"].split("-", 1)[1])
        day = heartbeat.history_card(st["run"], hb, status, now=cards.parse_utc(st["now"], "now") if st.get("now")
                                     else datetime.now(timezone.utc), cfg=heartbeat.settings())
        day["writer"] = st["slot"]
        cards.add_to_batch(final, cards.validate_card(day))
    except Exception as e:  # noqa: BLE001 - the strip must not fail the run
        st["notes"].append(f"day strip card: {type(e).__name__}")
    st["step"] = "final_written"
    if final.is_file():
        return dn._write(final, "This is the last card of the run.")
    st["step"] = "last"
    return None


def closing(st: dict) -> str:
    slot = st.get("slot") or "no slot"
    if st["status"] == "skipped":
        return f"{slot}: not run ({st['notes'][-1] if st['notes'] else 'already claimed'})"
    head = f"{slot} {'FAILED (' + str(st['reason']) + ')' if st['status'] == 'failed' else 'ok'}"
    if st["partial"]:
        head += " · PARTIAL: " + "; ".join(st["partial"])
    sh = f"{len(st.get('shadow', []))} shadow" if st.get("shadow") else "none"
    pushes = ", ".join(st.get("pushes", [])) or sh
    line = f"{head} · pushes: {pushes} · cards: {st['cards']} · records: {st['records']}"
    sk = st.get("scorekeeper") or {}
    if sk.get("state") in ("done", "failed", "resumed", "spawned"):
        line += f" · misses explained: {len(sk.get('filed') or [])}"
    if st["status"] == "failed" and st["notes"]:
        line += f"\nWhy: {st['notes'][-1]}"
    if st.get("took_over"):
        line += f"\n{st['took_over']}"
    return line


def next_instruction(run: str, *, cards_result: str | None = None, pushed: str | None = None,
                     now: datetime | None = None, no_commit: bool = False,
                     agents: dict[str, str] | None = None, taps: str | None = None) -> dict:
    st = dn.load(run, NAME)
    if now is None and st.get("now"):
        now = cards.parse_utc(st["now"], "now")
    elif now is not None:
        st["now"] = cards.utc_text(now)
    clock = now or datetime.now(timezone.utc)
    st["no_commit"] = st.get("no_commit") or no_commit
    for _ in range(60):
        s = st["step"]
        ins = None
        if s == "start":
            step_start(st, clock)
        elif s == "snapshot":
            step_snapshot(st)
        elif s == "screen":
            step_screen(st, clock)
        elif s == "cards":
            ins = step_cards(st, clock)
        elif s == "cards_written":
            st["cards"] = "written" if cards_result == "written" else "failed"
            if st["cards"] == "failed":
                st["partial"].append("the Standing Watch cards could not be written to the app")
            cards_result = None
            st["step"] = "decide"
        elif s == "decide":
            ins = step_decide(st, clock)
        elif s == "taps":
            ins = step_decide(st, clock, taps or "failed")
            taps = None
        elif s == "push":
            ins = step_push(st)
        elif s == "pushed":
            step_pushed(st, pushed, clock)
            pushed = None
        elif s == "records":
            ins = step_records(st, agents)
            agents = None
        elif s == "final_written":
            if cards_result != "written":
                st["notes"].append("the final footer card could not be written")
            cards_result = None
            st["step"] = "last"
        elif s == "last":
            if not st.get("no_commit"):
                dn._run("usage", ["snapshot"])
            st["step"] = "done"
            dn.save(st)
            dn._commit(st, f"Morning run {st['run']}: final records", ["ops/runs"])
        elif s == "done":
            ins = {"do": "done", "closing": closing(st), "say": "The run is over. Reply with `closing` exactly."}
        else:
            st.update(status="failed", reason="other")
            st["notes"].append(f"unknown step {s}")
            st["step"] = "records" if st.get("slot") else "done"
        if ins is not None:
            st["last"] = ins["do"]
            dn.save(st)
            return ins
    dn.save(st)
    raise RuntimeError("morning driver looped without an instruction")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.morningnext")
    ap.add_argument("--run", required=True)
    ap.add_argument("--cards", choices=["written", "failed"])
    ap.add_argument("--pushed", choices=["sent", "failed"])
    ap.add_argument("--taps", choices=["listed", "failed"])
    ap.add_argument("--now", default=None, help="UTC time instead of now (tests and rehearsals)")
    ap.add_argument("--no-commit", action="store_true")
    ap.add_argument("--agent", action="append", default=[], help="SEAT=AGENT_ID after a spawn or resume")
    a = ap.parse_args(argv)
    if not RUN_RE.match(a.run):
        print(json.dumps({"ok": False, "error": f"run id {a.run!r} is not mYYYYMMDDTHHMMSSZ"}))
        return 1
    now = cards.parse_utc(a.now, "--now") if a.now else None
    print(json.dumps(next_instruction(a.run, cards_result=a.cards, pushed=a.pushed, now=now, no_commit=a.no_commit, taps=a.taps,
                                                      agents=dict(x.split("=", 1) for x in a.agent if "=" in x)),
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
