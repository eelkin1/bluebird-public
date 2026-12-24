""""""

import json
import re
import shlex

from bb import config, triage
from bb.tests.test_triage_expected import MAIN, Refs
from bb.tests.test_triage_replay import day_files

WATCHER = config.ROOT / "ops" / "triage" / "watcher.md"
COORD = config.ROOT / "ops" / "triage" / "coordinator.md"


def commands(text):
    return [c for c in re.findall(r"`uv run --frozen python -m bb\.triage ([^`]+)`", text)]


def test_every_command_in_the_steps_parses(monkeypatch):
    seen = []
    real = triage.argparse.ArgumentParser.parse_args

    def spy(self, args=None, namespace=None):
        ns = real(self, args, namespace)
        seen.append(ns.cmd)
        raise SystemExit(0)

    monkeypatch.setattr(triage.argparse.ArgumentParser, "parse_args", spy)
    cmds = commands(WATCHER.read_text())
    assert len(cmds) == 4          # sort (full, code), brief, digest (step 1 F3)
    for c in cmds:
        try:
            triage.main(shlex.split(c.replace("STATE/", "/tmp/s/").replace("STATE", "/tmp/s")))
        except SystemExit:
            pass
    assert seen == ["sort", "sort", "brief", "digest"]


def test_the_steps_keep_the_rules_owner_set():
    w, c = WATCHER.read_text(), COORD.read_text()
    assert "review comes first" in w and "WATCHER RUN" in w and "never start threads" in w
    assert "Never two fix threads" in c and "7:47 am" in c and "12:47 pm" not in c
    assert "Read ops/triage/watcher.md" in c and "You are a Bluebird fix thread. Read <brief path>" in c
    assert "not shy about pinging me" in c


def test_drill_plants_a_flaw_and_marks_the_brief(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(triage, "GitRefs", lambda: Refs(day_files()))
    run = "t20261223T124700Z"
    assert triage.main(["sort", "--state", str(tmp_path), "--run", run, "--now", "2026-12-23T12:47:00Z", "--no-fetch",
                        "--plant", "push-unconfirmed", "--plant-day", "2026-12-22"]) == 0
    rep = json.loads((tmp_path / "reports" / f"{run}.json").read_text())
    assert [(f["run"], f["kind"], f["label"]) for f in rep["fix_batch"]] == [("alert", "push_unconfirmed", "fix_alone")]
    assert triage.main(["brief", "--state", str(tmp_path), "--report", str(tmp_path / "reports" / f"{run}.json"),
                        "--drill"]) == 0
    text = (tmp_path / "briefs" / f"{run}.md").read_text()
    assert text.startswith("> **DRILL") and "Change no code" in text and "push_unconfirmed" in text
    assert "kv-ladder-planted" not in json.dumps(day_files())          # nothing planted in the records


def test_every_thread_brief_loads_its_reply_tools_first():
    for p in ("ops/triage/fix_brief.md", "ops/triage/watcher.md", "evals/watcher/reviewer.md"):
        assert "select:mcp__hearthbot__post_message" in (config.ROOT / p).read_text(), p
    assert "request_decision" in (config.ROOT / "ops/triage/fix_brief.md").read_text()
