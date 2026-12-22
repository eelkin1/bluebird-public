"""bb.commit (spike S8): two runs pushing at once lose nothing. Real git, local bare repo."""

import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from bb import commit

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


@pytest.fixture(autouse=True)
def git_env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)


def sh(cwd, *args):
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


@pytest.fixture
def remote(tmp_path):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    sh(tmp_path, "clone", "-q", str(bare), str(seed))
    (seed / ".gitattributes").write_text("*.jsonl merge=union\n")
    (seed / "ledger").mkdir()
    (seed / "ledger" / "day.jsonl").write_text('{"seed": 1}\n')
    (seed / "plans").mkdir()
    (seed / "plans" / "shared.txt").write_text("base\n")
    sh(seed, "add", ".gitattributes", "ledger", "plans")
    sh(seed, "commit", "-q", "-m", "seed")
    sh(seed, "push", "-q", "origin", "HEAD:main")
    return bare


def clone(remote, path):
    sh(path.parent, "clone", "-q", str(remote), str(path))
    return path


def no_sleep(_):
    pass


def test_refuses_unnamed_and_protected_paths():
    for bad in ([], ["."], ["-A"], ["--all"], ["/etc/x"], ["../x"], ["bb/cards.py"],
                [".claude/settings.json"], ["./ops/hooks/x.py"], ["ops/policy"], ["CLAUDE.md"]):
        with pytest.raises(commit.Refused):
            commit.check_paths(bad)
    assert commit.check_paths(["./ledger/", "ops/runs/x.json"]) == ["ledger", "ops/runs/x.json"]


def test_delay_has_jitter_and_cap():
    assert commit.delay(0, lambda: 0.0) == 1.0
    assert commit.delay(0, lambda: 1.0) == 3.0
    assert commit.delay(10, lambda: 0.5) == commit.MAX_DELAY_S


def test_two_runs_racing_lose_nothing(remote, tmp_path):
    """S8: both clones append to the same ledger file and add their own record, then push at once."""
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    results = {}
    start = threading.Barrier(2)

    def run(name, repo):
        with open(repo / "ledger" / "day.jsonl", "a") as fh:
            fh.write(json.dumps({"run": name}) + "\n")
        (repo / "ops" / "runs").mkdir(parents=True)
        (repo / "ops" / "runs" / f"{name}.json").write_text("{}\n")
        start.wait()
        results[name] = commit.commit_and_push(["ledger", "ops/runs"], f"run {name}", "main",
                                               commit.make_git(repo), sleep=no_sleep)

    threads = [threading.Thread(target=run, args=(n, r)) for n, r in (("a", a), ("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert {r.status for r in results.values()} == {"pushed"}, {k: v.log for k, v in results.items()}
    check = clone(remote, tmp_path / "check")
    lines = (check / "ledger" / "day.jsonl").read_text().splitlines()
    assert sorted(lines) == sorted(['{"seed": 1}', '{"run": "a"}', '{"run": "b"}'])
    assert (check / "ops" / "runs" / "a.json").exists() and (check / "ops" / "runs" / "b.json").exists()


def test_stale_clone_rebases_then_pushes(remote, tmp_path):
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    (a / "ledger" / "a.jsonl").write_text("{}\n")
    assert commit.commit_and_push(["ledger"], "a", "main", commit.make_git(a), sleep=no_sleep).status == "pushed"
    (b / "ledger" / "b.jsonl").write_text("{}\n")
    res = commit.commit_and_push(["ledger"], "b", "main", commit.make_git(b), sleep=no_sleep)
    assert res.status == "pushed" and res.attempts == 1
    assert sh(b, "log", "--format=%s", "-3").splitlines() == ["b", "a", "seed"]  # linear, no merge commit


def test_real_conflict_aborts_rebase_and_keeps_commit(remote, tmp_path):
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    (a / "plans" / "shared.txt").write_text("from a\n")
    assert commit.commit_and_push(["plans"], "a", "main", commit.make_git(a), sleep=no_sleep).status == "pushed"
    (b / "plans" / "shared.txt").write_text("from b\n")
    sleeps = []
    res = commit.commit_and_push(["plans"], "b", "main", commit.make_git(b), sleep=sleeps.append)
    assert res.status == "failed" and res.attempts == commit.RETRIES
    assert len(sleeps) == commit.RETRIES - 1
    assert all("rebase failed, aborted" in line for line in res.log)
    assert not (b / ".git" / "rebase-merge").exists() and not (b / ".git" / "rebase-apply").exists()
    assert sh(b, "log", "--format=%s", "-1") == "b"  # nothing lost locally
    assert (b / "plans" / "shared.txt").read_text() == "from b\n"


def test_only_named_paths_are_committed(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    (a / "ledger" / "x.jsonl").write_text("{}\n")
    (a / "stray.txt").write_text("not mine\n")
    assert commit.commit_and_push(["ledger"], "x", "main", commit.make_git(a), sleep=no_sleep).status == "pushed"
    assert "stray.txt" not in sh(a, "show", "--name-only", "--format=", "HEAD")
    assert sh(a, "status", "--porcelain") == "?? stray.txt"


def test_nothing_to_commit(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    res = commit.commit_and_push(["ledger"], "x", "main", commit.make_git(a), sleep=no_sleep)
    assert res.status == "nothing"


def test_cli_failure_writes_ops_card(remote, tmp_path, monkeypatch, capsys):
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    (a / "plans" / "shared.txt").write_text("from a\n")
    assert commit.main(["-m", "a", "--branch", "main", "--repo", str(a), "plans"]) == 0
    (b / "plans" / "shared.txt").write_text("from b\n")
    monkeypatch.setattr(commit.time, "sleep", no_sleep)
    rc = commit.main(["-m", "b", "--branch", "main", "--repo", str(b), "--run", "r9", "--slot", "s1", "plans"])
    assert rc == 3
    batch = json.loads((b / "out" / "cards_batch.json").read_text())
    assert batch["writes"][0]["doc_id"] == "ops~commit~s1"
    assert "rebase failed" in batch["writes"][0]["data"]["payload"]["last_error"]  # reason kept
    assert json.loads((b / "out" / "commit_failed.json").read_text())["run_id"] == "r9"
    assert commit.main(["-m", "x", "--branch", "main", "--repo", str(b), "."]) == 2


def test_two_runs_racing_to_a_new_branch(remote, tmp_path):
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    results = {}
    start = threading.Barrier(2)

    def run(name, repo):
        with open(repo / "ledger" / "day.jsonl", "a") as fh:
            fh.write(json.dumps({"run": name}) + "\n")
        start.wait()
        results[name] = commit.commit_and_push(["ledger"], name, "claude/spike-state",
                                               commit.make_git(repo), sleep=no_sleep)

    threads = [threading.Thread(target=run, args=(n, r)) for n, r in (("a", a), ("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert {r.status for r in results.values()} == {"pushed"}, {k: v.log for k, v in results.items()}
    check = tmp_path / "check"
    sh(tmp_path, "clone", "-q", "-b", "claude/spike-state", str(remote), str(check))
    assert sorted((check / "ledger" / "day.jsonl").read_text().splitlines()) == sorted(
        ['{"seed": 1}', '{"run": "a"}', '{"run": "b"}'])


def test_results_branch_from_an_older_main(remote, tmp_path):
    # Level 1.7 S10: a run checks out a newer main and pushes to a claude/ branch that an
    # earlier run created from an older main. Only the run's own commit may be replayed.
    a = clone(remote, tmp_path / "a")
    (a / "ledger" / "day.jsonl").write_text('{"seed": 1}\n{"run": "old"}\n')
    assert commit.commit_and_push(["ledger"], "old run", "claude/spike-x", commit.make_git(a),
                                  sleep=no_sleep).status == "pushed"
    seed = clone(remote, tmp_path / "seed2")  # main moves on, touching the same file
    (seed / "plans" / "shared.txt").write_text("main moved\n")
    (seed / "ledger" / "day.jsonl").write_text('{"seed": 2}\n')
    sh(seed, "commit", "-q", "-am", "main moves")
    sh(seed, "push", "-q", "origin", "HEAD:main")
    b = clone(remote, tmp_path / "b")
    (b / "plans" / "new.txt").write_text("from the new run\n")
    res = commit.commit_and_push(["plans/new.txt"], "new run", "claude/spike-x", commit.make_git(b), sleep=no_sleep)
    assert res.status == "pushed", res.log
    check = tmp_path / "check"
    sh(tmp_path, "clone", "-q", "-b", "claude/spike-x", str(remote), str(check))
    assert (check / "plans" / "new.txt").read_text() == "from the new run\n"
    assert '{"run": "old"}' in (check / "ledger" / "day.jsonl").read_text()
    assert sh(check, "log", "--format=%s", "-3").splitlines() == ["new run", "old run", "seed"]


def test_results_branch_without_an_origin_main_ref(remote, tmp_path):
    # Run r20261129T215510Z: the session's checkout had no origin/main ref, so the merge-base
    # failed and a plain pull --rebase replayed main's history onto the results branch.
    a = clone(remote, tmp_path / "a")
    (a / "ledger" / "day.jsonl").write_text('{"seed": 1}\n{"run": "old"}\n')
    assert commit.commit_and_push(["ledger"], "old run", "claude/spike-y", commit.make_git(a),
                                  sleep=no_sleep).status == "pushed"
    seed = clone(remote, tmp_path / "seed2")
    (seed / "ledger" / "day.jsonl").write_text('{"seed": 2}\n')
    sh(seed, "commit", "-q", "-am", "main moves")
    sh(seed, "push", "-q", "origin", "HEAD:main")
    for name, cut_fetch in (("b", False), ("c", True)):
        b = clone(remote, tmp_path / name)
        sh(b, "update-ref", "-d", "refs/remotes/origin/main")
        (b / "plans" / f"{name}.txt").write_text("new\n")
        if cut_fetch:   # main can't be fetched either: the run's own commit's parent is used
            git = commit.make_git(b)

            def blocked(args, _git=git):
                if args[:3] == ["fetch", "origin", "main"]:
                    return subprocess.CompletedProcess(args, 128, "", "fatal: no main")
                return _git(args)
            res = commit.commit_and_push([f"plans/{name}.txt"], f"run {name}", "claude/spike-y", blocked, sleep=no_sleep)
        else:
            res = commit.commit_and_push([f"plans/{name}.txt"], f"run {name}", "claude/spike-y",
                                         commit.make_git(b), sleep=no_sleep)
        assert res.status == "pushed", res.log
    check = tmp_path / "check"
    sh(tmp_path, "clone", "-q", "-b", "claude/spike-y", str(remote), str(check))
    assert sh(check, "log", "--format=%s", "-4").splitlines() == ["run c", "run b", "old run", "seed"]


def test_failure_card_id_is_lower_case(remote, tmp_path, monkeypatch):
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    (a / "plans" / "shared.txt").write_text("from a\n")
    assert commit.main(["-m", "a", "--branch", "main", "--repo", str(a), "plans"]) == 0
    (b / "plans" / "shared.txt").write_text("from b\n")
    monkeypatch.setattr(commit.time, "sleep", no_sleep)
    rc = commit.main(["-m", "b", "--branch", "main", "--repo", str(b), "--run", "i20261129T201340Z",
                      "--slot", "test-i20261129T201340Z", "plans"])
    assert rc == 3
    batch = json.loads((b / "out" / "cards_batch.json").read_text())
    assert batch["writes"][0]["doc_id"] == "ops~commit~test-i20261129t201340z"


def test_stale_origin_main_ref_replays_only_the_runs_commit(remote, tmp_path):
    # R12 check runs m20261201T150635Z / m20261201T150704Z: the run's checkout was at main's
    # tip, but its origin/main ref was about 50 commits old (cached environment), so the
    # merge-base replayed main's own history and conflicted ("could not apply abc1234").
    seed = clone(remote, tmp_path / "seed2")
    for text in ("x\n", "y\n"):  # two main commits editing the same line
        (seed / "plans" / "shared.txt").write_text(text)
        sh(seed, "commit", "-q", "-am", f"main {text.strip()}")
    sh(seed, "push", "-q", "origin", "HEAD:main")
    old = sh(seed, "rev-parse", "HEAD~2")
    for name, target in (("a", "main"), ("b", "claude/side")):
        run = clone(remote, tmp_path / name)  # checkout at main's tip
        sh(run, "update-ref", "refs/remotes/origin/main", old)  # stale ref
        (run / "plans" / f"{name}.txt").write_text("record\n")
        res = commit.commit_and_push([f"plans/{name}.txt"], f"run {name}", target,
                                     commit.make_git(run), sleep=no_sleep)
        assert res.status == "pushed", res.log
    check = clone(remote, tmp_path / "check")
    assert sh(check, "log", "--format=%s", "-3").splitlines() == ["run a", "main y", "main x"]


def test_unsaved_tracked_change_elsewhere_does_not_block_the_push(remote, tmp_path):
    """"""
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    (a / "ledger" / "a.jsonl").write_text("{}\n")
    assert commit.commit_and_push(["ledger"], "a", "main", commit.make_git(a), sleep=no_sleep).status == "pushed"
    (b / "plans" / "shared.txt").write_text("changed, not committed\n")      # tracked, unstaged
    (b / "ledger" / "b.jsonl").write_text("{}\n")
    res = commit.commit_and_push(["ledger"], "b", "main", commit.make_git(b), sleep=no_sleep)
    assert res.status == "pushed", res.log
    assert (b / "plans" / "shared.txt").read_text() == "changed, not committed\n"
    assert "shared.txt" not in sh(b, "show", "--stat", "--format=", "HEAD")


def test_named_path_that_does_not_exist_is_skipped(remote, tmp_path):
    """Level 3.4 seg 1: the intake names data/snapshots/ but only writes a snapshot in its
    fallback; a missing optional path must not fail the whole commit (git add would refuse it)."""
    a = clone(remote, tmp_path / "a")
    (a / "ledger" / "x.jsonl").write_text("{}\n")
    res = commit.commit_and_push(["ledger", "data/snapshots/"], "x", "main", commit.make_git(a), sleep=no_sleep)
    assert res.status == "pushed"
    assert any("data/snapshots" in line and "skipped" in line for line in res.log)


def test_deleted_tracked_path_is_still_committed(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    (a / "plans" / "shared.txt").unlink()
    (a / "plans").rmdir()
    res = commit.commit_and_push(["plans"], "x", "main", commit.make_git(a), sleep=no_sleep)
    assert res.status == "pushed"
    assert "plans/shared.txt" in sh(a, "show", "--name-only", "--format=", "HEAD")


def test_only_missing_paths_is_nothing(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    res = commit.commit_and_push(["data/snapshots"], "x", "main", commit.make_git(a), sleep=no_sleep)
    assert res.status == "nothing"


# ----- step 1 F2 1.7: conflict markers never reach a commit -------------------------------------
def test_autostash_conflict_keeps_the_runs_own_copy(remote, tmp_path):
    """"""
    a, b = clone(remote, tmp_path / "a"), clone(remote, tmp_path / "b")
    (a / "plans" / "shared.txt").write_text("upstream: working\n")
    assert commit.commit_and_push(["plans"], "a", "main", commit.make_git(a), sleep=no_sleep).status == "pushed"
    (b / "plans" / "shared.txt").write_text("local: done\n")              # tracked, not committed yet
    (b / "ledger" / "b.jsonl").write_text("{}\n")
    res = commit.commit_and_push(["ledger"], "b", "main", commit.make_git(b), sleep=no_sleep)
    assert res.status == "pushed", res.log
    assert (b / "plans" / "shared.txt").read_text() == "local: done\n"
    assert any("autostash conflict on plans/shared.txt" in line for line in res.log)
    res2 = commit.commit_and_push(["plans"], "b2", "main", commit.make_git(b), sleep=no_sleep)
    assert res2.status == "pushed"
    assert sh(b, "show", "HEAD:plans/shared.txt") == "local: done"


def test_commit_refuses_a_file_with_conflict_markers(remote, tmp_path):
    a = clone(remote, tmp_path / "a")
    (a / "plans" / "shared.txt").write_text("{\n<<<<<<< Updated upstream\n x\n=======\n y\n>>>>>>> Stashed changes\n}\n")
    (a / "plans" / "ok.txt").write_text("fine\n")
    with pytest.raises(commit.Refused, match="conflict markers in plans/shared.txt"):
        commit.commit_and_push(["plans"], "x", "main", commit.make_git(a), sleep=no_sleep)
    assert sh(a, "diff", "--cached", "--name-only") == ""                  # nothing left staged


def test_marker_pattern_only_matches_whole_marker_lines():
    assert commit.has_markers("a\n=======\nb")
    assert commit.has_markers(">>>>>>> Stashed changes")
    assert not commit.has_markers("a ======= b\n'<<<<<<<' inside text\n========\n")
