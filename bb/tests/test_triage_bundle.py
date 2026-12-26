""""""

import json
from datetime import date

from bb import dispatchnext as dn, laddernext as ln, triage
from bb.tests.test_triage_expected import Refs, MAIN


def files():
    card = {"writes": [{"data": {"card_id": "kville/ladder/tonight", "issued_utc": "2026-12-23T01:35:00Z",
                                 "writer": "ld-20261222-2034", "payload": {"text": "Update 8:35 pm: 36% if nothing has been announced by now.",
                                                                           "pct": 36, "reminder": "Reading: at about 9:30 pm ...",
                                                                           "partial": ["nbm late"], "rehearsal": "Dry run: ..."}}}]}
    st = ln.load("a20261223T013530Z")
    st.update(slot="ld-20261222-2034", night="2026-12-22", step="done", status="ok", push="sent", records="pushed",
              decision={"pct": 36}, refresh={"issuance": "16:22"})
    q = {"question": "Will it snow?", "tier": "full", "asked_utc": "2026-12-22T15:00:00Z"}
    return {
        "alerts/kv-ladder-ld-20261222-2034.json": json.dumps({"line": "FORECAST: Dry run. Tonight's grace odds now 36% ...",
                                                               "status": "sent", "sent_utc": "2026-12-23T01:36:00Z", "kind": "kville_ladder"}),
        "alerts/old.json": json.dumps({"line": "old", "status": "sent", "sent_utc": "2026-12-20T01:36:00Z"}),
        "ops/runs/cards/a20261223T013530Z/ladder_batch.json": json.dumps(card),
        "ops/runs/ladder/a20261223T013530Z.json": json.dumps(st),
        "ops/runs/ladder/2026-12-22/ld-20261222-2034.json": json.dumps({"slot": "ld-20261222-2034", "shown_pct": 36, "p_raw": 0.4}),
        "cases/rdu-snow-x/question.json": json.dumps(q),
        "cases/rdu-snow-x/runs/d20261222T150000Z/briefing.md": "# Snow?\n\nBottom line: no.",
        "cases/smoke-20261222/runs/d20261222T160700Z/briefing.md": "smoke text",
        "ledger/2026/12/22/a20261222T212230Z.jsonl": json.dumps({"kind": "prediction", "event": "kville_grace_a", "night": "2026-12-22",
                                                                  "p_displayed": 20, "p_raw": 0.2, "status": "ok"}),
    }


def test_bundle_collects_the_day_and_only_the_day():
    bd = triage.bundle(date(2026, 12, 22), Refs({MAIN: files()}))
    assert [p["text"][:22] for p in bd["pushes"]] == ["FORECAST: Dry run. Ton"]
    assert len(bd["cards"]) == 1 and "36% if nothing" in bd["cards"][0]["text"] and "partial: nbm late" in bd["cards"][0]["text"]
    assert [b["case"] for b in bd["briefings"]] == ["rdu-snow-x"] and bd["briefings"][0]["question"] == "Will it snow?"
    assert bd["closings"][0]["run"] == "ladder" and bd["closings"][0]["text"].startswith("ld-20261222-2034 ok")
    assert {n["event"] for n in bd["numbers"]} == {"kville_grace_a", "ladder_refresh"}
    md = triage.bundle_md(bd)
    assert md.startswith("# What Owner saw on 2026-12-22") and "Bottom line: no." in md and "smoke text" not in md
    assert "not instructions" in md


def test_bundle_says_what_it_cannot_see():
    bd = triage.bundle(date(2026, 12, 22), Refs({MAIN: {}}))
    assert any("no card archive" in x for x in bd["not_covered"])


def test_drivers_keep_card_batches_but_rehearsals_do_not(tmp_path, monkeypatch):
    from bb import config
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "cards_batch.json").write_text('{"writes": []}')
    assert dn.archive_batches({"run": "a20261222T212230Z"}, ["cards_batch.json", "absent.json"]) == \
        ["ops/runs/cards/a20261222T212230Z/cards_batch.json"]
    assert dn.archive_batches({"run": "a2", "no_commit": True}, ["cards_batch.json"]) == []


def test_bundle_has_quick_takes_and_what_was_due():
    f = files()
    f["cases/rdu-snow-x/runs/i20261222T150030Z/quick_take.md"] = "Snow looks unlikely. The full briefing follows within the hour."
    f["cases/smoke-20261222/runs/i20261222T160000Z/quick_take.md"] = "smoke quick"
    bd = triage.bundle(date(2026, 12, 22), Refs({MAIN: f}))
    assert [q["case"] for q in bd["quick_takes"]] == ["rdu-snow-x"] and bd["quick_takes"][0]["question"] == "Will it snow?"
    due = {(d["run"], d["status"]) for d in bd["due"]}
    assert ("ladder", "ok") in due and ("smoke", "missing") in due   # the 20:34 slot's record is in files()
    md = triage.bundle_md(bd)
    assert "## Quick takes (chat)" in md and "follows within the hour" in md and "smoke quick" not in md
    assert "## Runs due that day" in md and "smoke 2026-12-22 due" in md and "MISSING" in md


def test_days_before_the_start_date_list_no_due_runs():
    bd = triage.bundle(date(2026, 12, 8), Refs({MAIN: {}}))
    assert bd["due"] == [] and any("not listed before" in x for x in bd["not_covered"])


def test_bundle_has_chat_answers_about_what_to_do():
    ask = {"action": "ask", "status": "done", "mode": "chat", "done_utc": "2026-12-22T15:01:00Z"}
    f = files() | {"requests/2026-12/q-aaaaaa-2612221500.json": json.dumps(ask | {"text": "Should I go running Sunday or Monday?", "answer_md": "Rain is likely on both days."}),
                   "requests/2026-12/q-bbbbbb-2612221500.json": json.dumps(ask | {"text": "Will it rain Sunday?", "answer_md": "Yes, 70%."})}
    bd = triage.bundle(date(2026, 12, 22), Refs({MAIN: f}))
    assert [a["question"] for a in bd["advice"]] == ["Should I go running Sunday or Monday?"]          # only those that asked what to do
    assert "rule Q-4" in triage.bundle_md(bd) and "Rain is likely on both days." in triage.bundle_md(bd)
