"""The Chief's runtime charter, the desk standards and CLAUDE.md."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANUAL = ROOT / "docs" / "plan" / "agent-manual"
SEP = "\n---\n\n"


def _after_separator(path: Path) -> str:
    text = path.read_text()
    assert SEP in text, f"{path.name} lost its overrides/manual separator"
    return text.split(SEP, 1)[1]


CHARTER = ROOT / "knowledge" / "chief.md"
LINE_BUDGET = 60


def test_runtime_charter_is_short():
    assert len(CHARTER.read_text().splitlines()) <= LINE_BUDGET


def test_runtime_charter_has_the_four_decisions_and_the_safety_lines():
    text = CHARTER.read_text()
    for part in ("## What the desk is for", "## Who does what", "## Safety lines",
                 "**The events**", "**Which moves stand.**", "**The words.**", "**The hand-offs, as told.**"):
        assert part in text
    for line in ("Never type a weather number", "evidence, never", "only with a line code printed",
                 "never run `git commit`", "Read-only on Owner's accounts", "Never write false state"):
        assert line in text
    assert "python -m bb.desk next" in text


def test_runtime_charter_carries_no_build_history():
    import re
    text = CHARTER.read_text()
    assert not re.search(r"\b[Ll]evel \d\.\d|\bJC-\d|\berrata \d|\bspike S\d", text)


def test_desk_standards_carry_the_manual_sections_unchanged():
    ov = (MANUAL / "00-overview-and-desk-standards.md").read_text()
    copied = _after_separator(ROOT / "knowledge" / "desk-standards.md")
    assert copied == ov[ov.index("## Desk standards"):]
    for heading in ("## Desk standards", "## The memo contract", "## Shared vocabulary"):
        assert heading in copied


def test_threshold_card_copy_is_in_config():
    import yaml

    cfg = yaml.safe_load((ROOT / "config" / "kville.yaml").read_text())
    assert cfg["threshold"]["card_copy"]


def test_claude_md_stays_short_and_neutral():
    text = (ROOT / "CLAUDE.md").read_text()
    lines = text.splitlines()
    assert len(lines) <= 35
    lowered = text.lower()
    for charter_word in ("you are the chief", "forecaster", "frame the events", "quick take"):
        assert charter_word not in lowered
    assert "canary" not in lowered  # the spike marker was removed at the lock (step 2 L1)
