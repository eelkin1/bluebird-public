"""The live side-by-side (step 2 L1): a pending shared-fetcher change computes beside main; numbers must match."""

import json
import subprocess

from bb import kvsidebyside as sbs

N = {"night": "2027-01-11", "number_a": 0.31, "model": "S", "payload": {"number_a_pct": 31}}


def rec(a=0.31, runs=("gfs 12z",), issued="2027-01-11T21:30:00Z"):
    return {"issued_utc": issued, "nights": [{**N, "number_a": a}], "_runs": [{"run": r} for r in runs]}


def test_same_numbers_match_whatever_the_clock():
    assert sbs.compare(rec(), rec(issued="2027-01-11T21:31:07Z"))["verdict"] == "match"


def test_a_different_number_on_the_same_model_runs_differs():
    r = sbs.compare(rec(), rec(a=0.29))
    assert r["verdict"] == "differs" and "number_a" in r["diffs"][0]


def test_a_new_model_run_between_fetches_is_inconclusive():
    assert sbs.compare(rec(), rec(a=0.29, runs=("gfs 18z",)))["verdict"] == "inconclusive"


def _git(repo, *a):
    subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@e", "PATH": "/usr/bin:/bin", "HOME": str(repo)})


def test_run_writes_a_record_and_status_needs_two_days(tmp_path, monkeypatch):
    origin, repo = tmp_path / "origin", tmp_path / "repo"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "f.txt").write_text("1\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "x")
    _git(origin, "checkout", "-q", "-b", "claude/fetcher")
    (origin / "f.txt").write_text("2\n")
    _git(origin, "commit", "-q", "-am", "fetcher")
    _git(origin, "checkout", "-q", "main")
    _git(tmp_path, "clone", "-q", str(origin), str(repo))
    seen = []

    def runner(base, ref, scratch):
        seen.append((base, (ref / "f.txt").read_text()))
        return {"base": rec(), "ref": rec()}
    monkeypatch.setattr(sbs, "RUNNER", runner)
    r = sbs.run("claude/fetcher", "a20270111T212200Z", root=repo)
    assert r["verdict"] == "match" and seen == [(repo, "2\n")]
    assert json.loads((repo / r["path"]).read_text())["commit"] == r["commit"]
    assert sbs.status("claude/fetcher", root=repo)["state"] == "waiting"
    p = repo / "ops/runs/sidebyside/a20270112T212200Z-claude-fetcher.json"
    p.write_text(json.dumps({**json.loads((repo / r["path"]).read_text()), "made_utc": "2027-01-12T21:30:00Z",
                             "run": "a20270112T212200Z"}))
    assert sbs.status("claude/fetcher", root=repo)["state"] == "passed"
    assert not list((tmp_path).glob("sbs-*"))


def test_unknown_branch_is_an_error_record_not_a_crash(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "f").write_text("x")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "x")
    r = sbs.run("claude/nope", "a1", root=tmp_path)
    assert r["verdict"] == "error"


def test_nothing_pending_ships():
    assert sbs.pending() == []


def test_only_claude_branches_and_no_credentials(monkeypatch):
    import pytest
    from bb import config
    monkeypatch.setattr(config, "load", lambda n: {"pending": ["claude/x-1", "main", "feature/y", "claude/../main", 3]})
    assert sbs.pending() == ["claude/x-1"]
    with pytest.raises(ValueError):
        sbs.run("main", "a1")
    env = sbs.branch_env({"PATH": "/bin", "GH_TOKEN": "t", "ANTHROPIC_API_KEY": "k", "BLUEBIRD_PUSH": "1", "HOME": "/h"})
    assert env == {"PATH": "/bin", "HOME": "/h"}
