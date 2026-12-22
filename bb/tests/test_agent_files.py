"""Seat agent files (level 3.4 segments 8-9; slimmed in level BQ, JC-120): each from its Manual tab, with the
frontmatter the seats table and the hook expect, and every command it tells the seat to run
allowed by its seats.json row and accepted by bb's own argument parser."""

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ROOT / ".claude" / "agents"
MANUAL = ROOT / "docs" / "plan" / "agent-manual"
STAFF = yaml.safe_load((ROOT / "config" / "staffing.yaml").read_text())["seats"]
spec = importlib.util.spec_from_file_location("sp_agents", ROOT / "ops" / "hooks" / "seat_policy.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)
POLICY = sp.load_policy()

SEATS = {"ensemble-analyst": ("03-ensemble-analyst.md", 30), "observations-analyst": ("06-observations-analyst.md", 25),
         "local-analyst": ("05-local-analyst.md", 30), "red-team": ("10-red-team.md", 30),
         "mesoscale-analyst": ("04-mesoscale-analyst.md", 30), "wildcard": ("11-wildcard.md", 30)}
FABLE = yaml.safe_load((ROOT / "config" / "staffing.yaml").read_text())["red_team_fable"]["model"]
FILL = {"<case>": "c1", "<id>": "E1", "<key>": "krdu", "<station key>": "krdu", "<point key>": "kville"}


def parse(name):
    text = (AGENTS / f"{name}.md").read_text()
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    return yaml.safe_load(m.group(1)), m.group(2)


def today_commands(body):
    block = body.split("**Commands you can run today**", 1)[1].split("- **", 1)[0]
    out = []
    for c in re.findall(r"`(bb [^`]+)`", block):
        for k, v in FILL.items():
            c = c.replace(k, v)
        out.append(c)
    return out


@pytest.mark.parametrize("seat", SEATS)
def test_frontmatter_matches_seats_table_and_hook(seat):
    fm, body = parse(seat)
    assert fm["name"] == seat and fm["omitClaudeMd"] is True
    # The Red Team file pins Fable (Manual, Red Team tab); bb staff passes opus where it should.
    want = FABLE if seat == "red-team" else STAFF[seat]["model"]
    assert fm["model"] == want and fm["effort"] == STAFF[seat]["effort"]
    assert 20 <= fm["maxTurns"] <= 40 and fm["maxTurns"] == SEATS[seat][1]
    assert [t.strip() for t in fm["tools"].split(",")] == POLICY["seats"][seat]["tools"]
    for banned in ("Write", "Edit", "WebFetch", "WebSearch", "Agent", "mcp__*"):
        assert banned in fm["disallowedTools"]
    assert "knowledge/desk-standards.md" in body.split("---", 1)[0]


@pytest.mark.parametrize("seat", SEATS)
def test_body_is_slim_and_points_to_the_shared_guide(seat):
    """"""
    _, body = parse(seat)
    assert len(body.splitlines()) <= 130
    assert "Where this file departs" not in body and "## How professionals do this job" not in body
    for must in ("knowledge/seat-guide.md", "knowledge/playbooks/winter.md", "## Mission",
                 "## What you hand back", "**Commands you can run today**"):
        assert must in body
    assert any(h in body for h in ("## What a good memo from you looks like", "## What a good challenge looks like"))


def test_shared_guide_and_playbooks_exist():
    k = ROOT / "knowledge"
    guide = (k / "seat-guide.md").read_text()
    for must in ("{{ref:", "(judgment)", "no_basis", "uv run --frozen bb", "evals/"):
        assert must in guide
    assert "RADIATIONAL_DECOUPLING" in (k / "playbooks" / "winter.md").read_text()
    assert (k / "playbooks" / "warm.md").is_file()


@pytest.mark.parametrize("seat", SEATS)
def test_seat_row_matches_the_tabs_tools_section(seat):
    tab = (MANUAL / SEATS[seat][0]).read_text()
    tools = tab.split("## Tools", 1)[1].split("## Traps", 1)[0]
    named = set(re.findall(r"`bb ([a-z0-9]+)", tools))
    assert named | ADDED_SINCE_THE_TABS.get(seat, set()) == set(POLICY["seats"][seat]["bb"])


# Commands added to a seat row after the Manual tabs were written; each one is an erratum.
ADDED_SINCE_THE_TABS = {s: {"rain"} for s in ("ensemble-analyst", "mesoscale-analyst", "local-analyst", "wildcard")}


@pytest.mark.parametrize("seat", SEATS)
def test_every_command_listed_for_today_is_allowed_and_parses(seat, monkeypatch, tmp_path):
    from bb import cli, config, initcheck, modelruns, official, sounding, trend
    _, body = parse(seat)
    cmds = today_commands(body)
    assert cmds
    monkeypatch.setattr(config, "ROOT", tmp_path)
    for mod in (initcheck, modelruns, official, sounding, trend):
        monkeypatch.setattr(mod, "run", lambda *a, **k: (0, ""))
    for c in cmds:
        sp.check_bash(seat, POLICY["seats"][seat], POLICY, {"command": "uv run --frozen " + c})
        argv = c.split()[1:]
        if argv[0] in cli.PASSTHROUGH or argv[0] == "official":
            assert cli.main(argv) == 0, c
        else:
            cli.parser().parse_args(argv)       # K-ville forms: parse only, no network


@pytest.mark.parametrize("seat", ["observations-analyst", "red-team"])
def test_apply_is_refused(seat):
    with pytest.raises(sp.Deny):
        sp.check_bash(seat, POLICY["seats"][seat], POLICY,
                      {"command": "uv run --frozen bb initcheck --point krdu --apply"})


def test_fable_pin_is_the_full_id_and_only_on_the_red_team():
    for seat in SEATS:
        fm, _ = parse(seat)
        assert ("fable" in fm["model"]) == (seat == "red-team")
    assert FABLE == "claude-fable-5-2"


def test_seat_files_tell_seats_to_read_a_file_the_round_one_gate_opens(tmp_path, monkeypatch):
    """The seat notes point analysts at runs/<run>/baseline.json; the read gate must open it."""
    case = tmp_path / "cases" / "c1"
    (case / "runs" / "r1").mkdir(parents=True)
    (case / "phase.json").write_text('{"phase": "r1_open"}')
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    assert "runs/<run>/baseline.json" in (ROOT / "knowledge" / "seat-guide.md").read_text()   # BQ: shared guide
    for seat in ("ensemble-analyst", "observations-analyst", "local-analyst"):
        assert "knowledge/seat-guide.md" in parse(seat)[1]
        sp.check_read_gate(seat, "Read", {"file_path": str(case / "runs" / "r1" / "baseline.json")}, "/")


@pytest.mark.parametrize("seat", SEATS)
def test_notes_give_the_tool_and_memo_rules_eval_run_1_missed(seat):
    """"""
    assert "knowledge/seat-guide.md" in parse(seat)[1]
    notes = (ROOT / "knowledge" / "seat-guide.md").read_text()       # level BQ: one shared guide (JC-120)
    for phrase in ("exactly one `bb` command per call", "Read tool", "Grep and Glob always pass `path`", "uv run --frozen bb <command>",
                   '"no_basis": true', "at most 400 characters", "No typed numbers anywhere"):
        assert phrase in notes, phrase


def test_brief_template_no_longer_points_at_bb_show():
    t = (ROOT / "knowledge" / "templates" / "brief.md").read_text()
    assert "bb show" not in t and "Read tool" in t


@pytest.mark.parametrize("seat", SEATS)
def test_seats_may_read_the_guide_and_playbooks(seat, monkeypatch):
    """Level BQ: the files the seat file sends a seat to are open to it under the hook."""
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")
    for f in ("knowledge/seat-guide.md", "knowledge/playbooks/winter.md", "knowledge/playbooks/warm.md"):
        assert sp.decide({"agent_type": seat, "tool_name": "Read", "tool_input": {"file_path": str(ROOT / f)}}) is None
