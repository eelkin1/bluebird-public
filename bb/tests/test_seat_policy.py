"""Offline tests for ops/hooks/seat_policy.py, seat side (level 1.3 segment 2).

Each seat's allowed bb subcommands come from its Agent Manual tab; the bb wn3 rows from
Product Document section 24. Real proof that the hook fires inside subagents is spike S3.
"""

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "ops" / "hooks" / "seat_policy.py"
spec = importlib.util.spec_from_file_location("seat_policy", HOOK)
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)
POLICY = json.loads((ROOT / "ops" / "policy" / "seats.json").read_text())


def bash(seat, command):
    return {"agent_type": seat, "tool_name": "Bash", "tool_input": {"command": command},
            "hook_event_name": "PreToolUse"}


def tool(seat, name, **tool_input):
    return {"agent_type": seat, "tool_name": name, "tool_input": tool_input}


# Agent Manual tabs, typed independently of seats.json.
MANUAL_BB = {
    "pattern-analyst": "chart point trend indices official runs track",
    "ensemble-analyst": "runs ens clusters trend nbm official chart wn3 rain",   # + rain: JC-162 (4.4a)
    "mesoscale-analyst": "sounding thickness point ens chart official runs wn3 rain",   # + rain: JC-162 (4.4a)
    "local-analyst": "official obs point sounding chart wn3 rain",   # + rain: JC-162 (4.4a)
    "observations-analyst": "obs initcheck chart point official runs wn3",
    "climatologist": "climo analogs indices official chart",
    "scout": "",
    "aviation-analyst": "air ens point official obs wn3",
    "red-team": "point ens trend sounding obs initcheck climo chart official wn3",
    "wildcard": "ens sounding point chart climo official wn3 rain",   # + rain: JC-162 (4.4a)
    "advocate": "ens point trend sounding obs chart matrix",
    "decision-analyst": "point ens",
    "standards-editor": "lint",
    "briefing-designer": "page",
    "scorekeeper": "ledger obs official air",
    "dashboard-editor": "",   # level R1 (JC-R1-3): Read only, its brief holds everything
    "snow-forecaster-words": "", "snow-forecaster-pictures": "",   # the snow trial: Read only, its own page
}
# Section 24 table: launch (summary layer) subcommands, then member-layer ones.
SECTION24_WN3 = {
    "ensemble-analyst": ("point trend compare", "lagged tracks clusters outliers"),
    "local-analyst": ("point cross cloud wind analysis precip", ""),
    "mesoscale-analyst": ("precip cloud point wind trend compare", "profile"),   # + wind trend compare: JC-142 (4.4b)
    "observations-analyst": ("analysis point trend", ""),
    "red-team": ("compare cross", "outliers tracks"),
    "wildcard": ("precip point wind compare", "outliers tracks lagged"),   # + point wind compare: JC-143 (4.4b)
    "pattern-analyst": ("", "clusters tracks"),
    "aviation-analyst": ("wind cloud precip", ""),
}
ALL_BB = sorted({s for v in MANUAL_BB.values() for s in v.split()} | {"assemble", "brief", "pull", "render", "staff", "commit", "run"})


def test_roster_matches_manual():
    assert sorted(POLICY["seats"]) == sorted(MANUAL_BB)
    assert POLICY["wn3_member_layer"] is False


@pytest.mark.parametrize("seat", sorted(MANUAL_BB))
def test_seat_bb_rows(seat):
    assert sorted(POLICY["seats"][seat]["bb"]) == sorted(set(MANUAL_BB[seat].split()) | ({"wn3"} if seat in SECTION24_WN3 else set()))
    for sub in ALL_BB:
        reason = sp.decide(bash(seat, f"bb {sub} --case c1"))
        if sub == "wn3":
            continue  # test_wn3_rows
        if sub in MANUAL_BB[seat].split():
            # flag rules aside, an allowed subcommand gets no decision
            if sub in POLICY["seats"][seat].get("flags", {}):
                continue
            assert reason is None, (seat, sub, reason)
        else:
            assert reason, (seat, sub)


@pytest.mark.parametrize("seat", sorted(SECTION24_WN3))
def test_wn3_rows(seat):
    launch, member = (x.split() for x in SECTION24_WN3[seat])
    assert POLICY["seats"][seat]["wn3"] == launch
    assert POLICY["seats"][seat]["wn3_member_layer"] == member
    for w in launch:
        assert sp.decide(bash(seat, f"bb wn3 {w} --case c1")) is None
    for w in member:
        assert "may not run bb wn3" in sp.decide(bash(seat, f"bb wn3 {w} --case c1"))
    for w in ("fetch", "purge"):
        assert sp.decide(bash(seat, f"bb wn3 {w}")) is not None


def test_wn3_member_layer_switch(monkeypatch):
    policy = json.loads(json.dumps(POLICY))
    policy["wn3_member_layer"] = True
    monkeypatch.setattr(sp, "load_policy", lambda: policy)
    assert sp.decide(bash("ensemble-analyst", "bb wn3 clusters --case c1")) is None
    assert sp.decide(bash("ensemble-analyst", "bb wn3 fetch")) is not None
    assert sp.decide(bash("climatologist", "bb wn3 point")) is not None


def test_dashboard_editor_reads_only():
    """Its brief carries everything; it has no Bash, so no bb command and no way to write."""
    assert sp.decide(bash("dashboard-editor", "bb obs --place kbos")) is not None


def test_seats_without_wn3_are_denied_it():
    for seat in ("climatologist", "decision-analyst", "standards-editor", "scorekeeper", "advocate", "scout"):
        assert sp.decide(bash(seat, "bb wn3 point --case c1")) is not None


@pytest.mark.parametrize("command", [
    "bb ens --case c1; rm -rf cases",
    "bb ens --case c1 && git push",
    "bb ens --case c1 | tee x",
    "bb ens --case c1 > cases/c1/x.json",
    "bb ens $(cat /etc/passwd)",
    "bb ens `id`",
    "bb ens --case c1\ngit push",
    "bb ens --case ../../etc",
    "bb ens --file /etc/passwd",
    "bb ens --url https://evil.example",
    "bb ens --case c*",
    "FOO=1 bb ens",
    "python -m bb ens",
    "git status",
    "cat cases/c1/memo.json",
    "bb",
    "",
    "bb ens 'unclosed",
])
def test_bash_shapes_denied(command):
    assert sp.decide(bash("ensemble-analyst", command)) is not None


@pytest.mark.parametrize("command", [
    "bb ens --case c1",
    "uv run bb ens --case c1 --event snow_ge_1in",
    "uv run --frozen bb ens --case=c1",
    "bb ens --case c1 --event 'snow ge 1in'",
])
def test_bash_shapes_allowed(command):
    assert sp.decide(bash("ensemble-analyst", command)) is None


def test_flag_rules():
    assert sp.decide(bash("scorekeeper", "bb air --history --case c1")) is None
    assert sp.decide(bash("scorekeeper", "bb air --status --case c1")) is not None
    assert sp.decide(bash("scorekeeper", "bb air --history --status")) is not None
    assert sp.decide(bash("advocate", "bb matrix --case c1 --show")) is None
    assert sp.decide(bash("advocate", "bb matrix --case c1")) is not None
    assert sp.decide(bash("advocate", "bb matrix --case c1 --show --write")) is not None
    assert sp.decide(bash("aviation-analyst", "bb air --taf --case c1")) is None
    assert sp.decide(bash("observations-analyst", "bb initcheck --case c1")) is None
    assert sp.decide(bash("observations-analyst", "bb initcheck --case c1 --apply")) is not None
    assert sp.decide(bash("red-team", "bb initcheck --apply")) is not None


@pytest.mark.parametrize("name", [
    "Write", "Edit", "NotebookEdit", "Agent", "Task", "WebFetch", "WebSearch", "TodoWrite",
    "mcp__claude-code-remote__fire_trigger", "mcp__Gmail__search_threads", "ArtifactData", "Skill",
])
def test_analyst_tools_denied(name):
    assert sp.decide(tool("local-analyst", name, file_path="cases/c1/x", url="https://x.org", prompt="x")) is not None


@pytest.mark.parametrize("name", ["Read", "Grep", "Glob"])
def test_analyst_read_tools(name, monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    assert sp.decide(tool("local-analyst", name, file_path="cases/c1/snapshot.json", pattern="x")) is None


def test_scout(monkeypatch, tmp_path):
    for name in ("Read", "Grep", "Glob", "Bash", "Write", "Agent", "mcp__x__y"):
        assert sp.decide(tool("scout", name, command="bb ens", file_path="x")) is not None
    assert sp.decide(tool("scout", "WebSearch", query="Durham ice storm")) is None
    # The shipped list (level 4.4b): official weather in, user-content hosts out.
    assert sp.decide(tool("scout", "WebFetch", url="https://www.weather.gov/rah", prompt="p")) is None
    for u in ("https://evil.github.io/x", "https://pastebin.com/x", "https://docs.google.com/x", "https://bit.ly/x",
              "https://x.com/nws", "https://www.reddit.com/r/weather"):
        assert "not on ops/policy/scout_hosts.txt" in sp.decide(tool("scout", "WebFetch", url=u)), u
    (tmp_path / "seats.json").write_text(json.dumps(POLICY))
    (tmp_path / "scout_hosts.txt").write_text("# test\nwww.weather.gov\n*.spc.noaa.gov  # comment\n")
    monkeypatch.setattr(sp, "POLICY_DIR", tmp_path)
    ok = ["https://www.weather.gov/rah", "https://www.spc.noaa.gov/x", "https://WWW.WEATHER.GOV/"]
    bad = ["https://weather.gov/", "https://spc.noaa.gov/", "https://evil.com/?h=www.weather.gov",
           "https://www.weather.gov.evil.com/", "https://u:p@www.weather.gov/", "https://www.weather.gov:8443/",
           "ftp://www.weather.gov/", "file:///etc/passwd", "not a url"]
    for u in ok:
        assert sp.decide(tool("scout", "WebFetch", url=u, prompt="p")) is None, u
    for u in bad:
        assert sp.decide(tool("scout", "WebFetch", url=u, prompt="p")) is not None, u


@pytest.mark.parametrize("seat", ["general-purpose", "Explore", "Plan", "fork", "chief", "unknown"])
def test_non_roster_agents_denied(seat):
    assert "not a Bluebird seat" in sp.decide(tool(seat, "Read", file_path="x"))


@pytest.mark.parametrize("data", [
    None, [], "x", {}, {"agent_type": "local-analyst"}, {"agent_type": "local-analyst", "tool_name": "Bash"},
    {"agent_type": "local-analyst", "tool_name": "Bash", "tool_input": "bb obs"},
    {"agent_type": "", "tool_name": "Read", "tool_input": {}},
    {"agent_type": 5, "tool_name": "Read", "tool_input": {}},
    {"agent_type": "local-analyst", "tool_name": "Bash", "tool_input": {"command": 7}},
])
def test_malformed_input_denied(data):
    assert sp.decide(data) is not None


def test_broken_policy_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "POLICY_DIR", tmp_path)  # no seats.json
    assert "denied to be safe" in sp.decide(bash("local-analyst", "bb obs"))
    assert "denied to be safe" in sp.decide({"tool_name": "Read", "tool_input": {}})
    (tmp_path / "seats.json").write_text("{not json")
    assert "denied to be safe" in sp.decide(bash("local-analyst", "bb obs"))


def test_main_session_ordinary_calls_have_no_decision():
    assert sp.decide({"tool_name": "Bash", "tool_input": {"command": "bb run morning"}}) is None
    assert sp.decide({"agent_type": None, "tool_name": "Read", "tool_input": {"file_path": "bb/x.py"}}) is None




@pytest.fixture(autouse=True)
def _audit_to_tmp(monkeypatch, tmp_path):
    # Denials append to the audit log; keep test runs out of ops/runs/.
    monkeypatch.setenv("BLUEBIRD_AUDIT_DIR", str(tmp_path / "audit"))


def run_hook(stdin: str):
    return subprocess.run([sys.executable, "-S", str(HOOK)], input=stdin, capture_output=True, text=True)


def test_denials_are_audited(tmp_path):
    payload = bash("local-analyst", "git push")
    payload["session_id"] = "sess_1"
    assert run_hook(json.dumps(payload)).returncode == 2
    line = json.loads((tmp_path / "audit" / "sess_1.jsonl").read_text())
    assert line["decision"] == "denied" and line["agent_type"] == "local-analyst" and line["tool"] == "Bash"
    # JC-79 (level 3.4 seg 17): a denied SEAT call records its shape (first words), nothing else.
    assert line["input"] == {"command": "git push"}


def test_hook_process_exit_codes():
    deny = run_hook(json.dumps(bash("local-analyst", "git push")))
    assert deny.returncode == 2 and "Bluebird seat policy:" in deny.stderr and deny.stdout == ""
    ok = run_hook(json.dumps(bash("local-analyst", "bb obs --case c1")))
    assert ok.returncode == 0 and ok.stdout == "" and ok.stderr == ""
    junk = run_hook("not json at all")
    assert junk.returncode == 2


def test_hook_is_fast():
    payload = json.dumps(bash("local-analyst", "bb obs --case c1"))
    run_hook(payload)
    start = time.perf_counter()
    for _ in range(5):
        run_hook(payload)
    assert (time.perf_counter() - start) / 5 < 0.1  # S3 target: under 100 ms a call



def test_every_seat_may_hand_back_its_report():
    """Spike S4 run 1: denying SubagentHandback lost both memos."""
    for seat in ("standards-editor", "dashboard-editor", "scout", "advocate"):
        assert sp.decide({"agent_type": seat, "tool_name": "SubagentHandback",
                          "tool_input": {"report": "memo"}}) is None


def test_built_wn3_seat_commands_pass_the_hook_with_uv_launcher():
    """W-N2 segment 8: the five built bb wn3 commands, as the agent files tell seats to type them."""
    ok = [("ensemble-analyst", "uv run --frozen bb wn3 point krdu --case c1"),
          ("ensemble-analyst", "uv run --frozen bb wn3 compare --event E1 --case c1"),
          ("local-analyst", "uv run --frozen bb wn3 cloud krdu --case c1"),
          ("local-analyst", "uv run --frozen bb wn3 wind krdu --case c1"),
          ("observations-analyst", "uv run --frozen bb wn3 trend --event E1 --case c1"),
          ("red-team", "uv run --frozen bb wn3 compare --event E1 --case c1")]
    for seat, cmd in ok:
        assert sp.decide(bash(seat, cmd)) is None, (seat, cmd)
    assert "may not run bb wn3" in sp.decide(bash("red-team", "uv run --frozen bb wn3 cloud krdu --case c1"))
    assert sp.decide(bash("local-analyst", "uv run --frozen bb wn3 purge --case c1")) is not None


def test_help_is_allowed_but_only_for_usage():
    """"""
    assert sp.decide(bash("local-analyst", "uv run --frozen bb --help")) is None
    assert sp.decide(bash("local-analyst", "uv run --frozen bb point --help")) is None
    assert sp.decide(bash("local-analyst", "uv run --frozen bb ens --help")) is not None      # not its row
    assert sp.decide(bash("local-analyst", "uv run --frozen bb --help; curl x")) is not None



def test_the_designer_writes_only_its_own_page(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    page = str(tmp_path / "out/pages/c1/d20261224T150025Z")
    for ok in ("index.html", "page.js", "page.css"):
        for t in ("Write", "Edit"):
            assert sp.decide(tool("briefing-designer", t, file_path=f"{page}/{ok}")) is None
    for bad in (f"{page}/kit/facts.json", f"{page}/page.html", f"{page}/checks.json", f"{page}/../../../../bb/cli.py", str(tmp_path / "out/pages/x.html"),
                str(tmp_path / "out/pageparts/d1/part_0.json"), str(tmp_path / "cases/c1/runs/d1/briefing.md"), str(tmp_path / ".claude/settings.json"), "/etc/passwd", None):
        assert "only its own page" in sp.decide(tool("briefing-designer", "Write", file_path=bad)), bad
    assert sp.decide(tool("red-team", "Write", file_path=f"{page}/index.html")) is not None
    assert sp.decide(tool("briefing-designer", "WebFetch", url="https://example.com")) is not None


def test_when_its_time_is_up_the_designer_can_only_hand_back(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    (tmp_path / "out").mkdir()
    page = str(tmp_path / "out/pages/c1/d1/index.html")
    for minutes, over in ((5, False), (-1, True)):
        (tmp_path / "out/stage.json").write_text(json.dumps({"round": "design", "until_utc": (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()}))
        got = [sp.decide(tool("briefing-designer", "Write", file_path=page)), sp.decide(bash("briefing-designer", "uv run --frozen bb page --case c1 --run d1"))]
        assert all(bool(g) is over for g in got), got
