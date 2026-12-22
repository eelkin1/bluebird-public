"""The K-ville replay check (step 1 F1 item 1): today's code must reproduce the pinned K-ville numbers,
cards and pushes exactly. A failure here means shared code changed what K-ville shows or sends."""

import json
import shutil
import subprocess
from datetime import datetime, timezone

import pytest

from bb import kvpath, kvreplay


def _status() -> str:
    return subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=kvreplay.REPO,
                          capture_output=True, text=True).stdout


def test_kville_replay_matches_pin():
    before = _status()
    pinned = kvreplay.load_pin()
    with kvpath.opened() as read:
        now = kvreplay.capture()
    failing = {c: r["problems"] for c, r in now.items() if not r["pass"]}
    assert not failing, f"rehearsal cases fail: {failing}"
    diffs = kvreplay.compare(pinned["cases"], now)
    report = "\n".join(f"{c}:\n  " + "\n  ".join(d) for c, d in diffs.items())
    assert not diffs, (f"K-ville output differs from the pin taken at {pinned['pinned_at']} "
                       f"(python -m bb.kvreplay diff CASE for detail):\n{report}")
    assert _status() == before, "the replay touched the repo (rule B10)"
    # the lock's file list still covers every config and data file the K-ville path read
    listed = sum(kvpath.load().values(), [])
    missing = sorted(f for f in read if not f.startswith(kvpath._RUNTIME_DATA) and not kvpath.covers(listed, f))
    assert not missing, f"ops/policy/kville_path.txt misses {missing}: run python -m bb.kvpath write"


def test_pin_covers_both_rehearsal_sets():
    cases = kvreplay.load_pin()["cases"]
    assert "ladder/golden-night" in cases and "afternoon/shift-night" in cases
    # the golden night's outlook push and its number are in the pin
    pm = cases["afternoon/shift-night"]
    assert any("43%" in m for m in pm["pushes"])
    assert any(p.startswith("ledger/") for p in pm["files"])


def test_pin_covers_the_shipped_path_and_the_four_fallbacks():
    cases = kvreplay.load_pin()["cases"]
    for cid in ("recorded/afternoon-2026-01-23", "recorded/afternoon-2026-01-24", "recorded/afternoon-2025-01-19",
                "recorded/ladder-2026-01-23-18z", "fallback/weathernext-absent", "fallback/ecmwf-absent",
                "fallback/ladder-ecmwf-absent", "fallback/18z-late", "fallback/winter-precip-2026-02-04"):
        assert cid in cases and cases[cid]["pass"], cid

    def night1(cid):
        g = cases[cid]["files"]["out/grace.json"]["nights"][0]
        return g["model"], g["payload"].get("night1_model_note")
    assert night1("recorded/afternoon-2026-01-23") == ("S", None)          # the shipped model, WeatherNext in
    assert night1("fallback/weathernext-absent")[0] == "B"
    assert night1("fallback/ecmwf-absent")[0] == "A"
    lead2 = cases["recorded/afternoon-2026-01-23"]["files"]["out/grace.json"]["nights"][1]
    assert lead2["payload"]["lead_model"] == "C"                            # nights 2-7 with the WN3 grid


def test_compare_names_a_changed_number():
    a = {"c": {"files": {"alerts/x.json": {"pct": 43, "line": "43%"}}, "pushes": ["43%"]}}
    b = {"c": {"files": {"alerts/x.json": {"pct": 44, "line": "43%"}}, "pushes": ["43%"]}}
    d = kvreplay.compare(a, b)
    assert d == {"c": [".files.alerts/x.json.pct: 43 -> 44"]}
    assert kvreplay.compare(a, a) == {}
    assert "case not in the pin" in kvreplay.compare({}, a)["c"][0]


def test_stable_rounds_floats_and_reads_jsonl():
    assert kvreplay.stable('{"p": 0.12345678901234}', "a.json") == {"p": 0.123456789}
    assert kvreplay.stable('{"a": 1}\n\n{"a": 2}\n', "l.jsonl") == [{"a": 1}, {"a": 2}]


def test_frozen_clock_reaches_bb_modules():
    from bb import cards
    at = datetime(2026, 1, 23, 21, 22, 40, tzinfo=timezone.utc)
    with kvreplay.frozen_clock(at):
        assert cards.datetime.now(timezone.utc) == at
    assert cards.datetime is datetime


def test_capture_sees_a_clock_change():
    """The capture is not blind: the same scripted case on another clock differs from the pin."""
    pinned = kvreplay.load_pin()["cases"]
    cid = "afternoon/quiet-night"          # stamps its cards with the wall clock (grace already cached)
    store: dict = {}
    pushes: list = []
    run = {c: (r, at) for c, r, at in kvreplay.cases()}[cid][0]
    with kvreplay._capturing(store, pushes), kvreplay.frozen_clock(datetime(2027, 1, 15, tzinfo=timezone.utc)):
        res = run()
    now = {cid: {"pass": res["pass"], "problems": res["problems"], "pushes": pushes, "files": store["files"]}}
    assert kvreplay.compare({cid: pinned[cid]}, now)


def test_compare_names_where_a_list_parts():
    d = kvreplay.compare({"c": {"e": [1, 2, 3]}}, {"c": {"e": [1, 9, 2, 3]}})
    assert d["c"] == [".e: 3 items -> 4; first difference at [1]: 2 -> 9"]


def _playwright() -> bool:
    node = shutil.which("node")
    return bool(node) and subprocess.run([node, "-e", "require('playwright')"], capture_output=True,
                                         cwd=kvreplay.REPO / "app").returncode == 0


@pytest.mark.skipif(not _playwright(), reason="node or playwright not available")
def test_kville_tab_draws_as_pinned():
    """The K-ville tab drawn from the pinned K-ville cards (5 card sets, phone day/night and desktop) matches the
    pinned elements one by one. Before the lock a page change that moves the K-ville tab is re-pinned with
    `python -m bb.kvreplay pin --note ...` and the diff reviewed; from the lock, in season, K-ville is excluded
    from screen-wide changes (next-phase addendum change 2) and a difference here blocks the merge."""
    pinned = kvreplay.load_tab_pin()["renders"]
    now = kvreplay.render_tab()
    errs = {f"{r}/{v}": x["errors"] for r, views in now.items() for v, x in views.items() if x["errors"]}
    assert not errs, f"the page reported errors: {errs}"
    diffs = kvreplay.compare(pinned, now, limit=10)
    report = "\n".join(f"{c}:\n  " + "\n  ".join(d) for c, d in diffs.items())
    assert not diffs, f"the K-ville tab draws differently from the pin (python -m bb.kvreplay tab):\n{report}"


def test_tab_card_sets_hold_tonight_and_the_ladder():
    cases = kvreplay.load_pin()["cases"]
    ids = {c["card_id"] for c in kvreplay.tab_cards(cases, kvreplay.TAB_CASES[0][1])}
    assert {"kville/grace/night1", "kville/grace/night7", "kville/ladder/tonight", "kville/track/record"} <= ids
    assert "kville/grace/night1" not in {c["card_id"] for c in kvreplay.tab_cards(cases, ["afternoon/grace-down"])}


def test_taps_still_turn_into_the_same_kville_state():
    """"""
    assert kvreplay.appstate_capture() == json.loads(kvreplay.APPSTATE_PIN.read_text())
