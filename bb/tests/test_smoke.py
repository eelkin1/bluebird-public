"""The daily smoke check (desk reliability segment 13)"""

import json

import pytest

from bb import case as bbcase, config, desknext, rehearse, smoke

SRC = rehearse.REPO / "cases" / smoke.SOURCE_CASE / "runs" / smoke.SOURCE_RUN
RUN = "d20261210T140000Z"


@pytest.fixture
def stage(monkeypatch):
    root = rehearse._stage()
    monkeypatch.setattr(config, "ROOT", root)
    monkeypatch.setenv("BLUEBIRD_CASES_DIR", str(root / "cases"))
    return root


def recorded(seat, sub):
    f = SRC / sub / f"{seat}.txt"
    return f.read_text() if f.is_file() else None


def play(case, run, memo_text=recorded, first_words="The team reads it in plain words."):
    """The model's part, as the run step says, with --smoke on every call."""
    hook = rehearse._hook()
    ins = desknext.next_instruction(case, run, smoke=True, no_commit=True)
    seen = []
    for _ in range(40):
        seen.append(ins["do"])
        kw = {}
        if ins["do"] == "done":
            return ins, seen
        if ins["do"] == "spawn":
            sub = "challenge" if ins["round"] == "challenge" else "memos/r1"
            for s in ins["seats"]:
                text = memo_text(s["seat"], sub)
                if text is not None:      # a live seat writes today's case id; the recording has the old one
                    hook.route(s["seat"], text.replace(smoke.SOURCE_CASE, case), "smoke-test")
            kw["agents"] = {s["seat"]: f"agent-{s['seat']}" for s in ins["seats"]}
        elif ins["do"] == "resume":
            for s in ins["seats"]:
                text = memo_text(s["seat"], "memos/r2")
                if text is not None:
                    hook.route(s["seat"], text.replace(smoke.SOURCE_CASE, case), "smoke-test")
        elif ins["do"] in ("write", "fix"):
            from bb import skeleton
            p = config.ROOT / ins["path"]
            words = first_words if ins["do"] == "write" else "The team reads it in plain words."
            p.write_text(skeleton.stand_in_fill((p.parent / "skeleton.md").read_text(), words))
        ins = desknext.next_instruction(case, run, **kw)
    raise AssertionError(seen)


def test_start_makes_a_fresh_case_each_time(stage):
    now = desknext.datetime(2026, 12, 10, 14, tzinfo=desknext.timezone.utc)
    a = smoke.start(RUN, now)
    b = smoke.start("d20261210T150000Z", now)
    assert a["case"] == "smoke-20261210" and b["case"] == "smoke-20261210-2"
    q = json.loads((bbcase.case_path(a["case"]) / "question.json").read_text())
    assert q["case"] == a["case"] and q["tier"] == "standard"
    assert (bbcase.run_dir(a["case"], RUN) / "baseline_inputs.json").is_file()


def test_smoke_run_passes_with_no_card_push_or_ledger(stage):
    case = smoke.start(RUN)["case"]
    fin, seen = play(case, RUN)
    assert "write_cards" not in seen and "push" not in seen
    assert fin["closing"].startswith(f"Smoke check {case} PASS")
    summ = json.loads((stage / "ops" / "smoke" / f"{RUN}.json").read_text())
    assert summ["pass"] and summ["seats"] and set(summ["memos_filed"]) == set(summ["seats"])
    assert not list((stage / "ledger").rglob("*.jsonl")) if (stage / "ledger").exists() else True
    assert not (stage / "alerts").exists() or not list((stage / "alerts").rglob("*"))
    assert bbcase.read_phase(case)["phase"] == "published" and not bbcase.holds_lock(case, RUN)


def test_a_seat_with_no_memo_fails_the_smoke_check(stage):
    case = smoke.start(RUN)["case"]
    fin, _ = play(case, RUN, memo_text=lambda seat, sub: None if seat == "local-analyst" else recorded(seat, sub))
    assert "FAIL" in fin["closing"] and "local-analyst" in fin["closing"]


def test_smoke_flag_refuses_a_real_case(stage):
    import shutil
    dst = stage / "cases" / smoke.SOURCE_CASE
    dst.mkdir(parents=True)
    shutil.copy(rehearse.REPO / "cases" / smoke.SOURCE_CASE / "question.json", dst)
    with pytest.raises(ValueError):
        desknext.next_instruction(smoke.SOURCE_CASE, RUN, smoke=True, no_commit=True)


def test_a_lint_retry_keeps_the_first_failures_messages(stage):
    case = smoke.start(RUN)["case"]
    fin, seen = play(case, RUN, first_words="The low reaches 29 degrees tonight.")
    assert "fix" in seen and "PASS" in fin["closing"]
    summ = json.loads((stage / "ops" / "smoke" / f"{RUN}.json").read_text())
    assert summ["lint_tries"] == 2 and summ["lint_first_errors"]
    assert any("29" in e["text"] for e in summ["lint_first_errors"])


def test_a_review_redraft_is_not_a_lint_retry(stage):
    case = smoke.start(RUN)["case"]
    rdir = bbcase.run_dir(case, RUN)
    rdir.mkdir(parents=True, exist_ok=True)
    rows = [{"ok": True, "quick": True}, {"ok": True, "errors": []}, {"ok": True, "errors": []}]
    (rdir / "lint.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    st = {"case": case, "run": RUN, "status": "ok", "seats": {}, "log": [], "notes": []}
    summ = smoke.summary(st)
    assert summ["lint_tries"] == 1 and summ["redrafts"] == 1 and summ["lint_first_errors"] == []
    rows = [{"ok": False, "errors": [{"text": "29"}]}, {"ok": True}, {"ok": True}]
    (rdir / "lint.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    summ = smoke.summary(st)
    assert summ["lint_tries"] == 2 and summ["redrafts"] == 1 and summ["lint_first_errors"][0]["text"] == "29"
