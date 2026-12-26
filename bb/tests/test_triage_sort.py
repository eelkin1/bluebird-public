""""""

from datetime import datetime, timedelta, timezone

from bb import triage

T0 = datetime(2026, 12, 22, 16, 45, tzinfo=timezone.utc)


def F(run="afternoon", kind="partial", sev="flaw", detail="snapshots: KeyError 'x'", slot=None):
    return triage.Flaw(run, kind, sev, "origin/main:x", detail, slot)


def test_new_flaw_goes_in_the_fix_batch_and_twice_in_one_sweep_counts_once():
    lines, acts = triage.sort([F(slot="a"), F(slot="b")], [], T0, "t1")
    assert len(lines) == 1 and len(acts["fix_batch"]) == 1 and acts["fix_batch"][0]["label"] == "fix_alone"


def test_labels():
    tc = triage.triage_settings()
    assert triage.label(F(kind="push_failed", sev="failure"), T0, tc) == "fix_alone"      # broken: fix, one line
    assert triage.bin_of(F(kind="push_failed", sev="failure"), T0, tc) == "broken"
    assert triage.label(F(kind="odd_jump"), T0, tc) == "ask_owner"
    assert triage.label(F(kind="mystery"), T0, tc) == "ask_owner"                 # unknown kinds: ask
    assert triage.label(F(detail="grace try 2: HTTPError: HTTP Error 503: Service Unavailable"), T0, tc) == "outside"
    q = triage.reviewer_findings([{"product": "briefing", "problem": "doesn't answer when", "needs_owner": False}])[0]
    assert triage.label(q, T0, tc) == "fix_alone"
    q = triage.reviewer_findings([{"product": "briefing", "problem": "misleading odds wording"}])[0]
    assert triage.label(q, T0, tc) == "ask_owner"
    q = triage.reviewer_findings([{"product": "briefing", "problem": "odds wording", "bin": "broken"}])[0]
    assert triage.label(q, T0, tc) == "fix_alone"           # the reviewer says a decided rule is broken
    q = triage.reviewer_findings([{"product": "briefing", "problem": "which number leads", "bin": "his"}])[0]
    assert triage.label(q, T0, tc) == "ask_owner"
    q = triage.reviewer_findings([{"product": "flip_push", "problem": "x", "rule": "K-1", "bin": "broken"}])[0]
    assert triage.bin_of(q, T0, tc) == "his"


def test_season_freeze_sends_number_path_fixes_to_owner():
    tc = triage.triage_settings()
    season = datetime(2027, 1, 20, 17, tzinfo=timezone.utc)
    assert triage.label(F(run="ladder", kind="partial"), season, tc) == "ask_owner"
    assert triage.label(F(run="smoke", kind="retry"), season, tc) == "fix_alone"
    assert triage.label(F(run="ladder", kind="partial"), T0, tc) == "fix_alone"


def test_outside_problem_escalates_on_the_second_day():
    f = F(detail="fetch: ConnectionResetError (nomads)")
    l1, a1 = triage.sort([f], [], T0, "t1")
    assert a1["watching"] and not a1["tell_owner"]
    l2, a2 = triage.sort([f], l1, T0 + timedelta(hours=2), "t2")                 # same day: still watching
    assert a2["watching"]
    l3, a3 = triage.sort([f], l1 + l2, T0 + timedelta(days=1), "t3")
    assert a3["tell_owner"] and a3["tell_owner"][0]["days_seen"] == 2


def test_notice_acted_on_only_when_it_recurs():
    n = F(kind="slow", sev="notice", detail="took 31 min (limit 25)")
    state = []
    for i in range(3):
        lines, acts = triage.sort([n], state, T0 + timedelta(days=i), f"t{i}")
        state += lines
    assert not acts["watching"] and acts["fix_batch"][0]["times_seen"] == 3


def test_fixing_resolved_muted(tmp_path):
    f = F()
    lines, _ = triage.sort([f], [], T0, "t1")
    (tmp_path / "findings").mkdir()
    (tmp_path / "findings" / "t1.jsonl").write_text("".join(__import__("json").dumps(x) + "\n" for x in lines))
    triage.mark(tmp_path, [f.fingerprint], "fixing", "fix1", T0 + timedelta(hours=1))
    _, acts = triage.sort([f], triage.read_state(tmp_path), T0 + timedelta(days=1), "t2")
    assert acts["already_fixing"] and not acts["fix_batch"]
    triage.mark(tmp_path, [f.fingerprint], "resolved", "fix1", T0 + timedelta(days=1, hours=2), "PR merged")
    _, acts = triage.sort([f], triage.read_state(tmp_path), T0 + timedelta(days=2), "t3")
    assert acts["fix_batch"][0]["regressed"] is True
    triage.mark(tmp_path, [f.fingerprint], "muted", "owner", T0 + timedelta(days=2, hours=1), "Owner: ignore")
    _, acts = triage.sort([f], triage.read_state(tmp_path), T0 + timedelta(days=3), "t4")
    assert acts["muted"] and not acts["fix_batch"]


def test_missing_runs_become_findings():
    e = triage.Expect("smoke", "2026-12-22", T0, "ops/smoke/d20261222T*.json", "origin/main")
    f = triage.missing_as_flaws([e])[0]
    assert f.kind == "missing" and f.severity == "failure" and triage.label(f, T0, triage.triage_settings()) == "fix_alone"


def test_cli_sort_and_mark(tmp_path, monkeypatch):
    from bb.tests.test_triage_expected import Refs
    monkeypatch.setattr(triage, "GitRefs", lambda: Refs({}))
    assert triage.main(["sort", "--state", str(tmp_path), "--run", "t20261222T164500Z", "--now", "2026-12-22T16:45:00Z",
                        "--no-fetch"]) == 0
    rep = __import__("json").loads((tmp_path / "reports" / "t20261222T164500Z.json").read_text())
    assert {f["run"] for f in rep["fix_batch"]} >= {"watch", "smoke"}          # nothing on the empty refs
    fp = rep["fix_batch"][0]["fingerprint"]
    assert triage.main(["mark", "--state", str(tmp_path), "--run", "fix1", "--event", "fixing", fp]) == 0
    assert any(x["event"] == "fixing" for x in triage.read_state(tmp_path))


def test_what_the_doctor_finds_goes_to_the_fix_thread(monkeypatch, tmp_path):
    from bb import doctor
    from bb.tests.test_triage_expected import Refs
    fault = doctor.Fault("failure", "config/x.yaml doesn't load", "ScannerError", "Revert the last change.", "R9")
    monkeypatch.setattr(doctor, "OWN", (lambda **_: [fault],))
    (f,) = triage.doctor_flaws(T0, Refs({}))
    tc = triage.triage_settings()
    assert triage.bin_of(f, T0, tc) == "broken" and triage.root_of(f, tc) == "doctor: config/x.yaml doesn't load"
    lines, acts = triage.sort([f], [], T0, "t20261222T164500Z")
    text = triage.brief({"run": "t20261222T164500Z", "now": "2026-12-22T16:45:00Z", **acts}, tmp_path)
    assert "Doctor suggests: Revert the last change." in text and "bb.doctor" in text


def test_checks_the_watcher_already_makes_are_not_filed_twice():
    from bb import doctor
    assert not {c.__name__ for c in doctor.OWN} & {"check_runs", "check_pushes", "check_smoke"}     # bb.triage files these itself


def test_resolved_finding_on_the_same_old_record_is_not_a_regression():
    """Fix thread t20261212T174717Z"""
    old = triage.Flaw("plans", "failed", "failure", "origin/main:ops/runs/context/c20261211T234141Z.json", "x")
    new = triage.Flaw("plans", "failed", "failure", "origin/main:ops/runs/context/c20261213T120556Z.json", "x")
    state = [{"event": "seen", "fingerprint": old.fingerprint, "at_utc": "2026-12-12T12:48:37Z", "label": "fix_alone"},
             {"event": "resolved", "fingerprint": old.fingerprint, "at_utc": "2026-12-12T13:05:00Z"}]
    _, acts = triage.sort([old], state, datetime(2026, 12, 12, 17, 47, tzinfo=timezone.utc), "t2")
    assert acts["fix_batch"] == [] and len(acts["resolved_stale"]) == 1
    _, acts = triage.sort([new], state, datetime(2026, 12, 13, 17, 47, tzinfo=timezone.utc), "t3")
    assert acts["fix_batch"][0]["regressed"] is True


def test_resolved_late_slot_claim_is_not_reported_again():
    """Fix thread t20261215T174718Z"""
    old = triage.Flaw("dm", "late_claim", "notice", "origin/main:ops/runs/slots/dm-20261212.json",
                      "slot claimed 1222 min late", "dm-20261212", at=datetime(2026, 12, 13, 8, 34, 56, tzinfo=timezone.utc))
    state = [{"event": "seen", "fingerprint": old.fingerprint, "at_utc": d, "label": "outside"}
             for d in ("2026-12-13T12:48:39Z", "2026-12-14T12:49:34Z")]
    state.append({"event": "resolved", "fingerprint": old.fingerprint, "at_utc": "2026-12-14T12:51:36Z"})
    _, acts = triage.sort([old], state, datetime(2026, 12, 15, 17, 47, tzinfo=timezone.utc), "t4")
    assert acts["tell_owner"] == [] and len(acts["resolved_stale"]) == 1
    new = triage.Flaw("dm", "late_claim", "notice", "origin/main:ops/runs/slots/dm-20261216.json",
                      "slot claimed 95 min late", "dm-20261216", at=datetime(2026, 12, 16, 13, 47, tzinfo=timezone.utc))
    _, acts = triage.sort([new], state, datetime(2026, 12, 16, 17, 47, tzinfo=timezone.utc), "t5")
    assert acts["resolved_stale"] == []


# ---- step 1 F3: root causes, resolved on the next live day, stale citations ----------------------------------

def test_root_causes_group_across_days_and_rules():
    tc = triage.triage_settings()
    late = triage.reviewer_findings([{"product": "briefing", "problem": "push 46 minutes after", "rule": "B-8"}])[0]
    assert triage.root_of(late, tc) == "briefing-late"
    assert triage.root_of(F(run="morning", kind="failed"), tc) == "briefing-late"
    other = triage.reviewer_findings([{"product": "briefing", "problem": "never answers when", "rule": "B-1"}])[0]
    assert triage.root_of(other, tc) == "rule B-1"
    assert triage.root_of(F(run="smoke", kind="retry"), tc) == "smoke:retry"
    _, acts = triage.sort([late, F(run="morning", kind="failed"), other], [], T0, "t1")
    assert acts["roots"][0] == {"root": "briefing-late", "findings": 2, "days": 1}


def test_fixed_resolves_only_when_the_next_live_day_is_clean():
    tc = triage.triage_settings()
    f = F(run="smoke", kind="retry")
    q = triage.reviewer_findings([{"product": "briefing", "problem": "jargon", "rule": "G-5"}])[0]
    lines, _ = triage.sort([f, q], [], T0, "t1")
    fixed = [{"event": "fixed", "fingerprint": x.fingerprint, "at_utc": "2026-12-22T15:00:00Z", "run": "fix-t1"}
             for x in (f, q)]
    same_day = T0.replace(hour=20)
    _, acts = triage.sort([], lines + fixed, same_day, "t2")
    assert acts["resolved"] == []                                   # not before a later day
    nxt = T0 + timedelta(days=1)
    new, acts = triage.sort([], lines + fixed, nxt, "t3")
    assert [r["fingerprint"] for r in acts["resolved"]] == [f.fingerprint]
    new, acts = triage.sort([], lines + fixed, nxt, "t4", reviewed=True)
    assert {r["fingerprint"] for r in acts["resolved"]} == {f.fingerprint, q.fingerprint}
    _, acts = triage.sort([f], lines + fixed, nxt, "t5")            # seen again after the fix: back in the batch
    assert acts["fix_batch"][0]["regressed"] and acts["resolved"] == []


def test_a_finding_citing_a_file_main_no_longer_has_is_stale():
    from bb.tests.test_triage_expected import Refs
    refs = Refs({"origin/main": {"cases/a/runs/d1/briefing.md": "x"}})
    keep, stale = triage.stale_citations([{"where": "cases/a/runs/d1/briefing.md"}, {"where": "cards/now/gone.json"},
                                          {"where": "missing: the 7 am push"}, {"where": ""}], refs)
    assert [k["where"] for k in keep] == ["cases/a/runs/d1/briefing.md", "missing: the 7 am push", ""]
    assert "not on origin/main" in stale[0]["reasons"][0]


def test_a_missing_run_is_dated_by_when_it_was_due():
    """Fix thread t20261225T125152Z"""
    def gone(day):
        due = datetime(2026, 12, day, 1, 24, tzinfo=timezone.utc)
        return triage.missing_as_flaws([triage.Expect("ladder", f"ld-{day}", due, "p", "origin/main")])[0]
    old, new = gone(23), gone(25)
    state = [{"event": "seen", "fingerprint": old.fingerprint, "at_utc": "2026-12-24T12:52:57Z", "label": "fix_alone"},
             {"event": "fixed", "fingerprint": old.fingerprint, "at_utc": "2026-12-24T13:33:46Z"}]
    now = datetime(2026, 12, 25, 12, 53, tzinfo=timezone.utc)
    _, acts = triage.sort([old], state, now, "t2")
    assert acts["fix_batch"] == [] and len(acts["resolved_stale"]) == 1
    _, acts = triage.sort([old, new], state, now, "t3")                    # the old one must not hide the new one
    assert [r["slot"] for r in acts["fix_batch"]] == ["ld-25"]


def test_an_answer_that_missed_is_fixed_not_asked_about():
    tc = triage.triage_settings()
    assert triage.bin_of(F(run="answers", kind="not_answered"), T0, tc) == "broken"
    assert triage.bin_of(F(kind="mystery"), T0, tc) == "his"


def test_a_failed_push_that_arrived_another_way_is_no_finding():
    import json
    docs = {"alerts/brief-elm-d1.json": {"status": "failed"}}
    class Refs:  # noqa: E306
        def read(self, ref, p): return json.dumps(docs[p])
    ready, fail = ("alerts/brief-elm-d1.json", "briefing_ready"), ("alerts/brief-fail-elm-d1.json", "briefing_failed")
    said = lambda a: triage._said_since(*a, Refs(), "main", list(docs))  # noqa: E731
    assert not said(ready) and not said(fail)
    docs["alerts/brief-elm-d1-again1.json"] = {"status": "sent"}
    assert said(ready) and not said(fail)
    docs["alerts/brief-elm-d1.json"] = {"status": "sent"}
    assert said(fail)
