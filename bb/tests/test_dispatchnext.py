"""The afternoon run's driver (level 4.1 segment 1"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from bb import alert, config, dispatch, dispatchnext as dn

RUN = "a20261210T212230Z"
NOW = datetime(2026, 12, 10, 21, 22, 40, tzinfo=timezone.utc)   # 4:22 pm ET
SLOT = "da-20261210"


class Fake:
    """Stands in for every bb module the driver calls; records the calls."""

    def __init__(self, root, **over):
        self.root, self.over, self.calls = root, over, []

    def __call__(self, module, argv):
        key = f"{module} {argv[0]}" if argv and not argv[0].startswith("-") else module
        self.calls.append(key)
        if key in self.over:
            res = self.over[key]
            if isinstance(res, list):        # a sequence of results, one per call
                res = res.pop(0) if len(res) > 1 else res[0]
            if callable(res):
                return res(argv)
            return res
        out = self.root / "out"
        out.mkdir(exist_ok=True)

        def arg(name):
            return argv[argv.index(name) + 1]
        if key == "dispatch slot":
            return 0, json.dumps({"slot": SLOT})
        if key in ("cards ack", "dispatch cards"):
            p = dn.Path(arg("--batch"))
            b = json.loads(p.read_text()) if p.exists() else {"writes": []}
            b["writes"].append({"doc_id": key, "data": {"card_id": "now/x"}})
            p.write_text(json.dumps(b))
            return 0, "ok"
        if key == "appstate":
            dn.Path(arg("--out")).write_text(json.dumps({"shifts": {}, "tenting": True}))
            return 0, "ok"
        if key == "gracerun":
            p = dn.Path(arg("--batch"))
            p.write_text(json.dumps({"writes": []}))
            (p.parent / "grace.json").write_text("{}")
            return 0, "bb grace · issued 2026-12-10 16:22 ET · 7 nights\nnight 1 12%"
        if key == "alert outlook":
            return 10, "NO PUSH: not a shift night and no swap"
        return 0, "ok"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    return tmp_path


def drive(fake, monkeypatch, answers=None, limit=20):
    """Run the loop to `done`, answering each instruction like a well-behaved session."""
    monkeypatch.setattr(dn, "_run", fake)
    answers = answers or {}
    seen = []
    kw = {}
    for _ in range(limit):
        ins = dn.next_instruction("afternoon", RUN, now=NOW, no_commit=True, **kw)
        seen.append(ins)
        kw = {}
        if ins["do"] == "done":
            return seen
        if ins["do"] == "list_taps":
            kw["taps"] = answers.get("taps", "listed")
        elif ins["do"] == "write_cards":
            kw["cards_result"] = answers.get(ins["batch"], "written")
        elif ins["do"] == "push":
            kw["pushed"] = answers.get("push", "sent")
    raise AssertionError(f"no done after {limit}: {seen}")


def dos(seen):
    return [i["do"] for i in seen]


def test_quiet_night_runs_in_order_with_no_push(root, monkeypatch):
    fake = Fake(root)
    seen = drive(fake, monkeypatch)
    assert dos(seen) == ["list_taps", "write_cards", "write_cards", "write_cards", "done"]
    assert [i.get("batch") for i in seen if i["do"] == "write_cards"] == \
        ["out/ack_batch.json", "out/cards_batch.json", "out/final_batch.json"]
    order = [c for c in fake.calls if c not in ("commit", "usage snapshot")]
    assert order == ["dispatch slot", "ledger taps", "readings ingest", "readings context", "cards ack", "dispatch cards", "appstate",
                     "gracerun", "snapshot write", "ledger predict", "alert outlook", "dispatch cards"]
    st = dn.load(RUN, "afternoon")
    assert st["status"] == "ok" and st["step"] == "done" and st["push"] == "none"
    assert seen[-1]["closing"].startswith(f"{SLOT} ok · push: none · cards: written")


def test_shift_night_pushes_after_the_cards(root, monkeypatch):
    rec = root / "alerts"
    rec.mkdir()

    def outlook(argv):
        (rec / "kv-outlook-20261210.json").write_text(json.dumps(
            {"alert_id": "kv-outlook-20261210", "run_id": RUN, "status": "sending", "slot": SLOT}))
        return 0, "PUSH: FORECAST: tonight 42% grace by 2 am."
    seen = drive(Fake(root, **{"alert outlook": outlook}), monkeypatch)
    assert dos(seen) == ["list_taps", "write_cards", "write_cards", "push", "write_cards", "done"]
    assert seen[3]["message"] == "<routine_summary>FORECAST: tonight 42% grace by 2 am.</routine_summary>"
    assert json.loads((rec / "kv-outlook-20261210.json").read_text())["status"] == "sent"
    assert "push: sent" in seen[-1]["closing"]


def test_grace_retries_once_then_fails_with_one_push(root, monkeypatch):
    fake = Fake(root, gracerun=(1, "OSError: IEM connection reset"))
    seen = drive(fake, monkeypatch)
    assert fake.calls.count("gracerun") == 2
    assert "alert outlook" not in fake.calls
    push = [i for i in seen if i["do"] == "push"]
    assert len(push) == 1 and "the model data didn't come in" in push[0]["message"]
    assert "FORECAST" not in push[0]["message"] and "%" not in push[0]["message"]
    st = dn.load(RUN, "afternoon")
    assert st["status"] == "failed" and st["reason"] == "grace_failed" and st["fail_push"] == "sent"
    assert seen[-1]["closing"].startswith(f"{SLOT} FAILED (grace_failed)")
    assert "Why:" in seen[-1]["closing"]
    final = [c for c in fake.calls if c == "dispatch cards"]
    assert len(final) == 2   # start card and the failed final card


def test_second_grace_try_rescues_the_run(root, monkeypatch):
    real = Fake(root)
    fake = Fake(root, gracerun=[(1, "timeout"), lambda argv: real("gracerun", argv)])
    seen = drive(fake, monkeypatch)
    assert "push" not in dos(seen) and dn.load(RUN, "afternoon")["status"] == "ok"


def test_crash_inside_a_step_is_a_failed_step_not_a_dead_run(root, monkeypatch):
    def boom(argv):
        raise RuntimeError("never")
    monkeypatch.setattr("bb.gracerun.main", lambda argv: boom(argv))
    code, out = dn._run("gracerun", ["--slot", SLOT])
    assert code == 99 and "RuntimeError: never" in out


def test_taps_failure_still_publishes_cards_but_pushes_failure(root, monkeypatch):
    fake = Fake(root)
    seen = drive(fake, monkeypatch, answers={"taps": "failed"})
    assert "ledger taps" not in fake.calls and "gracerun" in fake.calls and "alert outlook" not in fake.calls
    assert "out/cards_batch.json" in [i.get("batch") for i in seen]
    push = [i for i in seen if i["do"] == "push"]
    assert len(push) == 1 and "taps couldn't be read" in push[0]["message"]


def test_card_write_failure_means_no_outlook_push(root, monkeypatch):
    fake = Fake(root)
    seen = drive(fake, monkeypatch, answers={"out/cards_batch.json": "failed"})
    assert "alert outlook" not in fake.calls
    push = [i for i in seen if i["do"] == "push"]
    assert len(push) == 1 and "cards couldn't be written" in push[0]["message"]


def test_snapshot_and_ledger_failures_are_partial_not_failed(root, monkeypatch):
    fake = Fake(root, **{"snapshot write": (1, "nws: 503"), "ledger predict": (3, "bad grace file")})
    seen = drive(fake, monkeypatch)
    assert "push" not in dos(seen)
    c = seen[-1]["closing"]
    assert c.startswith(f"{SLOT} ok · PARTIAL: snapshots: nws: 503; ledger: bad grace file")


def test_failure_push_once_a_day(root, monkeypatch):
    drive(Fake(root, gracerun=(1, "x")), monkeypatch)
    run2 = "a20261210T220000Z"
    monkeypatch.setattr(dn, "RUN_RE", dn.RUN_RE)
    code, out = alert.kv_fail(run2, SLOT, "grace_failed", NOW + timedelta(minutes=30), root, do_commit=False)
    assert code == alert.NOTHING and "already sent today" in out


def test_failure_push_respects_quiet_hours_and_pause(root):
    late = datetime(2026, 12, 11, 5, 30, tzinfo=timezone.utc)   # 00:30 ET
    assert alert.kv_fail(RUN, SLOT, "grace_failed", late, root, do_commit=False)[0] == alert.NOTHING
    (root / "ops").mkdir()
    (root / "ops" / "PAUSE").write_text("")
    code, out = alert.kv_fail(RUN, SLOT, "grace_failed", NOW, root, do_commit=False)
    assert code == alert.NOTHING and "PAUSE" in out


def test_failure_lines_are_fixed_safe_and_numberless():
    cfg = alert.settings()
    kv = config.load("kville")["safety"]
    for reason in list(cfg["kville"]["failed"]["reasons"]) + ["made up words"]:
        code, line = alert.kv_fail_line(reason, cfg)
        assert code in cfg["kville"]["failed"]["reasons"]
        alert.safety.check_text(line, kv)
        assert not any(ch.isdigit() for ch in line) and not line.startswith("FORECAST")


def test_failure_push_is_not_counted_in_the_kville_cap(root):
    code, out = alert.kv_fail(RUN, SLOT, "other", NOW, root, do_commit=False)
    assert code == alert.SENT
    rec = json.loads(next((root / "alerts").glob("kv-fail-*.json")).read_text())
    assert rec["family"] == "ops" and rec["kind"] == alert.KV_FAIL


def test_claimed_slot_exits_quietly_when_fresh(root, monkeypatch):
    (root / "ops" / "runs" / "slots").mkdir(parents=True)
    (root / "ops" / "runs" / "slots" / f"{SLOT}.json").write_text(json.dumps(
        {"run_id": "a20261210T212200Z", "claimed_utc": "2026-12-10T21:22:05Z"}))
    monkeypatch.setattr(dn, "_run", Fake(root, **{"dispatch claim": (10, "already claimed")}))
    st = dn.load(RUN, "afternoon")
    st["no_commit"] = False   # the claim only runs on a live run
    monkeypatch.setattr(dn, "_commit", lambda *a: 0)
    ins = dn.step_start(st, NOW)
    assert ins is None and st["status"] == "skipped" and "may still be going" in st["notes"][-1]
    assert dn.closing(st).startswith(f"{SLOT}: not run")


def test_stale_unfinished_claim_is_taken_over(root, monkeypatch):
    (root / "ops" / "runs" / "slots").mkdir(parents=True)
    (root / "ops" / "runs" / "slots" / f"{SLOT}.json").write_text(json.dumps(
        {"run_id": "a20261210T212200Z", "claimed_utc": "2026-12-10T21:22:05Z"}))
    later = NOW + timedelta(minutes=45)
    monkeypatch.setattr(dn, "_run", Fake(root, **{"dispatch claim": (10, "already claimed")}))
    monkeypatch.setattr(dn, "_commit", lambda *a: 0)
    st = dn.load(RUN, "afternoon")
    st["no_commit"] = False
    ins = dn.step_start(st, later)
    assert ins["do"] == "list_taps" and "took over" in st["took_over"]
    # ...but not when a run of that slot already finished
    (root / "ops" / "runs" / "dispatch" / "a20261210T212200Z.json").write_text(json.dumps(
        {"run": "a20261210T212200Z", "slot": SLOT, "step": "done"}))
    st2 = dn.load("a20261210T230000Z", "afternoon")
    st2["no_commit"] = False
    assert dn.step_start(st2, later) is None and st2["status"] == "skipped"


def test_state_restarts_where_it_stopped(root, monkeypatch):
    fake = Fake(root)
    monkeypatch.setattr(dn, "_run", fake)
    assert dn.next_instruction("afternoon", RUN, now=NOW, no_commit=True)["do"] == "list_taps"
    # the session dies; a repeat call without the answer asks again for nothing new and fails taps
    # only if told so: repeating the same answer later carries on from the saved step
    ins = dn.next_instruction("afternoon", RUN, taps="listed")
    assert ins["do"] == "write_cards" and ins["batch"] == "out/ack_batch.json"
    assert fake.calls.count("dispatch slot") == 1


def test_cli_refuses_bad_ids(root, capsys):
    assert dispatch.main(["next", "--name", "afternoon", "--run", "bad"]) == 1
    assert dispatch.main(["next", "--name", "nope", "--run", RUN]) == 1
