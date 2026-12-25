"""The offline question-matrix rehearsal (desk reliability segments 5-6, addendum rule B5): every
scenario must end where it says it should. Live /brief questions wait on this passing."""

import pytest

from bb import config, rehearse


@pytest.mark.parametrize("sc", rehearse.SCENARIOS, ids=lambda s: s.id)
def test_scenario_passes(sc):
    res = rehearse.run_one(sc)
    assert res["pass"], (res["outcome"], res["stopped_at"], res["detail"], res["problems"])


def test_rehearsal_leaves_the_repo_alone():
    root = config.ROOT
    rehearse.run_one(rehearse.SCENARIOS[0])
    assert config.ROOT == root


def test_a_broken_step_is_caught(monkeypatch):
    """The harness itself must fail a scenario when a step breaks (not pass silently)."""
    from bb import assemble
    monkeypatch.setattr(assemble, "main", lambda argv: 1)
    res = rehearse.run_one(rehearse.SCENARIOS[0])
    assert res["outcome"] == "rendered" and not res["pass"] and "assemble_failed" in str(res["problems"])
