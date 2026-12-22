""""""

import re

from bb import config, runmeta

FMT = re.compile(r"date -u \+([A-Za-z])%Y%m%dT%H%M%SZ")
RECORDS = ("bb.ledger", "ops/run-steps/taps.md", "bb.dispatch next")


def prompts():
    root = config.ROOT / "ops"
    return [p for p in sorted(root.rglob("*.md")) if any(r in p.read_text() for r in RECORDS)]


def test_every_prompt_that_files_records_builds_a_valid_run_id():
    found = 0
    for p in prompts():
        for letter in FMT.findall(p.read_text()):
            found += 1
            assert runmeta.valid_run_id(f"{letter}20261202T212226Z"), f"{p}: run id letter {letter!r}"
    assert found >= 2          # the afternoon dispatcher and the morning heartbeat


def test_afternoon_run_step_is_the_driver_loop():
    """Level 4.1 (rule B1): the afternoon run step only loops on the driver; the ledger's failure
    rule and the push decision's exit codes now live in bb/dispatchnext.py (test_dispatchnext)."""
    text = (config.ROOT / "ops/run-steps/dispatch-afternoon.md").read_text()
    assert len(text.splitlines()) <= 40
    assert "python -m bb.dispatch next --name afternoon --run RUN" in text and "600000" in text
    for do, flag in (("list_taps", "--taps listed"), ("write_cards", "--cards written"),
                     ("push", "--pushed sent"), ("done", "closing")):
        assert f"`{do}`" in text and flag in text
    for gone in ("bb.gracerun", "bb.alert outlook", "STATUS = failed"):
        assert gone not in text


def test_ladder_run_step_is_the_driver_loop():
    """Level 4.1 segment 6b: the ladder's run step only loops on bb.ladder next."""
    text = (config.ROOT / "ops/run-steps/dispatch-ladder.md").read_text()
    assert len(text.splitlines()) <= 40
    assert "python -m bb.ladder next --run RUN" in text and "600000" in text
    for do, flag in (("list_taps", "--taps listed"), ("write_cards", "--cards written"),
                     ("push", "--pushed sent"), ("done", "closing")):
        assert f"`{do}`" in text and flag in text
