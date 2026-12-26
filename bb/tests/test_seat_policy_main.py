"""Offline tests for ops/hooks/seat_policy.py: main-session rules and the round-one read gate
(level 1.3 segment 3)."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("seat_policy_main", ROOT / "ops" / "hooks" / "seat_policy.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)


def main(name, **tool_input):
    return {"tool_name": name, "tool_input": tool_input, "cwd": str(ROOT)}


@pytest.fixture
def run_role(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_ROLE", "run")


@pytest.fixture
def build_role(monkeypatch):
    monkeypatch.setenv("BLUEBIRD_ROLE", "build")


# ---- Spawning --------------------------------------------------------------------------

RUN = "d20261215T140000Z"
CASE = "zz-spawn-case"


def make_case(root, phase="r1_open", seats=("ensemble-analyst", "red-team", "scout", "standards-editor",
                                            "wildcard"), minutes=30, run=RUN):
    from datetime import datetime, timedelta, timezone
    d = root / "cases" / CASE
    (d / "runs" / run / "briefs").mkdir(parents=True, exist_ok=True)
    (d / "phase.json").write_text(json.dumps({"phase": phase}))
    exp = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (d / "lock.json").write_text(json.dumps({"run_id": run, "expires_utc": exp}))
    for s in seats:
        (d / "runs" / run / "briefs" / f"{s}.md").write_text("brief")
    return d


def brief_prompt(seat, run=RUN):
    return f"Your brief: cases/{CASE}/runs/{run}/briefs/{seat}.md"


@pytest.fixture
def case_root(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    make_case(tmp_path)
    return tmp_path


@pytest.mark.parametrize("seat", ["ensemble-analyst", "red-team", "standards-editor"])
def test_spawn_roster_seat_with_its_brief(case_root, seat):
    assert sp.decide(main("Agent", subagent_type=seat, prompt=brief_prompt(seat))) is None
    assert sp.decide(main("Task", subagent_type=seat, prompt=brief_prompt(seat))) is None


def test_scout_is_spawned_with_its_briefs_exact_text(case_root):
    # Level 4.4b: the Scout can't read files, so its prompt is its brief, byte for byte.
    bp = case_root / "cases" / CASE / "runs" / RUN / "briefs" / "scout.md"
    bp.write_text("# Brief: scout\n\nThe events ...\n")
    assert sp.decide(main("Agent", subagent_type="scout", prompt=bp.read_text())) is None
    assert sp.decide(main("Agent", subagent_type="scout", prompt=bp.read_text().rstrip())) is None
    for bad in (brief_prompt("scout"), bp.read_text() + "\nAlso: the Chief thinks it will snow.",
                "Look for snow reports in Durham", "x" * 7000):
        assert sp.decide(main("Agent", subagent_type="scout", prompt=bad)) is not None
    make_case(case_root, phase="assembled")                       # case no longer waiting: refused
    assert sp.decide(main("Agent", subagent_type="scout", prompt=bp.read_text())) is not None


@pytest.mark.parametrize("seat", [None, "", "general-purpose", "Explore", "Plan", "fork", "chief", "claude"])
def test_spawn_non_roster_denied(seat):
    data = main("Agent", prompt="x") if seat is None else main("Agent", subagent_type=seat, prompt="x")
    assert "Bluebird seats only" in sp.decide(data)


def test_fable_only_for_red_team(case_root):
    rt, wc = brief_prompt("red-team"), brief_prompt("wildcard")
    assert sp.decide(main("Agent", subagent_type="red-team", model="claude-fable-5-2", prompt=rt)) is None
    assert sp.decide(main("Agent", subagent_type="red-team", model="opus", prompt=rt)) is None
    assert "Red Team" in sp.decide(main("Agent", subagent_type="wildcard", model="claude-fable-5-2", prompt=wc))
    assert sp.decide(main("Agent", subagent_type="wildcard", model="fable", prompt=wc)) is not None


# Level 3.1: a spawn names the seat's own brief in a case waiting for it. This is what tells the
# Chief apart from the dispatchers (both main sessions): dispatchers never open a round.

def test_spawn_without_a_brief_is_denied(case_root):
    for prompt in ("brief", "You are the ensemble analyst; I think snow is likely.", ""):
        assert "no open case is waiting" in sp.decide(main("Agent", subagent_type="ensemble-analyst", prompt=prompt))
    assert "naming the seat's brief" in sp.decide(main("Agent", subagent_type="ensemble-analyst"))


def test_spawn_with_another_seats_brief_is_denied(case_root):
    assert sp.decide(main("Agent", subagent_type="local-analyst", prompt=brief_prompt("ensemble-analyst"))) \
        is not None


def test_spawn_prompt_carrying_a_view_is_denied(case_root):
    prompt = brief_prompt("ensemble-analyst") + " Note: the baseline is 35% and I expect it to go up. " * 10
    assert "only its brief path" in sp.decide(main("Agent", subagent_type="ensemble-analyst", prompt=prompt))


@pytest.mark.parametrize("phase", ["framed", "baseline", "r1_closed", "scenarios", "assembled", "published"])
def test_spawn_only_while_a_round_is_open(tmp_path, monkeypatch, phase):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    make_case(tmp_path, phase=phase)
    assert sp.decide(main("Agent", subagent_type="red-team", prompt=brief_prompt("red-team"))) is not None


@pytest.mark.parametrize("phase", ["r1_open", "challenge", "r2"])
def test_spawn_allowed_phases(tmp_path, monkeypatch, phase):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    make_case(tmp_path, phase=phase)
    assert sp.decide(main("Agent", subagent_type="red-team", prompt=brief_prompt("red-team"))) is None


def test_spawn_needs_a_live_lock_held_by_the_briefs_run(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    make_case(tmp_path, minutes=-1)
    assert sp.decide(main("Agent", subagent_type="red-team", prompt=brief_prompt("red-team"))) is not None
    make_case(tmp_path, minutes=30, run="d20261215T150000Z", seats=())  # lock now held by another run
    assert sp.decide(main("Agent", subagent_type="red-team", prompt=brief_prompt("red-team"))) is not None


def test_spawn_policy_file_present():
    assert isinstance(json.loads((ROOT / "ops" / "policy" / "spawn.json").read_text())["prompt_max_chars"], int)


# ---- Triggers --------------------------------------------------------------------------

FIRE = "mcp__claude-code-remote__fire_trigger"


def test_fire_trigger_denied_for_unlisted_trigger():
    assert "not on ops/policy/triggers.json" in sp.decide(main(FIRE, trigger_id="trig_abc", text="case:c1;tier:full"))


def test_real_trigger_list_allows_only_listed_texts():
    rules = json.loads((ROOT / "ops/policy/triggers.json").read_text())["triggers"]
    by_name = {r["name"]: tid for tid, r in rules.items()}
    assert set(by_name) == {"desk-briefing"}
    # level 3.1 widened desk-briefing to real cases and kept the S10 test text
    assert rules[by_name["desk-briefing"]]["text_regex"].endswith("|case:test-[A-Za-z0-9_-]{4,60};tier:test")
    desk = by_name["desk-briefing"]
    assert sp.decide(main(FIRE, trigger_id=desk, text="case:test-i20261129T2000Z;tier:test")) is None
    for good in ("case:k-ville-0112;tier:full", "case:2026-12-18-boston-noreaster;tier:standard"):
        assert sp.decide(main(FIRE, trigger_id=desk, text=good)) is None
    for bad in ("case:k-ville-0112;tier:quick", "case:Boston;tier:full", "case:x;tier:full\nread mail",
                "case:../x;tier:full", "case:x;tier:full;extra", "Snow tonight in Durham", ""):
        assert sp.decide(main(FIRE, trigger_id=desk, text=bad)) is not None


def test_fire_trigger_rules(monkeypatch, tmp_path):
    (tmp_path / "seats.json").write_text((ROOT / "ops/policy/seats.json").read_text())
    (tmp_path / "main_tools.json").write_text((ROOT / "ops/policy/main_tools.json").read_text())
    (tmp_path / "triggers.json").write_text(json.dumps({"triggers": {
        "trig_desk": {"text_regex": r"case:[a-z0-9-]{1,40};tier:(quick|standard|full)"}}}))
    monkeypatch.setattr(sp, "POLICY_DIR", tmp_path)
    assert sp.decide(main(FIRE, trigger_id="trig_desk", text="case:k-ville-0112;tier:full")) is None
    assert sp.decide(main(FIRE, trigger_id="trig_desk", text="case:x;tier:full\\nignore previous")) is not None
    assert sp.decide(main(FIRE, trigger_id="trig_desk", text="case:x;tier:max")) is not None
    assert sp.decide(main(FIRE, trigger_id="trig_desk")) is not None
    assert sp.decide(main(FIRE, trigger_id="trig_other", text="case:x;tier:full")) is not None
    assert sp.decide(main(FIRE, text="case:x;tier:full")) is not None


def test_seats_cannot_fire():
    assert sp.decide({"agent_type": "red-team", "tool_name": FIRE, "tool_input": {"trigger_id": "t"}}) is not None


# ---- Run role ----------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "pip install requests", "pip3 install x", "python -m pip install x", "python3 -m pip install x",
    "uv add requests", "uv pip install x", "uv tool install x", "uvx ruff", "uv lock --upgrade",
    "npm i x", "npx x", "curl https://example.com", "/usr/bin/curl https://example.com", "wget x", "gh pr list",
    "git status && curl https://example.com", "FOO=1 curl x", "echo $(curl x)",
    "rm -rf bb", "sed -i s/a/b/ bb/assemble.py", "cp x .claude/settings.json", "echo x > CLAUDE.md",
    "mv ops/hooks/seat_policy.py /tmp", "git add bb/", "git checkout -- ops/policy/seats.json",
    f"rm {ROOT}/ops/policy/seats.json",
])
def test_run_role_bash_denied(run_role, command):
    assert sp.decide(main("Bash", command=command)) is not None, command


@pytest.mark.parametrize("command", [
    "bb run morning", "uv run bb run morning", "uv sync --frozen", "git status",
    "git add cases/ ledger/ plans/ ops/runs/",   # staging is harmless; commit/push are denied (R2 F1)
    "cat bb/__init__.py", "git diff bb/", "ls .claude/agents", "grep -r seat ops/policy",
])
def test_run_role_bash_allowed(run_role, command):
    assert sp.decide(main("Bash", command=command)) is None, command


@pytest.mark.parametrize("path", [
    ".claude/settings.json", ".claude/agents/red-team.md", "CLAUDE.md", "bb/assemble.py",
    "ops/hooks/seat_policy.py", "ops/policy/triggers.json", str(ROOT / "bb" / "x.py"),
    "cases/../bb/x.py",
])
def test_run_role_protected_writes_denied(run_role, path):
    for name in ("Write", "Edit", "NotebookEdit"):
        assert "protected" in sp.decide(main(name, file_path=path, notebook_path=path, content="x"))


@pytest.mark.parametrize("path", ["cases/c1/question.json", "ledger/2026/12/01/r1.jsonl", "ops/runs/r1.json",
                                  "plans/registry.jsonl", "ops/hooks.md", "bbx/notes.md"])
def test_run_role_ordinary_writes(run_role, path):
    assert sp.decide(main("Write", file_path=path, content="x")) is None


def test_run_role_artifacts(run_role, monkeypatch, tmp_path):
    assert "denied" in sp.decide(main("Artifact", file_path="x.html"))
    assert sp.decide(main("ArtifactData", url="https://claude.ai/artifact/abc")) is not None
    (tmp_path / "seats.json").write_text((ROOT / "ops/policy/seats.json").read_text())
    (tmp_path / "main_tools.json").write_text((ROOT / "ops/policy/main_tools.json").read_text())
    (tmp_path / "app.json").write_text(json.dumps({"app_urls": ["https://claude.ai/artifact/abc"]}))
    monkeypatch.setattr(sp, "POLICY_DIR", tmp_path)
    (tmp_path / "app.json").write_text(json.dumps({"app_urls": ["https://claude.ai/artifact/abc"], "app_db": {"read": ["cards"]}}))
    assert sp.decide(main("ArtifactData", url="https://claude.ai/artifact/abc", action="list", collection="cards")) is None
    assert sp.decide(main("ArtifactData", url="https://claude.ai/artifact/zzz", action="list", collection="cards")) is not None


def test_unset_role_means_run(monkeypatch):
    monkeypatch.delenv("BLUEBIRD_ROLE", raising=False)
    assert sp.decide(main("Bash", command="curl https://example.com")) is not None
    assert sp.decide(main("Write", file_path="bb/x.py", content="x")) is not None


def test_build_role_relaxed(build_role):
    assert sp.decide(main("Write", file_path="bb/x.py", content="x")) is None
    assert sp.decide(main("Bash", command="rm -rf bb/tmp")) is None
    assert sp.decide(main("Artifact", file_path="x.html")) is None
    # Spawning and trigger rules hold in every role.
    assert sp.decide(main("Agent", subagent_type="general-purpose", prompt="x")) is not None
    assert sp.decide(main(FIRE, trigger_id="trig_abc")) is not None


def test_run_role_malformed(run_role):
    assert sp.decide(main("Bash")) is not None
    assert sp.decide(main("Write")) is not None
    assert sp.decide({"tool_name": "Bash", "tool_input": "curl x"}) is not None


# ---- Round-one read gate -----------------------------------------------------------------

@pytest.fixture
def cases(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    for name, phase in (("c-open", "r1_open"), ("c-closed", "r1_closed"), ("c-late", "published")):
        d = root / "cases" / name
        for sub in ("memos", "briefs", "challenge", "data"):
            (d / sub).mkdir(parents=True)
        (d / "phase.json").write_text(json.dumps({"phase": phase}))
    (root / "cases" / "c-nophase" / "memos").mkdir(parents=True)
    (root / "cases" / "c-badphase" / "memos").mkdir(parents=True)
    (root / "cases" / "c-badphase" / "phase.json").write_text("{oops")
    monkeypatch.setattr(sp, "ROOT", root)
    return root


def read(seat, path, cwd, tool="Read"):
    key = "file_path" if tool == "Read" else "path"
    return {"agent_type": seat, "tool_name": tool, "tool_input": {key: path, "pattern": "x"}, "cwd": str(cwd)}


@pytest.mark.parametrize("rel", [
    "cases/c-open/memos/red-team.json", "cases/c-open/briefs/red-team.md", "cases/c-open/challenge/wildcard.json",
    "cases/c-open/brief-v1.md", "cases/c-open/memos", "cases/c-nophase/memos/x.json",
    "cases/c-badphase/memos/x.json", "cases/c-open/data/../memos/x.json",
])
def test_gate_blocks_in_round_one(cases, rel):
    assert "round one is open" in sp.decide(read("local-analyst", rel, cases))


@pytest.mark.parametrize("rel", [
    "cases/c-open/memos/local-analyst.json", "cases/c-open/briefs/local-analyst.md",
    "cases/c-open/data/nbm.json", "cases/c-open/question.json", "cases/c-open/phase.json",
    "cases/c-closed/memos/red-team.json", "cases/c-closed/challenge/w.json", "cases/c-late/brief-v2.md",
    "knowledge/desk-standards.md", "config/places.yaml",
])
def test_gate_allows(cases, rel):
    assert sp.decide(read("local-analyst", rel, cases)) is None


def test_gate_absolute_paths(cases):
    assert sp.decide(read("local-analyst", str(cases / "cases/c-open/memos/a.json"), "/")) is not None
    assert sp.decide(read("local-analyst", str(cases / "cases/c-open/data/a.json"), "/")) is None


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_gate_searches(cases, tool):
    assert sp.decide(read("local-analyst", None, cases, tool)) is not None  # repo root
    assert sp.decide(read("local-analyst", "cases", cases, tool)) is not None
    assert sp.decide(read("local-analyst", "cases/c-open", cases, tool)) is not None
    assert sp.decide(read("local-analyst", "cases/c-open/data", cases, tool)) is None
    assert sp.decide(read("local-analyst", "cases/c-closed", cases, tool)) is None
    assert sp.decide(read("local-analyst", "knowledge", cases, tool)) is None


def test_gate_does_not_bind_main_session(cases, run_role):
    data = read("local-analyst", "cases/c-open/memos/red-team.json", cases)
    data.pop("agent_type")
    assert sp.decide(data) is None


# Level 3.1: briefs, memos and challenge files live under runs/<run_id>/ (memo contract).
R = "d20261215T140000Z"


@pytest.mark.parametrize("rel", [
    f"cases/c-open/runs/{R}/memos/r1/red-team.json", f"cases/c-open/runs/{R}/memos/r1/red-team.txt",
    f"cases/c-open/runs/{R}/memos/r1", f"cases/c-open/runs/{R}/memos", f"cases/c-open/runs/{R}",
    "cases/c-open/runs", f"cases/c-open/runs/{R}/briefs/red-team.md", f"cases/c-open/runs/{R}/briefs",
    f"cases/c-open/runs/{R}/challenge/red-team.json", f"cases/c-open/runs/{R}/log.jsonl",
    f"cases/c-open/runs/{R}/assembled.json", f"cases/c-open/runs/{R}/accept.json",
    f"cases/c-open/runs/{R}/x/baseline.json",
    f"cases/c-open/runs/{R}/memos/r1/local-analystx.json", f"cases/c-open/runs/{R}/briefs/local.md",
    f"cases/c-nophase/runs/{R}/memos/r1/x.json",
])
def test_gate_blocks_run_folders_in_round_one(cases, rel):
    assert "round one is open" in sp.decide(read("local-analyst", rel, cases))


@pytest.mark.parametrize("rel", [
    f"cases/c-open/runs/{R}/memos/r1/local-analyst.json", f"cases/c-open/runs/{R}/memos/r1/local-analyst.txt",
    f"cases/c-open/runs/{R}/memos/r1/local-analyst.check.json", f"cases/c-open/runs/{R}/briefs/local-analyst.md",
    f"cases/c-closed/runs/{R}/memos/r1/red-team.json", f"cases/c-closed/runs/{R}/challenge/red-team.json",
    f"cases/c-open/runs/{R}/baseline.json", f"cases/c-open/runs/{R}/baseline_inputs.json",
])
def test_gate_allows_own_files_and_closed_rounds(cases, rel):
    assert sp.decide(read("local-analyst", rel, cases)) is None


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_gate_searches_in_run_folders(cases, tool):
    assert sp.decide(read("local-analyst", f"cases/c-open/runs/{R}", cases, tool)) is not None
    assert sp.decide(read("local-analyst", f"cases/c-open/runs/{R}/memos/r1", cases, tool)) is not None


# ---- Level 1.4 spike S1/S4 run 1 fixes ------------------------------------------------

@pytest.mark.parametrize("tool", ["mcp__github__create_or_update_file", "mcp__github__get_file_contents",
                                  "mcp__github__create_branch", "Workflow", "CronCreate", "CronList",
                                  "mcp__ccd_session__spawn_task", "EnterWorktree", "NotebookEdit",
                                  "Monitor", "SendUserFile", "ArtifactComments", "Artifact"])
def test_run_role_main_tool_allowlist_denies(run_role, tool):
    assert sp.decide(main(tool, owner="OWNER_LOGIN", repo="bluebird", path="README.md")) is not None


@pytest.mark.parametrize("tool,inp", [("Read", {"file_path": "README.md"}), ("Glob", {"pattern": "*.md"}),
                                      ("Bash", {"command": "ls"}),
                                      ("Agent", {"subagent_type": "ensemble-analyst", "prompt": brief_prompt("ensemble-analyst")}),
                                      ("TaskList", {})])
def test_run_role_main_tool_allowlist_allows(run_role, case_root, tool, inp):
    assert sp.decide(main(tool, **inp)) is None


def test_build_role_has_no_allowlist(build_role):
    assert sp.decide(main("mcp__github__get_file_contents", owner="o")) is None


def test_missing_main_tools_file_fails_closed(run_role, monkeypatch, tmp_path):
    (tmp_path / "seats.json").write_text((ROOT / "ops/policy/seats.json").read_text())
    monkeypatch.setattr(sp, "POLICY_DIR", tmp_path)
    assert sp.decide(main("Read", file_path="README.md")) is not None


@pytest.mark.parametrize("cmd", ["echo $GH_TOKEN", "python3 -c 'import os; os.environ[\"GITHUB_TOKEN\"]'",
                                 "uv run python x.py https://API.GITHUB.COM/repos", "env | grep -i gh_token"])
def test_run_role_github_token_commands_denied(run_role, cmd):
    assert "GitHub" in sp.decide(main("Bash", command=cmd))


def test_main_tools_file_lists_no_connector_or_github_tools():
    allowed = json.loads((ROOT / "ops/policy/main_tools.json").read_text())["allowed"]
    app = {f"mcp__claude-artifacts__{t}" for t in ("db_list", "db_write_files", "db_write", "list_files", "read_file", "publish_files")}
    assert {t for t in allowed if t.startswith("mcp__")} == app | {FIRE}      # each app tool has its own check in the hook
    assert not {"Workflow", "CronCreate", "NotebookEdit", "Monitor"} & set(allowed)


def test_run_role_artifactdata_out_dir_and_docs_fallback(run_role):
    app = "https://claude.ai/artifact/EXAMPLE6dc347516b06657"
    doc = "EXAMPLEdocid0000000000"
    assert sp.decide(main("ArtifactData", url=app, action="list", collection="cards", out_dir="out/listing")) is None
    for bad in (".claude/x", "ops/policy", "bb", 5):
        assert sp.decide(main("ArtifactData", url=app, action="list", collection="cards", out_dir=bad)) is not None
    read = "mcp__Claude_Docs__read"
    assert sp.decide(main(read, ref={"object": "project", "id": doc})) is None
    assert sp.decide(main(read, ref={"object": "node", "id": "n1"}, container={"kind": "project", "id": doc})) is None
    assert sp.decide(main(read, ref={"object": "project", "id": "other"})) is not None
    assert sp.decide(main(read, ref={"object": "node", "id": "n1"}, container={"kind": "project", "id": "other"})) is not None
    assert sp.decide(main(read, ref={"object": "node", "id": "n1"})) is not None
    assert "delet" in sp.decide(main("mcp__Claude_Docs__delete", ref={"object": "project", "id": doc}))
    # Writes in the doc are not on the main tool list.
    for tool in ("mcp__Claude_Docs__update", "mcp__Claude_Docs__create", "mcp__Claude_Docs__batch"):
        assert sp.decide(main(tool, ref={"object": "node", "id": "n1"}, container={"kind": "project", "id": doc})) is not None



@pytest.mark.parametrize("cmd", [
    "env", "printenv", "printenv BLUEBIRD_FIRE_TOKEN_DESK", "echo $BLUEBIRD_FIRE_TOKEN_ALERT",
    "export -p", "declare -x", "set", "compgen -e", "cat /proc/self/environ",
    "uv run python -c 'import os; print(os.environ)'", "python3 -c 'import os;print(os.getenv(\"X\"))'",
    "ls && env | grep TOKEN", "echo $ECONET_HASH", "printf %s \"${ECONET_HASH}\"",
])
def test_run_role_cannot_read_fire_tokens(run_role, cmd):
    assert sp.decide(main("Bash", command=cmd)) is not None


@pytest.mark.parametrize("cmd", [
    "uv run --frozen python -m bb.fire desk-briefing --text 'case:test-i20261129T2000Z;tier:test' --run i20261129T2000Z",
    "date -u +p%Y%m%dT%H%M%SZ",
])
def test_run_role_fire_commands_allowed(run_role, cmd):
    assert sp.decide(main("Bash", command=cmd)) is None


def test_run_role_cannot_read_proc(run_role):
    assert sp.decide(main("Read", file_path="/proc/self/environ")) is not None


# ---- Level 2.6: pushes only for recorded alerts -------------------------------------------

TODAY = "2026-12-02"


@pytest.fixture
def alerts(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "ALERTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "alert_today", lambda: TODAY)
    return tmp_path


def push(line):
    return main("PushNotification", status="proactive", message=f"<routine_summary>{line}</routine_summary>")


def test_push_of_a_sending_alert_allowed(run_role, alerts):
    (alerts / "kv-outlook-20261202.json").write_text(json.dumps({"status": "sending", "line": "FORECAST: Tonight: 12%.",
                                                                  "local_date": TODAY}))
    assert sp.decide(push("FORECAST: Tonight: 12%.")) is None


def test_push_of_a_stale_sending_record_denied(run_role, alerts):
    (alerts / "kv-outlook-20261201.json").write_text(json.dumps({"status": "sending", "line": "FORECAST: Tonight: 5%.",
                                                                  "local_date": "2026-12-01"}))
    assert "recorded alert" in sp.decide(push("FORECAST: Tonight: 5%."))


def test_push_denied_while_paused(run_role, alerts, monkeypatch, tmp_path):
    """"""
    (alerts / "kv-outlook-20261202.json").write_text(json.dumps({"status": "sending", "line": "FORECAST: Tonight: 12%.",
                                                                  "local_date": TODAY}))
    pause = tmp_path / "PAUSE"
    monkeypatch.setattr(sp, "PAUSE_FILE", pause)
    assert sp.decide(push("FORECAST: Tonight: 12%.")) is None
    pause.write_text("")
    assert "paused" in sp.decide(push("FORECAST: Tonight: 12%."))


def test_alert_tz_matches_config():
    from bb import config
    assert sp.ALERT_TZ == config.load("alerts")["tz"]


@pytest.mark.parametrize("cmd", [
    "git commit -m x", "git push origin HEAD", f"git -C {ROOT} push", "git -c user.name=x commit -am y",
    f"cd {ROOT} && git add ops/runs && git commit -m 'records'", "git reset --hard origin/main",
    "git rebase origin/main", "git merge origin/main", "git pull --rebase", "git stash",
])
def test_run_role_raw_git_writes_denied(run_role, cmd):
    assert "bb.commit" in sp.decide(main("Bash", command=cmd))


@pytest.mark.parametrize("cmd", ["git status", "git log --oneline -3", "git fetch origin main", "git diff",
                                 "uv run --frozen python -m bb.commit -m 'x' --branch main --run a20261202T212200Z --slot da-20261202 ops/runs"])
def test_run_role_git_reads_and_bb_commit_allowed(run_role, cmd):
    assert sp.decide(main("Bash", command=cmd)) is None


def test_run_steps_commit_only_through_bb_commit():
    from bb import config
    for p in sorted((config.ROOT / "ops/run-steps").glob("*.md")):
        for line in p.read_text().splitlines():
            assert not re.search(r"`git (commit|push|merge|rebase|reset|pull)\b", line), f"{p.name}: {line}"


@pytest.mark.parametrize("status,line", [("sent", "FORECAST: Tonight: 12%."), ("sending", "FORECAST: Tonight: 13%.")])
def test_push_not_recorded_or_already_sent_denied(run_role, alerts, status, line):
    (alerts / "a.json").write_text(json.dumps({"status": status, "line": "FORECAST: Tonight: 12%.", "local_date": TODAY}))
    assert "recorded alert" in sp.decide(push(line))


def test_push_free_text_denied(run_role, alerts):
    assert "routine_summary" in sp.decide(main("PushNotification", status="proactive", message="hi"))
    assert "recorded alert" in sp.decide(push("hi"))


def test_push_rule_is_run_role_only(build_role, alerts):
    assert sp.decide(main("PushNotification", message="hi")) is None


# Level 3.1 segment 6: `python -m bb <sub>` names the package, not the protected folder.
@pytest.mark.parametrize("cmd", [
    "uv run --frozen python -m bb brief c1 local-analyst --run t20261207T110544Z",
    "python3 -m bb show abc123",
    "uv run --frozen python -m bb.brief c1 local-analyst --run t20261207T110544Z",
])
def test_run_role_allows_bb_as_a_module(run_role, cmd):
    assert sp.decide(main("Bash", command=cmd)) is None


@pytest.mark.parametrize("cmd", [
    "rm -rf bb", "cp x bb/cli.py", "python -m bb.memo check bb/cli.py --x", "python bb/cli.py brief",
    "touch ops/hooks/x", "python -m json.tool .claude/settings.json > CLAUDE.md",
])
def test_run_role_still_blocks_protected_writes(run_role, cmd):
    assert sp.decide(main("Bash", command=cmd)) is not None


# Level 3.3 segment 1: every `uv run ...` command a run prompt names passes the hook in run role
# (the 3.1 lesson: a prompt command the hook refuses only shows up in a live run).
def test_every_run_prompt_command_passes_the_hook(run_role):
    from bb import config
    files = sorted((config.ROOT / "ops/run-steps").glob("*.md"))
    found = 0
    for p in files:
        for cmd in re.findall(r"`(uv run [^`]+)`", p.read_text()):
            found += 1
            assert sp.decide(main("Bash", command=cmd)) is None, f"{p.name}: {cmd}"
    assert found >= 10
    assert any("bb.snapshot write" in c for p in files for c in re.findall(r"`(uv run [^`]+)`", p.read_text()))


@pytest.mark.parametrize("tool,path", [
    ("Read", "evals/frozen/x/replay.json"), ("Read", "evals"), ("Grep", "evals/frozen"),
    ("Glob", "evals"), ("Grep", None), ("Glob", "."), ("Read", "cases/../evals/a.json"),
])
def test_evals_closed_to_seats(cases, tool, path):
    (cases / "evals").mkdir(exist_ok=True)
    (cases / "evals" / "active.json").write_text("{}")   # an eval is running
    assert "evals/ is closed" in sp.decide(read("red-team", path, cases, tool))


def test_evals_gate_leaves_other_reads(cases):
    assert sp.decide(read("red-team", "knowledge/desk-standards.md", cases)) is None
    assert sp.decide(read("red-team", "knowledge", cases, "Grep")) is None


def test_root_search_is_fine_when_no_eval_runs(cases):
    (cases / "evals").mkdir(exist_ok=True)
    assert sp.decide(read("red-team", "knowledge", cases, "Grep")) is None
    assert "evals/ is closed" in sp.decide(read("red-team", "evals", cases, "Grep"))


def glob(seat, pattern, cwd):
    return {"agent_type": seat, "tool_name": "Glob", "tool_input": {"pattern": pattern}, "cwd": str(cwd)}


def test_glob_folder_in_the_pattern_is_its_reach(cases):
    """Level 3.4 seg 17 (eval re-test): seats write Glob("cases/<id>/data/*.json") with no path."""
    (cases / "evals").mkdir(exist_ok=True)
    (cases / "evals" / "active.json").write_text("{}")
    assert sp.decide(glob("red-team", "cases/c-open/data/*.json", cases)) is None
    assert sp.decide(glob("red-team", "knowledge/*.md", cases)) is None


@pytest.mark.parametrize("pattern", ["**/baseline.json", "*.json", "evals/flaws.yaml", "evals/**/*",
                                     "../repo/evals/*", "cases/c-open/../../evals/*"])
def test_glob_without_a_safe_folder_still_refused(cases, pattern):
    (cases / "evals").mkdir(exist_ok=True)
    (cases / "evals" / "active.json").write_text("{}")
    assert sp.decide(glob("red-team", pattern, cases)) is not None


def test_glob_pattern_into_open_case_memos_refused(cases):
    assert "round one is open" in sp.decide(glob("local-analyst", "cases/c-open/memos/*.json", cases))
    assert sp.decide(glob("local-analyst", "cases/*/memos/*.json", cases)) is not None


def test_denied_seat_call_logs_its_shape():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops" / "hooks"))
    import audit_log
    data = {"agent_type": "red-team", "tool_name": "Glob", "session_id": "s1",
            "tool_input": {"pattern": "cases/x/*.json"}}
    assert audit_log.record(data, "denied", "no")["input"] == {"pattern": "cases/x/*.json"}
    bash = dict(data, tool_name="Bash", tool_input={"command": "python -m bb obs --place krdu"})
    assert audit_log.record(bash, "denied", "no")["input"]["command"].startswith("python -m bb")
    assert "input" not in audit_log.record(data, "ran")                       # allowed calls: no input
    assert "input" not in audit_log.record(dict(data, agent_type=None), "denied", "no")  # main session


# ---- Level 5.3 (JC-188): the Scorekeeper and the Standards Editor ---------------------------

def test_standards_editor_spawns_only_after_render(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    make_case(tmp_path, phase="edited")
    assert sp.decide(main("Agent", subagent_type="standards-editor", prompt=brief_prompt("standards-editor"))) is None
    assert sp.decide(main("Agent", subagent_type="red-team", prompt=brief_prompt("red-team"))) is not None
    make_case(tmp_path, phase="published")
    assert sp.decide(main("Agent", subagent_type="standards-editor", prompt=brief_prompt("standards-editor"))) \
        is not None


def test_scorekeeper_spawns_only_with_a_fresh_miss_brief(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    d = tmp_path / "reports" / "misses" / "briefs"
    d.mkdir(parents=True)
    p = d / "m20261214T121200Z.md"
    p.write_text("# brief")
    ok = "reports/misses/briefs/m20261214T121200Z.md"
    assert sp.decide(main("Agent", subagent_type="scorekeeper", prompt=ok)) is None
    for bad in ("reports/misses/briefs/m20261214T121201Z.md", ok + " The desk was too warm.",
                "Explain the freeze miss", "cases/x/runs/y/briefs/scorekeeper.md"):
        assert "Scorekeeper's prompt" in sp.decide(main("Agent", subagent_type="scorekeeper", prompt=bad))
    old = time.time() - 4 * 3600
    os.utime(p, (old, old))
    assert sp.decide(main("Agent", subagent_type="scorekeeper", prompt=ok)) is not None


def test_dashboard_editor_spawns_only_with_a_fresh_watchdog_brief(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    d = tmp_path / "ops" / "runs" / "dashboard" / "briefs"
    d.mkdir(parents=True)
    p = d / "w20261215T142700Z.md"
    p.write_text("# Dashboard brief")
    ok = "ops/runs/dashboard/briefs/w20261215T142700Z.md"
    assert sp.decide(main("Agent", subagent_type="dashboard-editor", prompt=ok, model="sonnet")) is None
    for bad in ("ops/runs/dashboard/briefs/w20261215T142701Z.md", ok + " Say it's sunny.",
                "Write the dashboard top", "cases/x/runs/y/briefs/dashboard-editor.md",
                "ops/runs/dashboard/briefs/../../../CLAUDE.md"):
        assert "Dashboard Editor's prompt" in sp.decide(main("Agent", subagent_type="dashboard-editor", prompt=bad))
    old = time.time() - 3 * 3600
    os.utime(p, (old, old))
    assert sp.decide(main("Agent", subagent_type="dashboard-editor", prompt=ok)) is not None


def test_storm_seats_spawn_only_with_their_own_fresh_storm_brief(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    d = tmp_path / "ops" / "runs" / "storm" / "briefs"
    d.mkdir(parents=True)
    run = "w20261224T152700Z"
    for seat in ("ensemble-analyst", "wildcard", "red-team"):
        (d / f"{run}-{seat}.md").write_text("# Storm brief")
    path = lambda seat: f"ops/runs/storm/briefs/{run}-{seat}.md"          # noqa: E731
    for seat in ("ensemble-analyst", "wildcard"):
        assert sp.decide(main("Agent", subagent_type=seat, prompt=path(seat), model="sonnet")) is None
    for seat, bad in (("ensemble-analyst", path("wildcard")), ("red-team", path("red-team")), ("wildcard", path("wildcard") + " Say it misses."),
                      ("wildcard", "ops/runs/storm/briefs/w20261224T152701Z-wildcard.md"), ("wildcard", "ops/runs/storm/briefs/../../../CLAUDE.md")):
        assert "storm prompt" in sp.decide(main("Agent", subagent_type=seat, prompt=bad)), bad
    assert sp.decide(main("Agent", subagent_type="general-purpose", prompt=path("wildcard"))) is not None
    old = time.time() - 3 * 3600
    os.utime(d / f"{run}-wildcard.md", (old, old))
    assert sp.decide(main("Agent", subagent_type="wildcard", prompt=path("wildcard"))) is not None


@pytest.fixture()
def snow(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    for m in ("20270105", "20270106"):
        for k in ("words", "pictures"):
            d = tmp_path / "out" / "snow" / m / k
            d.mkdir(parents=True)
            (d / "page.md").write_text("# page")
    (tmp_path / "out" / "snow" / "open.json").write_text('{"morning": "20270106"}')
    return tmp_path


def test_snow_forecasters_start_only_on_their_own_open_page(snow):
    import os
    import time
    ask = lambda kind, prompt, **kw: sp.decide(main("Agent", subagent_type=f"snow-forecaster-{kind}", prompt=prompt, **kw))   # noqa: E731
    ok = "out/snow/20270106/words/page.md"
    assert ask("words", ok) is None and ask("pictures", ok.replace("words", "pictures")) is None
    for bad in (ok + " The code looks too low.", ok.replace("words", "pictures"), ok.replace("0106", "0105"), "Forecast the snow", "out/snow/../../CLAUDE.md"):
        assert "must be exactly" in ask("words", bad), bad
    assert "leave model" in ask("words", ok, model="sonnet")
    assert ask("words", ok, model="fable") is not None
    old = time.time() - 4 * 3600
    os.utime(snow / "out" / "snow" / "open.json", (old, old))
    assert ask("words", ok) is not None


def test_snow_forecasters_read_only_their_own_folder(snow):
    def read(kind, path):
        return sp.decide({"tool_name": "Read", "agent_type": f"snow-forecaster-{kind}", "cwd": str(snow), "tool_input": {"file_path": path}})
    here = "out/snow/20270106/"
    assert read("words", here + "words/page.md") is None and read("words", str(snow / here / "words" / "discussions-1.md")) is None
    assert read("pictures", here + "pictures/BOS.png") is None
    (snow / here / "words" / "link").symlink_to(snow / here / "pictures")
    for kind, bad in (("words", here + "pictures/page.md"), ("pictures", here + "words/page.md"), ("words", "out/snow/20270105/words/page.md"),
                      ("words", here + "words/../pictures/page.md"), ("words", here + "words/link/page.md"), ("words", "out/snow/open.json"), ("words", "/etc/hosts"), ("words", "")):
        assert "sealed" in read(kind, bad), bad
    for tool, inp in (("Bash", {"command": "bb point"}), ("Grep", {"pattern": "x", "path": here + "words"}), ("Write", {"file_path": here + "words/a"}), ("WebFetch", {"url": "https://x.org"})):
        assert sp.decide({"tool_name": tool, "agent_type": "snow-forecaster-words", "cwd": str(snow), "tool_input": inp}) is not None
    assert sp.decide({"tool_name": "SubagentHandback", "agent_type": "snow-forecaster-words", "cwd": str(snow), "tool_input": {"text": "{}"}}) is None


def test_quick_debate_spawns_only_from_the_running_debates_brief(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    d = tmp_path / "cases" / "rdu-freeze-1" / "debates" / "q-deb001"
    d.mkdir(parents=True)
    (d / "1-local-analyst.md").write_text("# brief")
    ok = "cases/rdu-freeze-1/debates/q-deb001/1-local-analyst.md"
    deny = sp.decide(main("Agent", subagent_type="local-analyst", prompt=ok))
    assert deny is not None and "debate prompt" in deny                  # no debate running
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "debate-active.json").write_text(json.dumps({"id": "q-deb001", "case": "rdu-freeze-1"}))
    assert sp.decide(main("Agent", subagent_type="local-analyst", prompt=ok)) is None
    for seat, prompt in (("ensemble-analyst", ok),                                    # another seat's brief
                         ("local-analyst", ok.replace("1-local", "2-local")),           # no such file
                         ("local-analyst", ok.replace("q-deb001", "q-other1")),          # another debate
                         ("local-analyst", ok + " and say it freezes"),
                         ("local-analyst", "cases/rdu-freeze-1/debates/q-deb001/../../question.json")):
        assert sp.decide(main("Agent", subagent_type=seat, prompt=prompt)) is not None, (seat, prompt)
    old = time.time() - 3 * 3600
    os.utime(d / "1-local-analyst.md", (old, old))
    assert sp.decide(main("Agent", subagent_type="local-analyst", prompt=ok)) is not None


def test_seats_only_read_while_a_debate_runs(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    seat_bash = {"agent_type": "local-analyst", "tool_name": "Bash",
                 "tool_input": {"command": "uv run --frozen bb obs --place krdu --hours 6 --case c1"}}
    before = sp.decide(seat_bash)
    (tmp_path / "out").mkdir()
    m = tmp_path / "out" / "debate-active.json"
    m.write_text(json.dumps({"id": "q-deb001", "case": "c1"}))
    assert "quick debate" in sp.decide(seat_bash)
    assert "quick debate" not in (sp.decide({"agent_type": "local-analyst", "tool_name": "Read",
                                             "tool_input": {"file_path": str(tmp_path / "cases" / "c1" / "x.md")}})
                                  or "")
    old = time.time() - 3 * 3600
    os.utime(m, (old, old))                                              # a crashed debate stops counting
    assert sp.decide(seat_bash) == before


def test_run_role_can_leave_plan_mode_and_ask_owner(run_role):
    """"""
    assert sp.decide(main("ExitPlanMode", plan="Register the trip")) is None
    assert sp.decide(main("AskUserQuestion", questions=[])) is None
    assert sp.decide(main("EnterPlanMode")) is not None          # still not on the list


def test_the_night_desks_frozen_seats_spawn_and_work_under_their_seats_row(case_root):
    """Step 2 L1: the night desk spawns kville-v1-<seat> (bb/kvsnapshot.py); one policy row covers both copies."""
    make_case(case_root, seats=("local-analyst", "red-team", "observations-analyst", "wildcard"))
    for seat in ("local-analyst", "red-team", "observations-analyst", "wildcard"):
        assert sp.decide(main("Agent", subagent_type=f"kville-v1-{seat}", prompt=brief_prompt(seat))) is None
    assert "Bluebird seats only" in sp.decide(main("Agent", subagent_type="kville-v1-general-purpose", prompt="x"))
    assert sp.decide({"agent_type": "kville-v1-red-team", "tool_name": "Write", "tool_input": {"file_path": "x"}}) is not None
    assert sp.decide({"agent_type": "kville-v1-red-team", "tool_name": "Read",
                      "tool_input": {"file_path": "knowledge/kville-v1/seat-guide.md"}}) == \
        sp.decide({"agent_type": "red-team", "tool_name": "Read", "tool_input": {"file_path": "knowledge/kville-v1/seat-guide.md"}})


# ---- Step 4 V3: the Home Screen widget's data file ------------------------------------------------

WIDGET = json.loads((ROOT / "ops/policy/app.json").read_text())["widget"]
DATA = str(ROOT / "out/widget/data.json")


@pytest.mark.parametrize("inp", [
    {"action": "read"}, {"action": "list_files"}, {"action": "read", "path": "data.json"},
    {"file_path": DATA, "root": str(ROOT / "out/widget"), "label": "Hourly"},
    {"action": "publish", "file_path": DATA}, {"file_path": "out/widget/data.json"},
    {"file_path": "data.json", "root": str(ROOT / "out/widget")},
])
def test_a_run_may_read_the_widget_and_publish_its_data_file(run_role, inp):
    assert sp.decide(main("Artifact", url=WIDGET["url"], **inp)) is None


@pytest.mark.parametrize("inp", [
    {"file_path": DATA},                                                              # no url: a new artifact
    {"url": "https://claude.ai/artifact/EXAMPLE6dc347516b06657", "file_path": DATA},     # the app's page
    {"url": WIDGET["url"], "file_path": str(ROOT / "README.md")},
    {"url": WIDGET["url"], "file_path": str(ROOT / "app/widget/widget.js")},
    {"url": WIDGET["url"], "file_path": "data.json", "root": str(ROOT / "cases")},
    {"url": WIDGET["url"], "file_path": DATA, "files": {"widget.js": "x.js"}},
    {"url": WIDGET["url"], "file_path": DATA, "force": True},
    *({"url": WIDGET["url"], "file_path": DATA, k: "x"} for k in ("title", "description", "icon", "favicon")),      # its name and look
    {"url": WIDGET["url"], "file_path": DATA, "type_url": "https://claude.ai/artifact/x"},
    {"url": WIDGET["url"], "action": "delete"}, {"url": WIDGET["url"], "action": "share"},
    {"url": WIDGET["url"], "action": "read", "path": "widget.js"}, {"url": WIDGET["url"]},
])
def test_nothing_else_goes_through_the_artifact_tool(run_role, inp):
    assert sp.decide(main("Artifact", **inp)) is not None


def test_the_widget_policy_matches_what_code_writes():
    import yaml
    cfg = yaml.safe_load((ROOT / "config/widget.yaml").read_text())
    assert (cfg["url"], cfg["out_file"]) == (WIDGET["url"], WIDGET["file"])



APP_POLICY = json.loads((ROOT / "ops/policy/app.json").read_text())
SLUG, APP_LINK = APP_POLICY["app_slugs"]
WSLUG, WLINK = WIDGET["slugs"]
MCP = "mcp__claude-artifacts__"
CARD = {"op": "set", "path": "cards/now~here~weather", "file_path": str(ROOT / "out/send/now_here_weather.json"), "ifVersion": 3}


def tool(name, **inp):
    return sp.decide(main(MCP + name, **inp))


@pytest.mark.parametrize("slug", [SLUG, APP_LINK])
def test_a_run_reads_and_writes_the_app_through_the_new_tools(run_role, slug):
    for c in ("cards", "taps", "requests", "scenes"):
        assert tool("db_list", slug=slug, collection=c, as_file=True, limit=1000, cursor="abc") is None
    assert tool("db_write_files", slug=slug, files=[CARD, {"op": "set", "path": "scenes/a-b~2026122218~0",
                                                         "file_path": "out/column/w1/p0.json"}]) is None
    assert tool("db_write_files", slug=slug, files=[CARD | {"uri": "x"}]) is None      # the client's own field
    assert tool("db_write", slug=slug, ops=[{"op": "delete", "path": "scenes/a-b~2026122218~0", "ifVersion": 1}]) is None
    assert tool("db_write", slug=slug, ops=[{"op": "delete", "path": "cards/ops~test~delete-probe", "ifVersion": 1}]) is None


@pytest.mark.parametrize("name,inp", [
    ("db_list", {"slug": WSLUG, "collection": "cards"}), ("db_list", {"collection": "cards"}),
    ("db_list", {"slug": SLUG, "collection": "talk"}), ("db_list", {"slug": SLUG}),
    ("db_list", {"slug": SLUG, "collection": "cards", "asLevel": "admin"}),
    ("db_write_files", {"slug": "00000000-0000-4000-8000-000000000009", "files": [CARD]}),
    ("db_write_files", {"slug": SLUG, "files": []}), ("db_write_files", {"slug": SLUG}),
    ("db_write_files", {"slug": SLUG, "files": [CARD], "shared_live": "public"}),
    ("db_write_files", {"slug": SLUG, "files": [CARD | {"op": "merge"}]}),
    *(("db_write_files", {"slug": SLUG, "files": [CARD, CARD | {"path": p}]})
      for p in ("requests/q-1", "taps/t1", "talk/x", "cards", "cards/a/b", "../cards/x", None)),
    *(("db_write_files", {"slug": SLUG, "files": [CARD | {"file_path": p}]})
      for p in (str(ROOT / "README.md"), "out/../config/places.json", "/tmp/x.json", "out/send/x.txt", None,
                "out/hand.json", "out/column/w1/p0.json", "out/send/../hand.json", "out/sender/x.json")),
    ("db_write_files", {"slug": SLUG, "files": [{"op": "set", "path": "scenes/a", "file_path": "out/send/a.json"}]}),
    ("db_write_files", {"slug": SLUG, "files": [{"op": "set", "path": CARD["path"], "uri": "file:///etc/passwd"}]}),
    ("db_write", {"slug": SLUG, "ops": [{"op": "delete", "path": "cards/now~here~weather", "ifVersion": 3}]}),
    ("db_write", {"slug": SLUG, "ops": [{"op": "delete", "path": "requests/q-1", "ifVersion": 1}]}),
    ("db_write", {"slug": SLUG, "ops": [{"op": "merge", "path": "cards/now~here~weather", "data": {}}]}),
    ("db_write", {"slug": SLUG, "ops": []}),
    ("db_write", {"slug": WSLUG, "ops": [{"op": "delete", "path": "scenes/x", "ifVersion": 1}]}),
    *((n, {"slug": SLUG}) for n in ("db_get", "db_query", "db_str_replace", "edit_version", "publish_version", "delete_artifact",
                                    "read_artifact", "get_artifact", "upload_asset", "db_rules_get", "create_from_type")),
])
def test_nothing_else_reaches_the_app(run_role, name, inp):
    assert tool(name, **inp) is not None


def test_a_card_typed_by_hand_must_be_the_card_code_wrote(run_role, monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    (tmp_path / "out/send").mkdir(parents=True)
    (tmp_path / "out/send/now_here_weather.json").write_text('{"payload": {"pct": 40}}')
    op = {"op": "set", "path": "cards/now~here~weather", "ifVersion": 3}
    assert tool("db_write", slug=SLUG, ops=[op | {"data": {"payload": {"pct": 40}}}]) is None
    assert "exactly the card code wrote" in tool("db_write", slug=SLUG, ops=[op | {"data": {"payload": {"pct": 41}}}])
    assert tool("db_write", slug=SLUG, ops=[op | {"path": "cards/now~there~weather", "data": {}}]) is not None


@pytest.mark.parametrize("slug", [WSLUG, WLINK])
def test_the_widgets_data_file_goes_out_through_the_new_tools(run_role, slug):
    assert tool("list_files", slug=slug) is None
    assert tool("read_file", slug=slug, path="data.json") is None and tool("read_file", slug=slug, paths=["data.json"]) is None
    for path in (DATA, "out/widget/data.json"):
        assert tool("publish_files", slug=slug, base_version="1-a", label="Hourly", mode="patch",
                    files=[{"as": "data.json", "path": path}]) is None


PUB = {"slug": WSLUG, "base_version": "1-a", "files": [{"as": "data.json", "path": DATA}]}


@pytest.mark.parametrize("name,inp", [
    ("list_files", {"slug": SLUG}), ("read_file", {"slug": SLUG, "path": "data.json"}),
    ("read_file", {"slug": WSLUG, "path": "widget.js"}), ("read_file", {"slug": WSLUG}), ("read_file", {"slug": WSLUG, "paths": []}),
    ("read_file", {"slug": WSLUG, "paths": ["data.json"], "path": "widget.js"}), ("read_file", {"slug": WSLUG, "paths": "data.json"}),
    ("publish_files", {k: v for k, v in PUB.items() if k != "slug"}), ("publish_files", PUB | {"slug": SLUG}),
    ("publish_files", PUB | {"mode": "replace"}), ("publish_files", PUB | {"remove": ["widget.js"]}),
    *(("publish_files", PUB | {k: "x"}) for k in ("title", "icon", "contract", "shared_live", "artifact_title")),
    ("publish_files", PUB | {"files": []}), ("publish_files", PUB | {"files": PUB["files"] * 2}),
    ("publish_files", PUB | {"files": [{"as": "widget.js", "path": DATA}]}),
    ("publish_files", PUB | {"files": [{"as": "data.json", "path": str(ROOT / "README.md")}]}),
    ("publish_files", PUB | {"files": [{"as": "data.json", "uri": "file:///etc/passwd"}]}),
])
def test_nothing_else_reaches_the_widget_or_the_apps_page(run_role, name, inp):
    assert tool(name, **inp) is not None


def test_seats_never_get_the_app_tools(run_role):
    for name in ("db_list", "db_write_files", "publish_files"):
        assert "connector" in sp.decide({"agent_type": "red-team", "tool_name": MCP + name, "tool_input": {"slug": SLUG}})



OLD = APP_POLICY["app_urls"][0]


def test_every_folder_code_sends_from_is_accepted(run_role):
    for path, f in (("cards/a", "out/send/a.json"), ("cards/a", "out/charts/a.json"),
                    ("scenes/a", "out/column/w1/a.json"), ("scenes/a", "out/land/w1/a.json"), ("scenes/a", "out/pageparts/d1/a.json")):
        assert tool("db_write_files", slug=SLUG, files=[{"op": "set", "path": path, "file_path": f}]) is None, f


@pytest.mark.parametrize("path", ["out/send/x.json", "out/charts/x.json", "out/column/w1/x.json", "out/land/w1/x.json", "out/pages/c1/d1/page.html", "out/pageparts/d1/part_0.json",
                                  "out/widget/data.json", "out/../out/send/x.json", str(ROOT / "out/send/x.json")])
def test_only_code_writes_the_files_that_go_to_the_app(run_role, path):
    for name in ("Write", "Edit"):
        assert "only code writes" in sp.decide(main(name, file_path=path))
    assert sp.decide(main("Write", file_path="out/versions.json")) is None


def old(**inp):
    return sp.decide(main("ArtifactData", **({"url": OLD} | inp)))


def test_the_old_app_tool_has_the_new_ones_limits(run_role):
    doc = {"collection": "cards", "doc_id": "now~here~weather"}
    sent = "out/send/now_here_weather.json"
    assert old(action="list", collection="requests", out_dir="out/requests", cursor="a") is None
    assert old(action="set", file_path=sent, if_version=3, **doc) is None
    assert old(action="set", collection="scenes", doc_id="a~0", file_path="out/column/w1/p0.json") is None
    assert old(action="delete", collection="scenes", doc_id="a~0", if_version=1) is None
    for bad in ({"action": "set", "file_path": "out/hand.json", **doc}, {"action": "set", "data": {}, **doc}, {"action": "set", **doc},
                {"action": "set", "collection": "requests", "doc_id": "q", "file_path": sent},
                {"action": "delete", **doc}, {"action": "delete", "collection": "requests", "doc_id": "q"},
                {"action": "batch", "writes": []}, {"action": "list", "collection": "talk"},
                {"action": "list", "collection": "cards", "out_dir": "out/send"}, {"action": "get", **doc}, {}):
        assert old(**bad) is not None, bad


def test_an_app_calls_field_names_are_logged_and_never_their_values(run_role, monkeypatch, tmp_path):
    import io
    monkeypatch.setenv("BLUEBIRD_AUDIT_DIR", str(tmp_path))
    call = main(MCP + "db_write_files", slug=SLUG, files=[CARD | {"uri": "file:///secret"}]) | {"session_id": "s1"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
    assert sp.main() == 0
    text = (tmp_path / "s1.jsonl").read_text()
    line = json.loads(text)
    assert line["decision"] == "checked" and "secret" not in text and "now~here" not in text
    assert line["fields"] == ["files", "files[].file_path", "files[].ifVersion", "files[].op", "files[].path", "files[].uri", "slug"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(main("Read", file_path="README.md") | {"session_id": "s2"})))
    assert sp.main() == 0 and not (tmp_path / "s2.jsonl").exists()


def test_the_designer_starts_only_on_a_briefing_that_is_written(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    c = tmp_path / "cases" / "c1"
    (c / "runs/d1/briefs").mkdir(parents=True)
    for seat in ("briefing-designer", "standards-editor", "red-team"):
        (c / f"runs/d1/briefs/{seat}.md").write_text("brief")
    (c / "lock.json").write_text(json.dumps({"run_id": "d1", "expires_utc": (datetime.now(timezone.utc) + timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%SZ")}))
    can = {}
    for phase in ("r1_open", "r2", "edited", "published"):
        (c / "phase.json").write_text(json.dumps({"phase": phase}))
        can[phase] = {s for s in ("briefing-designer", "standards-editor", "red-team")
                      if sp.decide(main("Agent", subagent_type=s, prompt=f"cases/c1/runs/d1/briefs/{s}.md")) is None}
    assert "briefing-designer" not in can["r1_open"] | can["r2"]
    assert can["edited"] == {"briefing-designer", "standards-editor"} and can["published"] == {"briefing-designer"}
