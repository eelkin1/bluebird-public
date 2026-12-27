""""""

import json
from datetime import datetime, timezone
from pathlib import Path

from bb import dispatchnext as dn, laddernext as ln, triage
from bb.tests.test_triage_expected import Refs, MAIN, cfg

FIX = Path(__file__).parent / "fixtures" / "triage"
NOW = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc)


def kinds(fl):
    return sorted((f.run, f.kind) for f in fl)


def test_real_smoke_record_lint_retry_is_found_once():
    rec = (FIX / "smoke_d20261209T212118Z.json").read_text()
    fl = triage.flaws(NOW, Refs({MAIN: {"ops/smoke/d20261209T212118Z.json": rec}}), cfg(start_date="2026-12-09"))
    assert kinds(fl) == [("smoke", "retry")] and fl[0].detail == "draft lint needed 2 tries"
    assert fl[0].extra["first_try"][0].startswith("not recorded")


def test_failed_smoke_and_hard_step_failure():
    rec = json.loads((FIX / "smoke_d20261209T212118Z.json").read_text())
    rec.update(lint_tries=1, steps=rec["steps"][:16] + ["lint: exit 0"] + rec["steps"][18:] + ["card: exit 2"])
    fl = triage.flaws(NOW, Refs({MAIN: {"ops/smoke/d20261209T212118Z.json": json.dumps(rec)}}), cfg(start_date="2026-12-09"))
    assert ("smoke", "step_failed") not in kinds(fl)     # card passed earlier in the run: counted as retried
    rec["steps"].append("usage: exit 1")
    fl = triage.flaws(NOW, Refs({MAIN: {"ops/smoke/d20261209T212118Z.json": json.dumps(rec)}}), cfg(start_date="2026-12-09"))
    assert kinds(fl) == [("smoke", "step_failed")] and "usage: exit 1" in fl[0].detail
    rec.update(**{"pass": False, "problems": ["memo missing: red-team"]})
    fl = triage.flaws(NOW, Refs({MAIN: {"ops/smoke/d20261209T212118Z.json": json.dumps(rec)}}), cfg(start_date="2026-12-09"))
    assert ("smoke", "failed") in kinds(fl) and fl[0].severity == "failure"


def afternoon(**kw):
    st = dn.load("a20261209T212230Z", "afternoon")
    st.update({"slot": "da-20261209", "step": "done", "updated_utc": "2026-12-09T21:27:00Z", **kw})
    return {"ops/runs/dispatch/a20261209T212230Z.json": json.dumps(st)}


def test_clean_afternoon_has_no_flaws_and_real_slot_marker_is_on_time():
    files = {**afternoon(), "ops/runs/slots/da-20261209.json": (FIX / "slot_da-20261209.json").read_text()}
    assert triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09")) == []


def test_afternoon_failure_partial_push_and_slowness():
    files = afternoon(status="failed", reason="grace_failed", notes=["grace try 2: IEM reset"],
                      partial=["snapshots: timeout"], fail_push="failed", updated_utc="2026-12-09T21:52:00Z")
    fl = triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09"))
    assert kinds(fl) == [("afternoon", "failed"), ("afternoon", "partial"), ("afternoon", "push_failed"),
                         ("afternoon", "slow")]
    assert "IEM reset" in fl[0].detail


def test_unfinished_run_is_a_failure():
    files = afternoon(step="grace")
    assert kinds(triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09"))) == [("afternoon", "unfinished")]


def refresh(slot, pct, wn3="12Z", push=False):
    return {"slot": slot, "slot_utc": f"2026-12-23T0{slot[-4:-2] if slot[-4:] < '1200' else ''}0:00:00Z",
            "shown_pct": pct, "wn3_run": wn3, "shadow_q": {"s12": 0.1, "s18": 0.1}, "decision": {"push": push}}


def test_ladder_refresh_flaws():
    recs = {}
    for i, (h, pct, wn3) in enumerate((("1934", 20, "12Z"), ("2034", 22, "12Z"), ("2134", 55, None), ("2234", 50, "18Z"))):
        r = refresh(f"ld-20261222-{h}", pct, wn3)
        r["slot_utc"] = f"2026-12-23T0{i}:34:00Z"
        recs[f"ops/runs/ladder/2026-12-22/ld-20261222-{h}.json"] = json.dumps(r)
    fl = triage.flaws(datetime(2026, 12, 23, 6, tzinfo=timezone.utc), Refs({MAIN: recs}), cfg(start_date="2026-12-22"))
    assert kinds(fl) == [("ladder", "odd_jump"), ("ladder", "wn3_missing")]
    assert {f.slot for f in fl} == {"ld-20261222-2134"}


def test_ladder_state_note_and_unconfirmed_push():
    st = ln.load("a20261223T013530Z")
    st.update(slot="ld-20261222-2034", step="done", notes=["readings context failed: boom"],
              updated_utc="2026-12-23T01:37:00Z")
    alert = {"alert_id": "kv-ladder-ld-20261222-2034", "kind": "kville_ladder", "status": "sending",
             "sending_utc": "2026-12-23T01:36:00Z", "slot": "ld-20261222-2034"}
    files = {"ops/runs/ladder/a20261223T013530Z.json": json.dumps(st), "alerts/kv-ladder-ld-20261222-2034.json": json.dumps(alert)}
    fl = triage.flaws(datetime(2026, 12, 23, 3, tzinfo=timezone.utc), Refs({MAIN: files}), cfg(start_date="2026-12-22"))
    assert kinds(fl) == [("alert", "push_unconfirmed"), ("ladder", "note")]


def test_context_gap_after_a_day():
    line = {"tap_id": "r1", "read_utc": "2026-12-22T02:31:00Z", "night": "2026-12-21", "filled_utc": "2026-12-22T03:34:00Z",
            "context": {"krdu_k": 278.0}, "gaps": ["rtma: idx: HTTPError"]}
    files = {"data/kville/readings_context/2026-12-21/a20261222T033400Z.jsonl": json.dumps(line)}
    early = triage.flaws(datetime(2026, 12, 22, 12, tzinfo=timezone.utc), Refs({MAIN: files}), cfg(start_date="2026-12-21"))
    late = triage.flaws(datetime(2026, 12, 23, 4, tzinfo=timezone.utc), Refs({MAIN: files}), cfg(start_date="2026-12-21"))
    assert early == [] and kinds(late) == [("readings", "context_gap")] and "rtma_k" in late[0].detail


def test_fingerprint_ignores_numbers():
    a = triage.Flaw("smoke", "retry", "flaw", "x", "draft lint needed 2 tries")
    b = triage.Flaw("smoke", "retry", "flaw", "y", "draft lint needed 3 tries")
    assert a.fingerprint == b.fingerprint



def test_hook_error_file_is_a_failure():
    files = {"ops/runs/hook-errors/h20261209T210000Z-77.txt": "hook: memo_capture\nTraceback ...\nModuleNotFoundError: No module named 'pint'\n",
             "ops/runs/hook-errors/h20261101T000000Z-1.txt": "old"}
    fl = [f for f in triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09")) if f.run == "hooks"]
    assert [(f.kind, f.severity) for f in fl] == [("hook_error", "failure")] and "pint" in fl[0].detail


def test_seat_memo_without_audit_lines_means_hooks_not_live():
    idx = "\n".join(json.dumps({"ts": "2026-12-09T20:10:00.123456Z", "seat": s}) for s in ("local-analyst", "red-team"))
    aud = json.dumps({"ts": "2026-12-09T20:05:00Z", "agent_type": "local-analyst", "decision": "ran"})
    files = {"ops/runs/memos/sess1/index.jsonl": idx, "ops/runs/audit/sess1.jsonl": aud}
    fl = [f for f in triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09")) if f.run == "hooks"]
    assert [f.kind for f in fl] == ["hooks_not_live"] and "red-team" in fl[0].detail
    files["ops/runs/audit/sess1.jsonl"] += "\n" + aud.replace("local-analyst", "red-team")
    assert [f for f in triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09")) if f.run == "hooks"] == []


def test_the_kville_night_team_is_matched_by_seat():
    """"""
    idx = "\n".join(json.dumps({"ts": "2026-12-09T20:10:00.123456Z", "seat": s}) for s in ("wildcard", "red-team"))
    aud = json.dumps({"ts": "2026-12-09T20:05:00Z", "agent_type": "kville-v1-red-team", "decision": "ran"}) + "\n" + \
        json.dumps({"ts": "2026-12-09T20:05:00Z", "agent_type": None, "decision": "ran"})
    files = {"ops/runs/memos/sess1/index.jsonl": idx, "ops/runs/audit/sess1.jsonl": aud}
    fl = [f for f in triage.flaws(NOW, Refs({MAIN: files}), cfg(start_date="2026-12-09")) if f.run == "hooks"]
    assert len(fl) == 1 and "wildcard" in fl[0].detail


# ---- level 4.3: the 7:05 Registrar run ---------------------------------------------------------------

def test_plans_run_flaws():
    def st(**kw):
        base = {"run": "c20261209T120500Z", "step": "done", "status": "ok", "report": {"read": {"calendar": "ok"}},
                "audit": {"files": 1, "used": ["Read"], "denied": [], "outside_list": [], "ok": True}}
        return json.dumps({**base, **kw})
    p = "ops/runs/context/c20261209T120500Z.json"
    flaws = lambda text: [(f.run, f.kind) for f in triage.flaws(NOW, Refs({MAIN: {p: text}}), cfg(start_date="2026-12-09"))
                          if f.run in ("plans", "hooks")]
    assert flaws(st()) == []
    assert flaws(st(status="partial", report={"read": {"calendar": "failed", "gmail": "ok"}})) == [("plans", "partial")]
    assert flaws(st(status="failed", report={"error": "the 7:05 run can see connectors it shouldn't have: Slack"})) == [("plans", "failed")]
    assert flaws(st(step="cards")) == [("plans", "unfinished")]
    assert flaws(st(audit={"files": 1, "outside_list": ["mcp__Gmail__send_message"]})) == [("plans", "tool_outside_list")]
    assert flaws(st(audit={"files": 0, "outside_list": []})) == [("hooks", "hooks_not_live")]
    assert flaws(st(audit={"files": 1, "outside_list": [], "blocked": ["mcp__Gmail__send_message"]})) == [("plans", "tool_blocked")]
    assert flaws(st(tool_check={"new": ["brand_new"], "missing": [], "note": None})) == [("plans", "connector_new")]
    assert flaws(st(tools_unlisted=["mcp__Gmail__new_writer"])) == [("plans", "tool_unlisted")]
    assert flaws(st(report={"read": {"calendar": "ok"}, "cancelled": ["ev-20261227-kbos"]})) == [("plans", "plan_cancelled")]
