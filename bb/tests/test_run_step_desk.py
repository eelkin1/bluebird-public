"""The desk run step is the driver loop (desk reliability segment 12, addendum rule B1): about 40
lines, and every instruction the driver can print is covered."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STEP = (ROOT / "ops" / "run-steps" / "desk-briefing.md").read_text()


def test_run_step_is_short():
    assert len(STEP.splitlines()) <= 45


def test_every_driver_instruction_is_in_the_run_step():
    src = (ROOT / "bb" / "desknext.py").read_text()
    dos = set(re.findall(r'"do": "([a-z_]+)"', src))
    assert {"spawn", "resume", "decide", "write", "fix", "review", "write_cards", "push", "done",
            "run_background", "wait"} <= dos
    for d in dos:
        assert f"`{d}`" in STEP, d


def test_run_step_flags_match_the_driver():
    for flag in ("--agent", "--reject", "--accept-novel", "--redraft", "--cards", "--pushed"):
        assert flag in STEP
        assert f'"{flag}"' in (ROOT / "bb" / "desknext.py").read_text()


def test_driver_points_to_the_card_section_by_its_name():
    assert "Writing cards to the app" in STEP
    assert "Writing cards to the app" in (ROOT / "bb" / "desknext.py").read_text()
