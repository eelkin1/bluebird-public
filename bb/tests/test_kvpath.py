"""The lock's K-ville file list (step 2 L1, option b): generated, current, and split the way the addenda say."""

from bb import kvpath


def test_manifest_is_current():
    assert kvpath.stale() == [], "run python -m bb.kvpath write"


def test_protected_is_what_the_agents_may_do():
    m = kvpath.load()
    assert m["protected"] == [".claude/", ".mcp.json", "CLAUDE.md", "ops/hooks/", "ops/policy/", "config/budget.yaml"]


def test_kville_owned_files_are_tier1():
    t1 = kvpath.load()["tier1"]
    for f in ("bb/grace.py", "bb/gracerun.py", "bb/gracecard.py", "bb/kvtext.py", "bb/ladder.py", "bb/nightdesk.py",
              "bb/btwn3.py", "config/kville.yaml", "app/src/js/50-kville.js", "ops/run-steps/dispatch-afternoon.md",
              "ops/run-steps/dispatch-ladder.md", "bb/tests/fixtures/kvreplay/", "data/backtest/ecall/callmodel.json"):
        assert f in t1, f


def test_shared_code_is_tier2_not_frozen():
    m = kvpath.load()
    for f in ("bb/events.py", "bb/ledger.py", "bb/cards.py", "bb/render.py", "bb/config.py", "bb/wn3fetch.py",
              "bb/dispatch.py", "config/wn3.yaml", "config/places.yaml"):
        assert f in m["tier2"] and f not in m["tier1"], f
    # the desk keeps changing during the season: none of its modules are frozen
    for f in ("bb/desk.py", "bb/brief.py", "bb/briefing.py", "bb/scorecard.py"):
        assert not kvpath.covers(kvpath.enforced(), f), f


def test_runtime_records_never_listed():
    listed = sum(kvpath.load().values(), [])
    assert not any(p.startswith(kvpath._RUNTIME_DATA) for p in listed)


def test_covers_reads_folders():
    assert kvpath.covers([".claude/"], ".claude/agents/x.md")
    assert not kvpath.covers(["CLAUDE.md"], "CLAUDE.md.bak")
    assert kvpath.covers(["CLAUDE.md"], "CLAUDE.md")


def test_trace_is_static_and_reaches_the_models():
    mods = kvpath.trace(("gracerun",))
    assert {"grace", "btwn3", "config"} <= mods and "desk" not in mods


def test_run_step_modules_and_shared_extras_are_listed():
    """"""
    assert "appstate" in kvpath.run_step_modules()
    t2 = kvpath.load()["tier2"]
    for f in ("bb/appstate.py", "bb/desk.py", "ops/run-steps/taps.md", "app/src/js/55-settings.js"):
        assert f in t2, f
