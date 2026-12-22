"""The lock's real check, against the approved record, in a throwaway git repository (offline)."""

import subprocess

import pytest

from bb import lockstate

LIST = ("protected .claude/\nprotected CLAUDE.md\nprotected ops/hooks/\nprotected ops/policy/\n"
        "protected config/budget.yaml\ntier1 bb/grace.py\ntier1 config/kville.yaml\ntier2 bb/x.py\n")


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo, check=True,
                   capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(lockstate, "CHECK", None)      # the real check, not conftest's
    for rel in ("bb/x.py", "bb/grace.py", ".claude/settings.json", "ops/hooks/h.py", "ops/policy/p.json", "CLAUDE.md",
                "config/kville.yaml", "config/budget.yaml"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("v1\n")
    (tmp_path / "ops/policy/kville_path.txt").write_text(LIST)
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    lockstate.approve(tmp_path)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "lock")
    return tmp_path


def test_match(repo):
    assert lockstate.state(repo)["locked"]


def test_shared_code_never_blocks(repo):
    (repo / "bb/x.py").write_text("v2\n")
    assert lockstate.state(repo)["locked"]


@pytest.mark.parametrize("rel", [".claude/settings.json", ".claude/agents/new.md", "ops/hooks/h.py", "ops/policy/p.json",
                                 "ops/policy/kville_path.txt", "CLAUDE.md", "config/budget.yaml"])
@pytest.mark.parametrize("committed", [True, False])
def test_an_agent_permission_change_stops_every_agent_run(repo, rel, committed):
    (repo / rel).parent.mkdir(exist_ok=True)
    (repo / rel).write_text((repo / rel).read_text() + "# x\n" if (repo / rel).exists() else "new\n")
    if committed:
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "skipped the record")
    s = lockstate.state(repo)
    assert s["blocked"] and s["night_desk_blocked"] and s["changed"] == [rel]


def test_a_kville_change_stops_only_the_night_desk(repo):
    (repo / "bb/grace.py").write_text("v2\n")
    s = lockstate.state(repo)
    assert not s["blocked"] and s["night_desk_blocked"] and s["changed"] == ["bb/grace.py"]


def test_a_deleted_file_is_caught(repo):
    (repo / "ops/hooks/h.py").unlink()
    assert lockstate.state(repo)["changed"] == ["ops/hooks/h.py"]


def test_taking_a_path_off_the_list_does_not_hide_it(repo):
    (repo / "ops/policy/kville_path.txt").write_text(LIST.replace("tier1 bb/grace.py\n", ""))
    (repo / "bb/grace.py").write_text("v2\n")
    s = lockstate.state(repo)
    assert s["blocked"] and s["changed"] == ["bb/grace.py", "ops/policy/kville_path.txt"]


def test_a_missing_record_blocks(repo):
    (repo / lockstate.RECORD).unlink()
    s = lockstate.state(repo)
    assert s["blocked"] and "missing" in s["say"]


@pytest.mark.parametrize("bad", ["=======", "<<<<<<< HEAD", "abc bb/grace.py", "f" * 40])
def test_a_damaged_record_blocks_and_names_the_line(repo, bad):
    """Review B8: one leftover merge marker used to turn the whole lock off."""
    f = repo / lockstate.RECORD
    lines = f.read_text().splitlines()
    f.write_text("\n".join([*lines[:3], bad, *lines[3:]]) + "\n")
    s = lockstate.state(repo)
    assert s["blocked"] and s["night_desk_blocked"] and "Line 4 of ops/policy/approved.txt can't be read" in s["say"]


def test_a_damaged_list_blocks_too(repo):
    f = repo / "ops/policy/kville_path.txt"
    f.write_text(f.read_text() + "=======\n")
    s = lockstate.state(repo)
    assert s["blocked"] and "kville_path.txt" in s["say"]


@pytest.mark.parametrize("rel,ignore", [(".claude/agents/hidden.md", "hidden.md"), ("bb/CLAUDE.md", None), (".mcp.json", None),
                                        ("docs/.claude/settings.json", None), ("CLAUDE.local.md", "CLAUDE.local.md")])
def test_files_that_instruct_agents_are_seen_anywhere(repo, rel, ignore):
    if ignore:
        (repo / ".git/info/exclude").write_text(ignore + "\n")
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text("new\n")
    s = lockstate.state(repo)
    assert s["blocked"] and s["changed"] == [rel]


def test_leftovers_git_ignores_never_block(repo):
    (repo / ".git/info/exclude").write_text("__pycache__/\n.claude/settings.local.json\n")
    for rel in ("ops/hooks/__pycache__/h.pyc", ".claude/hooks/__pycache__/h.pyc", ".claude/settings.local.json"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x")
    assert lockstate.state(repo)["locked"]


def test_approve_lists_what_it_approves_and_what_is_not_this_branchs(repo):
    (repo / "bb/grace.py").write_text("slipped in\n")
    git(repo, "commit", "-q", "-am", "on main, no record")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / ".claude/settings.json").write_text("v2\n")
    got = lockstate.approve(repo)
    assert got[0] == "changed .claude/settings.json" and got[1].startswith("changed bb/grace.py  <- NOT this branch's") and len(got) == 2


def test_updating_the_record_approves(repo):
    (repo / ".claude/settings.json").write_text("v2\n")
    lockstate.approve(repo)
    s = lockstate.state(repo)       # not committed: a run can't approve its own edit
    assert s["blocked"] and s["changed"] == [lockstate.RECORD]
    git(repo, "commit", "-q", "-am", "the pull request")
    assert lockstate.state(repo)["locked"]


def test_a_run_cannot_commit_the_record():
    from bb import commit
    assert any(lockstate.RECORD.startswith(p + "/") for p in commit.PROTECTED)


def test_a_folder_without_git_never_blocks(repo):
    subprocess.run(["rm", "-rf", str(repo / ".git")], check=True)
    s = lockstate.state(repo)
    assert s["status"] == "error" and not s["blocked"]


def test_this_repository_matches_its_record():
    """If this fails you changed a file the lock covers."""
    want, have = lockstate.approved(), lockstate.fingerprints()
    assert sorted(p for p in set(want) | set(have) if want.get(p) != have.get(p)) == []
