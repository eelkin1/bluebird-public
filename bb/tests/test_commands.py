"""Shortcut commands (level 3.3; Product Document section 17): each points at a run step that
exists, passes MODE and QUESTION, and none may push."""

from bb import config

CMDS = config.ROOT / ".claude" / "commands"


def test_intake_commands_point_at_the_intake_step():
    for name, mode in (("ask", "ask"), ("quick", "quick"), ("brief", "brief")):
        text = (CMDS / f"{name}.md").read_text()
        assert f"MODE = {mode}." in text and "QUESTION = $ARGUMENTS" in text
        assert "ops/run-steps/intake.md" in text and "never" in text
    assert (config.ROOT / "ops" / "run-steps" / "intake.md").is_file()


def test_why_is_read_only_and_no_command_pushes():
    assert "Read-only" in (CMDS / "why.md").read_text()
    for f in CMDS.glob("*.md"):
        assert "PushNotification" not in f.read_text().replace("never call PushNotification", "")
    intake = (config.ROOT / "ops" / "run-steps" / "intake.md").read_text()
    assert "never call PushNotification" in intake
    assert "--branch main" in intake and "bb.fire desk-briefing" in intake


def test_intake_run_id_kind_is_intake():
    from bb import runmeta
    assert "date -u +i%Y%m%dT%H%M%SZ" in (config.ROOT / "ops" / "run-steps" / "intake.md").read_text()
    assert runmeta.valid_run_id("i20261207T140000Z")
