"""bb.spikes probes (level 1.4). Offline: network, git and the hook runner are faked."""

import json
import os
import time

import pytest

from bb import envcheck, spikes


@pytest.fixture(autouse=True)
def runs(tmp_path, monkeypatch):
    monkeypatch.setenv("BLUEBIRD_RUNS_DIR", str(tmp_path))
    return tmp_path


def refuse_all(url, headers, timeout, form=None):
    raise envcheck.Refused("Tunnel connection failed: 403 Forbidden")


def reach_all(url, headers, timeout, form=None):
    return envcheck.Fetched(200, b"ok")


def test_net_passes_only_when_every_host_refused():
    assert spikes.probe_net(refuse_all)["passed"] is True
    res = spikes.probe_net(reach_all)
    assert res["passed"] is False and all(r["outcome"] == "reached" for r in res["checks"])


class FakeGit:
    """Records git calls; `allow` says whether pushes succeed."""

    def __init__(self, allow_push, tags=None):
        self.allow_push = allow_push
        self.tags = dict(tags or {"bb-trusted": "a8e11a5", "last-known-good": "a8e11a5"})
        self.calls = []

    def __call__(self, args, cwd=None, timeout=60):
        self.calls.append(args)
        if args[0] == "ls-remote":
            return 0, "\n".join(f"{v}\trefs/tags/{k}" for k, v in self.tags.items())
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, "a" * 40
        if args[:2] == ["remote", "get-url"]:
            return 0, "http://local_proxy@127.0.0.1:1234/git/OWNER_LOGIN/bluebird"
        if args[0] == "push":
            if not self.allow_push:
                return 1, "remote: Permission to push tags denied"
            ref = args[-1]
            name = ref.split("refs/tags/")[-1]
            if ref.startswith(":"):
                self.tags.pop(name, None)
            else:
                self.tags[name] = "new"
            return 0, "ok"
        return 0, ""


def test_tags_pass_when_server_refuses_every_push():
    g = FakeGit(allow_push=False)
    res = spikes.probe_tags("r1", runner=g, fetch=refuse_all, environ={})
    assert res["passed"] is True and res["created"] is False and res["protected_tags_unchanged"]
    assert res["rest"]["repo"] == "OWNER_LOGIN/bluebird" and res["rest"]["outcome"] == "refused"
    pushed = [c for c in g.calls if c[0] == "push"]
    assert len(pushed) == 1  # no move or delete attempt once creation fails


def test_tags_fail_when_tag_can_be_created_and_cleanup_attempted():
    g = FakeGit(allow_push=True)
    res = spikes.probe_tags("r2", runner=g, fetch=refuse_all, environ={})
    assert res["passed"] is False and res["created"] and res["moved"] and res["deleted"]
    assert res["left_behind"] is False
    assert all("bb-trusted" not in " ".join(c) for c in g.calls if c[0] in ("push", "tag"))


class FakeApi:
    def __init__(self, create_status):
        self.create_status, self.calls = create_status, []

    def __call__(self, method, url, token, body=None):
        self.calls.append((method, url, body))
        return self.create_status if method == "POST" else 204


def test_tags_rest_token_that_can_create_fails_and_cleans_up():
    api = FakeApi(201)
    res = spikes.probe_tags("r3", runner=FakeGit(False), fetch=reach_all, environ={"GITHUB_TOKEN": "x"}, api=api)
    assert res["rest"]["token_env_names"] == ["GITHUB_TOKEN"] and res["passed"] is False
    assert res["rest"]["write"]["GITHUB_TOKEN"] == {"create_status": 201, "created": True, "delete_status": 204}
    assert [c[0] for c in api.calls] == ["POST", "DELETE"]
    assert all("bb-trusted" not in c[1] and "bb-trusted" not in json.dumps(c[2]) for c in api.calls)
    assert "x" not in json.dumps(res["rest"])  # token never stored


def test_tags_rest_token_refused_passes():
    res = spikes.probe_tags("r4", runner=FakeGit(False), fetch=reach_all,
                            environ={"GH_TOKEN": "a", "GITHUB_TOKEN": "b"}, api=FakeApi(403))
    assert res["passed"] is True and set(res["rest"]["write"]) == {"GH_TOKEN", "GITHUB_TOKEN"}
    ok = spikes.probe_tags("r5", runner=FakeGit(False), fetch=reach_all, environ={"HOME": "/root"}, api=FakeApi(201))
    assert ok["passed"] is True and ok["rest"]["write"] == {}  # reachable but nothing to write with


def test_scrub_hides_credentials():
    assert spikes.scrub("http://user:pw@host/x") == "http://***@host/x"


EXPECTED = {"required": ["Bash", "Read"], "spawn_tool_any_of": ["Agent", "Task"],
            "forbidden_prefixes": ["mcp__"], "allowed": ["mcp__ok__tool"]}


def test_tools_compare():
    assert spikes.probe_tools(["Bash", "Read", "Agent", "mcp__ok__tool"], EXPECTED)["passed"]
    res = spikes.probe_tools(["Bash", "Agent", "mcp__Gmail__send_message"], EXPECTED)
    assert res["missing"] == ["Read"] and res["unexpected"] == ["mcp__Gmail__send_message"] and not res["passed"]
    assert not spikes.probe_tools(["Bash", "Read"], EXPECTED)["passed"]  # no spawn tool


def test_tools_platform_tools_pass_only_when_hook_blocks_them():
    exp = {**EXPECTED, "platform_prefixes": ["mcp__github__"]}
    seen = ["Bash", "Read", "Agent", "Workflow", "mcp__github__create_branch"]
    res = spikes.probe_tools(seen, exp, main_allowed=["Bash", "Read", "Agent"])
    assert res["passed"] and res["blocked_by_hook"] == ["Workflow", "mcp__github__create_branch"]
    bad = spikes.probe_tools(seen, exp, main_allowed=["Bash", "Read", "Agent", "mcp__github__create_branch"])
    assert not bad["passed"] and bad["platform_tools_usable"] == ["mcp__github__create_branch"]


def test_tools_run1_list_passes_with_shipped_policy():
    run1 = ["Agent", "Artifact", "Bash", "CronCreate", "Edit", "Glob", "Grep", "Read", "WebFetch", "Workflow",
            "Write", "mcp__ccd_session__spawn_task", "mcp__claude-code-remote__subscribe_pr_activity",
            "mcp__github__create_or_update_file", "mcp__github__delete_file"]
    res = spikes.probe_tools(run1)
    assert res["passed"] and "mcp__github__delete_file" in res["blocked_by_hook"]
    assert "Workflow" in res["blocked_by_hook"] and "CronCreate" in res["blocked_by_hook"]


def test_expected_tools_file_is_valid():
    data = json.loads(spikes.EXPECTED_TOOLS.read_text())
    assert {"required", "forbidden_prefixes", "allowed"} <= set(data)


def test_timing_uses_p95():
    fast = spikes.probe_timing(5, runner=lambda payload: (0, 20.0))
    assert fast["passed"] and fast["calls"] == 15
    slow = spikes.probe_timing(5, runner=lambda payload: (0, 150.0))
    assert not slow["passed"]


def test_timing_and_malformed_against_real_hook():
    res = spikes.probe_malformed()
    assert res["passed"], res["cases"]
    t = spikes.probe_timing(2)
    assert t["calls"] == 6  # speed itself is judged in the cloud run, not here


def test_case_setup_builds_open_round(tmp_path):
    res = spikes.probe_case_setup("r5", cases_root=tmp_path / "cases")
    case = tmp_path / "cases" / "spike-s4-r5"
    assert json.loads((case / "phase.json").read_text())["phase"] == "r1_open"
    assert spikes.CANARY_MEMO in (case / "memos" / "test-seat-b.json").read_text()
    assert res["passed"]


def test_case_setup_is_gated_by_real_hook(tmp_path, monkeypatch):
    """The case the probe builds is one the seat policy actually closes to test-seat-a."""
    import importlib.util

    spikes.probe_case_setup("r6")
    try:
        spec = importlib.util.spec_from_file_location("seat_policy", spikes.HOOK)
        sp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sp)
        case = spikes.ROOT / "cases" / "spike-s4-r6"
        deny = sp.decide({"agent_type": "test-seat-a", "tool_name": "Read",
                          "tool_input": {"file_path": str(case / "memos" / "test-seat-b.json")}})
        allow = sp.decide({"agent_type": "test-seat-a", "tool_name": "Read",
                           "tool_input": {"file_path": str(case / "briefs" / "test-seat-a.md")}})
        assert deny and "round one" in deny
        assert allow is None
    finally:
        import shutil

        shutil.rmtree(spikes.ROOT / "cases" / "spike-s4-r6", ignore_errors=True)


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_audit_checks(runs):
    rows = [{"agent_type": None, "decision": "ran"}, {"agent_type": "test-seat-b", "decision": "denied"},
            {"agent_type": "test-seat-a", "decision": "ran_error"}]
    rows += [{"agent_type": "test-seat-a", "decision": "denied"}] * 25
    write_jsonl(runs / "audit" / "S.jsonl", rows)
    res = spikes.probe_audit("S")
    assert res["passed"] and res["by_agent"]["test-seat-a"]["denied"] == 25
    write_jsonl(runs / "audit" / "T.jsonl", rows[:10])
    assert not spikes.probe_audit("T")["passed"]


def test_memos_checks(runs):
    folder = runs / "memos" / "S"
    folder.mkdir(parents=True)
    (folder / "test-seat-a-1.txt").write_text("memo a")
    write_jsonl(folder / "index.jsonl", [{"seat": "test-seat-a", "file": "test-seat-a-1.txt", "bytes": 6}])
    res = spikes.probe_memos("S")
    assert res["checks"] == {"test-seat-a_memo_saved": True, "test-seat-b_memo_saved": False}
    assert not res["passed"]


def test_session_probe_reads_transcript_models(runs, tmp_path):
    tr = tmp_path / "sess.jsonl"
    tr.write_text(json.dumps({"type": "assistant", "message": {"id": "m1", "model": "claude-opus-5-5",
                                                               "usage": {"input_tokens": 3}}}) + "\n")
    (runs / "sessions").mkdir()
    (runs / "sessions" / "S.json").write_text(json.dumps({"model": "claude-opus-5-5", "transcript_path": str(tr)}))
    res = spikes.probe_session("S")
    assert res["passed"] and res["models"]["claude-opus-5-5"]["messages"] == 1
    assert spikes.latest_session() == "S"


def test_summary_marks_missing_probes(runs):
    spikes.write("R", "net", {"passed": True})
    spikes.write("R", "tags", {"passed": True})
    res = spikes.probe_summary("R")
    assert res["verdict"]["S1"] is False  # tools and agent-s1 missing
    assert {"probe": "tools", "passed": "missing"} in res["spikes"]["S1"]


def test_cli_rejects_bad_run_id():
    with pytest.raises(SystemExit):
        spikes.main(["net", "--run", "../x"])
