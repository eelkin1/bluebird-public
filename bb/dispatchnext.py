"""The run step calls this until it prints `done` and does exactly the one thing each call asks:

    python -m bb.dispatch next --name afternoon --run RUN [--taps listed|failed]
                               [--cards written|failed] [--pushed sent|failed]
                               [--now UTC] [--no-commit]

Each call does every mechanical step it can and stops at the first thing only the session can do
(an app read or write, or the push), printing one JSON instruction with `do`:

- `list_taps`: ArtifactData list of the app's `taps` into `out/taps`; call next --taps listed|failed.
- `write_cards`: write the named batch to the app; call next --cards written|failed.
- `push`: PushNotification once with `message` and `status`; call next --pushed sent|failed.
- `done`: reply with `closing`. The run is over."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config  # noqa: E402

RUN_RE = re.compile(r"^a\d{8}T\d{6}Z$")
STATE_DIR = Path("ops/runs/dispatch")


# ---- plumbing -----------------------------------------------------------------------------------

def _root() -> Path:
    return config.ROOT


def _out(name: str) -> Path:
    return _root() / "out" / name


def _run(module: str, argv: list[str]) -> tuple[int, str]:
    """Call `bb.<module>.main(argv)` and capture its output. Any exception is a failed step with
    its last line kept, never a crash of the driver (B2: no total failures)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            code = importlib.import_module(f"bb.{module}").main(argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except Exception as e:  # noqa: BLE001 - any crash is a failed step
            print(f"{type(e).__name__}: {e}")
            code = 99
    return int(code or 0), buf.getvalue()


def _last(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1][:240] if lines else ""


def _state_path(run: str) -> Path:
    return _root() / STATE_DIR / f"{run}.json"


def load(run: str, name: str) -> dict:
    p = _state_path(run)
    if p.is_file():
        return json.loads(p.read_text())
    return {"schema": "dispatch_state.v1", "name": name, "run": run, "slot": None, "step": "start",
            "status": "ok", "reason": None, "partial": [], "notes": [], "log": [], "push": "none",
            "fail_push": "none", "cards": "none", "records": "none", "took_over": None}


def save(st: dict) -> None:
    p = _state_path(st["run"])
    p.parent.mkdir(parents=True, exist_ok=True)
    st["updated_utc"] = cards.utc_text(datetime.now(timezone.utc))
    p.write_text(json.dumps(st, indent=1) + "\n")


def _log(st: dict, what: str, code: int) -> None:
    st["log"].append(f"{what}: exit {code}")


def fail(st: dict, reason: str, why: str) -> None:
    """"""
    if st["status"] != "failed":
        st.update(status="failed", reason=reason)
    st["notes"].append(f"{st['step']}: {why}"[:300])


def _commit(st: dict, message: str, paths: list[str]) -> int:
    if st.get("no_commit"):
        return 0
    code, out = _run("commit", ["-m", message, "--branch", "main", "--run", st["run"],
                                "--slot", st["slot"] or st["run"], *paths])
    _log(st, f"commit {' '.join(paths)}", code)
    return code


def archive_batches(st: dict, names: list[str]) -> list[str]:
    """"""
    if st.get("no_commit"):
        return []
    kept = []
    for n in names:
        src = _out(n)
        if src.is_file():
            dst = _root() / "ops" / "runs" / "cards" / st["run"] / n
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(src.read_text())
            kept.append(str(dst.relative_to(_root())))
    return kept


def _at(now: datetime | None) -> list[str]:
    return ["--at", cards.utc_text(now)] if now else []


def _push(line: str) -> dict:
    return {"do": "push", "message": f"<routine_summary>{line}</routine_summary>", "status": "proactive",
            "say": "Call PushNotification once with this message and status, then call next with "
                   "--pushed sent (or --pushed failed)."}


def _write(batch: Path, then: str) -> dict:
    return {"do": "write_cards", "batch": str(batch.relative_to(_root())),
            "say": "Write this batch to the app as the run step's 'Writing cards to the app' says, then "
                   f"call next --cards written (or --cards failed). {then}".strip()}


# ---- slot, claim and takeover -------------------------------------------------------------------

def _done_runs_for(slot: str, run: str) -> list[str]:
    out = []
    for p in sorted((_root() / STATE_DIR).glob("*.json")):
        try:
            s = json.loads(p.read_text())
        except ValueError:
            continue
        if s.get("slot") == slot and s.get("step") == "done" and s.get("run") != run:
            out.append(s["run"])
    return out


def takeover_ok(slot: str, run: str, claim_msg: str, now: datetime, name: str) -> tuple[bool, str]:
    """A claimed slot is taken over (B4) only when its claim is older than takeover_minutes and
    no run of that slot finished. Returns (ok, why)."""
    from bb import dispatch
    if _done_runs_for(slot, run):
        return False, f"{slot} already ran to the end ({', '.join(_done_runs_for(slot, run))})"
    marker = _root() / "ops" / "runs" / "slots" / f"{slot}.json"
    try:
        held = json.loads(marker.read_text())
    except (OSError, ValueError):
        return False, claim_msg.strip() or f"{slot} already claimed"
    claimed = cards.parse_utc(held["claimed_utc"], "claimed_utc")
    limit = int(dispatch.slot_cfg(name).get("takeover_minutes", 20))
    if now - claimed < timedelta(minutes=limit):
        return False, f"{slot} claimed {int((now - claimed).total_seconds() // 60)} min ago by " \
                      f"{held.get('run_id', '?')}; that run may still be going"
    return True, f"took over {slot} from {held.get('run_id', '?')} (claimed {held['claimed_utc']}, never finished)"


def step_start(st: dict, now: datetime) -> dict | None:
    from bb import heartbeat
    name = st["name"]
    code, out = _run("dispatch", ["slot", "--name", name, "--at", cards.utc_text(now)])
    _log(st, "slot", code)
    try:
        st["slot"] = json.loads(out)["slot"]
    except (ValueError, KeyError, TypeError):
        st["slot"] = None
        fail(st, "claim_failed", f"no slot: {_last(out)}")
        st["step"] = "fail_push"
        return None
    if st.get("no_commit"):
        code, out = 0, "claim skipped (rehearsal)"
    else:
        code, out = _run("dispatch", ["claim", "--name", name, "--run", st["run"], "--slot", st["slot"]])
    _log(st, "claim", code)
    if code == heartbeat.NOTHING:
        ok, why = takeover_ok(st["slot"], st["run"], out, now, name)
        if not ok:
            st.update(status="skipped", step="done")
            st["notes"].append(why)
            return None
        st["took_over"] = why
    elif code:
        fail(st, "claim_failed", _last(out))
        st["step"] = "fail_push"
        return None
    if not st.get("no_commit"):   # so a later run can see how far this one got (B4)
        save(st)
        _commit(st, f"Afternoon run {st['run']}: claimed ({st['slot']})", [str(STATE_DIR / f"{st['run']}.json")])
    st["step"] = "taps"
    return {"do": "list_taps", "out_dir": "out/taps",
            "say": "ArtifactData: action list, url APP, collection taps, out_dir out/taps (repeat with the "
                   "cursor into the same out_dir while it says there are more pages). Then call next "
                   "--taps listed (or --taps failed if the call failed)."}


# ---- taps, baseline, records --------------------------------------------------------------------

def step_taps(st: dict, taps: str | None) -> dict | None:
    run, slot = st["run"], st["slot"]
    listing = str(_out("taps/taps"))
    if taps != "listed":
        st["partial"].append("taps: the app's taps could not be read")
        fail(st, "taps_failed", "ArtifactData list of taps failed")
        st["step"] = "grace"   # tonight's numbers still go on the cards; no push without the taps
        return None
    for mod, argv in (("ledger", ["taps", "--run", run, "--listing-dir", listing]),
                      ("readings", ["ingest", "--run", run, "--listing-dir", listing]),
                      ("readings", ["context", "--run", run])):     # level 4.2: each reading's context
        code, out = _run(mod, argv)
        _log(st, f"{mod} {argv[0]}", code)
        if code:
            st["partial"].append(f"{mod} {argv[0]}: {_last(out)}")
    ack = _out("ack_batch.json")
    ack.unlink(missing_ok=True)
    code, out = _run("cards", ["ack", "--run", run, "--slot", slot, "--listing-dir", listing, "--batch", str(ack)])
    _log(st, "cards ack", code)
    code2, out2 = _run("dispatch", ["cards", "--name", st["name"], "--run", run, "--slot", slot,
                                    "--stage", "start", "--batch", str(ack)])
    _log(st, "start card", code2)
    _commit(st, f"Afternoon run {run} ({slot})", ["ledger/", "data/kville/readings/", "data/kville/readings_context/"])
    code, out = _run("appstate", ["--listing-dir", listing, "--out", str(_out("appstate.json"))])
    _log(st, "appstate", code)
    if code or not _out("appstate.json").is_file():
        fail(st, "taps_failed", f"app state: {_last(out)}")
    else:
        try:
            app = json.loads(_out("appstate.json").read_text())
            st["shifts"] = {k: v for k, v in (app.get("shifts") or {}).items()}
            st["grace_nights"] = list(app.get("grace_nights") or [])
        except (OSError, ValueError):
            pass
    st["step"] = "grace"
    if ack.is_file():
        st["step"] = "ack_written"
        return _write(ack, "")
    return None


def step_grace(st: dict) -> None:
    batch = _out("cards_batch.json")
    batch.unlink(missing_ok=True)
    tries = int(config.load("dispatch")["slots"][st["name"]].get("grace_tries", 2))
    for i in range(1, tries + 1):
        code, out = _run("gracerun", ["--slot", st["slot"], "--batch", str(batch)])
        _log(st, f"grace try {i}", code)
        if code == 0 and batch.is_file():
            st["grace"] = [ln for ln in out.strip().splitlines() if ln.strip()][:10]
            st["step"] = "snapshot"
            return
        st["notes"].append(f"grace try {i}: {_last(out)}")
    fail(st, "grace_failed", _last(out))
    st["step"] = "fail_push"


def step_snapshot(st: dict) -> None:
    code, out = _run("snapshot", ["write", "--run", st["run"]])
    _log(st, "snapshot", code)
    if code:
        st["partial"].append(f"snapshots: {_last(out)}")
    code, out = _run("ledger", ["predict", "--run", st["run"], "--grace", str(_out("grace.json"))])
    _log(st, "ledger predict", code)
    if code:
        st["partial"].append(f"ledger: {_last(out)}")
    st["step"] = "cards"


def step_decide(st: dict, now: datetime | None) -> dict | None:
    """After the cards are up: the push decision (code decides and words it)."""
    from bb import alert
    if st["status"] == "failed":           # taps failed: no shift state, so no outlook push
        st["step"] = "fail_push"
        return None
    code, out = _run("alert", ["outlook", "--run", st["run"], "--slot", st["slot"],
                               "--batch", str(_out("cards_batch.json")),
                               "--appstate", str(_out("appstate.json"))] + _at(now)
                     + (["--no-commit"] if st.get("no_commit") else []))
    _log(st, "alert outlook", code)
    first = out.strip().splitlines()[0] if out.strip() else ""
    if code == alert.SENT and first.startswith("PUSH: "):
        st["alert"] = "kv-outlook-" + st["slot"].split("-", 1)[1]
        st["step"] = "pushed"
        return _push(first[len("PUSH: "):])
    if code == alert.NOTHING:
        st["push_note"] = first
        st["step"] = "records"
        return None
    if code == alert.PROOF_STOPPED:
        st["partial"].append(first)
        st["step"] = "records"
        return None
    fail(st, "push_check", first or _last(out))
    st["step"] = "fail_push"
    return None


def step_pushed(st: dict, pushed: str | None, now: datetime) -> None:
    from bb import alert
    res = pushed if pushed in ("sent", "failed") else "failed"
    aid = st.get("fail_alert") if st["step"] == "fail_pushed" else st.get("alert")
    if aid:
        code, _ = alert.done(st["run"], aid, res, now, _root(), do_commit=not st.get("no_commit"))
        _log(st, f"alert done {aid}", code)
    if st["step"] == "fail_pushed":
        st["fail_push"] = res
    else:
        st["push"] = res
        if res == "failed":
            fail(st, "other", "the push call failed")
    st["step"] = "records"


def step_fail_push(st: dict, now: datetime) -> dict | None:
    from bb import alert
    st["step"] = "records"
    if st.get("push") == "sent":
        return None
    code, out = alert.kv_fail(st["run"], st["slot"] or st["run"], st["reason"] or "other", now, _root(),
                              do_commit=not st.get("no_commit"))
    _log(st, "failure push", code)
    lines = out.strip().splitlines()
    if code == alert.SENT and lines and lines[0].startswith("PUSH: "):
        st["fail_alert"] = lines[1].removeprefix("ALERT: ") if len(lines) > 1 else None
        st["step"] = "fail_pushed"
        return _push(lines[0][len("PUSH: "):])
    st["fail_push"] = f"not sent ({lines[0] if lines else 'refused'})"
    return None


def step_records(st: dict) -> dict | None:
    if not st.get("no_commit"):
        _run("usage", ["snapshot"])
    archive_batches(st, ["cards_batch.json"])
    save(st)
    code = _commit(st, f"Afternoon run {st['run']} ({st['slot']})", ["ledger/", "ops/runs", "data/snapshots/", "alerts/"])
    st["records"] = "not committed (rehearsal)" if st.get("no_commit") else ("pushed" if code == 0 else "failed")
    if st["records"] == "failed":
        fail(st, "records_failed", "the run's records could not be pushed to main")
    final = _out("final_batch.json")
    final.unlink(missing_ok=True)
    if not st["slot"]:
        st["step"] = "last"
        return None
    status = "failed" if st["status"] == "failed" else "ok"
    code, out = _run("dispatch", ["cards", "--name", st["name"], "--run", st["run"], "--slot", st["slot"],
                                  "--stage", "pushed", "--status", status, "--batch", str(final)])
    _log(st, "final card", code)
    if st["records"] == "failed" and _out("cards_batch.json").is_file():   # bb.commit's ops card
        for w in json.loads(_out("cards_batch.json").read_text())["writes"]:
            if w["data"]["card_id"].startswith("ops/"):
                cards.add_to_batch(final, w["data"])
    st["step"] = "final_written"
    if final.is_file():
        return _write(final, "This is the last card of the run.")
    st["step"] = "last"
    return None


def step_last(st: dict) -> None:
    if not st.get("no_commit"):
        _run("usage", ["snapshot"])
        if st["name"] == "afternoon":
            from bb import kvsidebyside     # the lock: pending shared-fetcher changes compute in shadow beside main
            for ref in kvsidebyside.pending():
                rec = kvsidebyside.run(ref, st["run"])
                st["notes"].append(f"side-by-side {ref}: {rec['verdict']}")
    st["step"] = "done"
    save(st)
    _commit(st, f"Afternoon run {st['run']}: final records", ["ops/runs"])



def closing(st: dict) -> str:
    slot = st.get("slot") or "no slot"
    if st["status"] == "skipped":
        return f"{slot}: not run ({st['notes'][-1] if st['notes'] else 'already claimed'})"
    head = f"{slot} {'FAILED (' + st['reason'] + ')' if st['status'] == 'failed' else 'ok'}"
    if st["partial"] and st["status"] != "failed":
        head += " · PARTIAL: " + "; ".join(st["partial"])
    push = st["push"] if st["push"] != "none" else "none"
    line = f"{head} · push: {push} · cards: {st['cards']} · records: {st['records']}"
    if st["status"] == "failed":
        line += f" · failure push: {st['fail_push']}"
        if st["notes"]:
            line += f"\nWhy: {st['notes'][-1]}"
    if st.get("took_over"):
        line += f"\n{st['took_over']}"
    return line


def done(st: dict) -> dict:
    return {"do": "done", "closing": closing(st), "say": "The run is over. Reply with `closing` exactly."}


# ---- the loop -----------------------------------------------------------------------------------

def next_instruction(name: str, run: str, *, taps: str | None = None, cards_result: str | None = None,
                     pushed: str | None = None, now: datetime | None = None, no_commit: bool = False) -> dict:
    st = load(run, name)
    if now is None and st.get("now"):
        now = cards.parse_utc(st["now"], "now")
    elif now is not None:
        st["now"] = cards.utc_text(now)
    clock = now or datetime.now(timezone.utc)
    st["no_commit"] = st.get("no_commit") or no_commit
    for _ in range(40):
        s = st["step"]
        ins = None
        if s == "start":
            ins = step_start(st, clock)
        elif s == "taps":
            ins = step_taps(st, taps)
        elif s == "ack_written":
            if cards_result != "written":
                st["partial"].append("the reading acknowledgements could not be written to the app")
            cards_result = None
            st["step"] = "grace"
        elif s == "grace":
            step_grace(st)
        elif s == "snapshot":
            step_snapshot(st)
        elif s == "cards":
            st["step"] = "cards_written"
            ins = _write(_out("cards_batch.json"), "Publish the cards before any push.")
        elif s == "cards_written":
            st["cards"] = "written" if cards_result == "written" else "failed"
            cards_result = None
            if st["cards"] == "failed":
                fail(st, "cards_failed", "the night cards could not be written to the app")
                st["step"] = "fail_push"
            else:
                ins = step_decide(st, now)
        elif s in ("pushed", "fail_pushed"):
            step_pushed(st, pushed, clock)
            pushed = None
        elif s == "fail_push":
            ins = step_fail_push(st, clock)
        elif s == "records":
            ins = step_records(st)
        elif s == "final_written":
            if cards_result != "written" and st["cards"] == "written":
                st["notes"].append("the final footer card could not be written")
            cards_result = None
            st["step"] = "last"
        elif s == "last":
            step_last(st)
        elif s == "done":
            ins = done(st)
        else:
            fail(st, "other", f"unknown step {s}")
            st["step"] = "fail_push"
        if ins is not None:
            st["last"] = ins["do"]
            save(st)
            return ins
    save(st)
    raise RuntimeError("dispatch driver looped without an instruction")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.dispatch next")
    ap.add_argument("--name", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--taps", choices=["listed", "failed"])
    ap.add_argument("--cards", choices=["written", "failed"])
    ap.add_argument("--pushed", choices=["sent", "failed"])
    ap.add_argument("--now", default=None, help="UTC time instead of now (tests and rehearsals)")
    ap.add_argument("--no-commit", action="store_true")
    a = ap.parse_args(argv)
    from bb import dispatch
    try:
        dispatch.slot_cfg(a.name)
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    if not RUN_RE.match(a.run):
        print(json.dumps({"ok": False, "error": f"run id {a.run!r} is not aYYYYMMDDTHHMMSSZ"}))
        return 1
    now = cards.parse_utc(a.now, "--now") if a.now else None
    ins = next_instruction(a.name, a.run, taps=a.taps, cards_result=a.cards, pushed=a.pushed, now=now,
                           no_commit=a.no_commit)
    print(json.dumps(ins, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
