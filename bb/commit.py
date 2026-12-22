"""bb commit: commit named paths and push, surviving another run pushing at the same time.

Product Document section 24 (State): "`bb commit` runs `git pull --rebase` and push, with
5 retries and jittered backoff. It never hand-merges: on conflict it aborts the rebase. If
every retry fails, it writes the payload to the app database and raises an ops card.
Commits name their paths, never `git add -A`." Spike S8 (level 1.5) checks that two runs
writing at once lose nothing.

    python -m bb.commit --message MSG --branch BRANCH [--run RUN --slot SLOT] PATH [PATH ...]

Exit codes: 0 pushed (or nothing to commit), 2 refused (bad paths or arguments), 3 every
retry failed: the local commit is kept, an `ops/commit/<slot>` card is added to
`out/cards_batch.json` for the agent to publish, and a record goes to
`out/commit_failed.json`. Never force-pushes. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import random
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

RETRIES = 5
BASE_DELAY_S = 2.0
MAX_DELAY_S = 30.0
PROTECTED = (".claude", ".mcp.json", "CLAUDE.md", "bb", "ops/hooks", "ops/policy", "config/budget.yaml", ".git")
REFUSED_WORDS = (".", "./", "-A", "--all", "-u", "--update", ":/", "*")


class Refused(ValueError):
    pass


MARKER = re.compile(r"^(<{7}(?: .*)?|={7}|>{7}(?: .*)?)$", re.M)


def has_markers(text: str) -> bool:
    return bool(MARKER.search(text))


def marked_files(git: "Git", paths: list[str]) -> list[str]:
    """Staged files under `paths` whose staged text holds a conflict marker."""
    names = git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "--", *paths])
    out = []
    for n in (names.stdout or "").splitlines():
        try:
            blob = git(["show", f":{n}"])
        except UnicodeDecodeError:      # binary file: not a text conflict
            continue
        if blob.returncode == 0 and has_markers(blob.stdout or ""):
            out.append(n)
    return out


def keep_own_copy_after_autostash(git: "Git", res: "Result") -> None:
    """After a rebase whose autostash could not be put back cleanly, the run's own unsaved files
    hold conflict markers. Put back the run's own copy (what was on disk before the pull; the
    stash entry stays as a record) and log it, so no later commit picks up the markers."""
    bad = git(["diff", "--name-only", "--diff-filter=U"])
    for n in (bad.stdout or "").split():
        git(["checkout", "--theirs", "--", n])     # in a stash apply, "theirs" is the stashed copy
        git(["reset", "-q", "--", n])
        res.log.append(f"autostash conflict on {n}: kept this run's own copy (stash kept)")


@dataclass
class Result:
    status: str  # pushed | nothing | failed
    attempts: int = 0
    commit: str = ""
    log: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"status": self.status, "attempts": self.attempts, "commit": self.commit, "log": self.log}


Git = Callable[[list[str]], subprocess.CompletedProcess]


def make_git(cwd: Path) -> Git:
    def run(args: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=300)
    return run


def check_paths(paths: list[str]) -> list[str]:
    if not paths:
        raise Refused("name the paths to commit")
    clean = []
    for p in paths:
        if p in REFUSED_WORDS or p.startswith("-"):
            raise Refused(f"{p!r} is not a named path (never git add -A)")
        norm = posixpath.normpath(p) if not p.startswith("/") else ""
        if not norm or norm == "." or norm.split("/")[0] == "..":
            raise Refused(f"{p!r} must be a relative path inside the repository")
        if any(norm == q or norm.startswith(q + "/") for q in PROTECTED):
            raise Refused(f"{p!r} is a protected path; runs never commit it")
        clean.append(norm)
    return clean


def delay(attempt: int, rand: Callable[[], float]) -> float:
    """Exponential backoff with jitter: base * 2^attempt, scaled by 0.5 to 1.5."""
    return min(MAX_DELAY_S, BASE_DELAY_S * (2 ** attempt)) * (0.5 + rand())


def find_base(git: Git, made_commit: bool) -> str:
    """The main this checkout started from."""
    candidates = []
    if git(["fetch", "origin", "main"]).returncode == 0:
        candidates.append("FETCH_HEAD")
    candidates.append("origin/main")
    for ref in candidates:
        mb = git(["merge-base", "HEAD", ref])
        if mb.returncode == 0 and mb.stdout.strip():
            return mb.stdout.strip()
    if made_commit:
        parent = git(["rev-parse", "HEAD~1"])
        if parent.returncode == 0:
            return parent.stdout.strip()
    return ""


def commit_and_push(paths: list[str], message: str, branch: str, git: Git, *,
                    retries: int = RETRIES, sleep: Callable[[float], None] | None = None,
                    rand: Callable[[], float] = random.random, base: str | None = None) -> Result:
    """`base`: the commit this checkout started from on the target branch (default: its
    merge-base with origin/main). Only commits after it are replayed."""
    sleep = sleep or time.sleep
    paths = check_paths(paths)
    if not message.strip():
        raise Refused("commit message is empty")
    res = Result("failed")
    # A named path with nothing in it, tracked or new, is skipped rather than failing `git add`
    # (level 3.4: the intake names data/snapshots/, written only by its snapshot fallback).
    present = []
    for p in paths:
        found = git(["ls-files", "--cached", "--others", "--exclude-standard", "--", p])
        if found.returncode == 0 and not found.stdout.strip():
            res.log.append(f"{p}: nothing there; skipped")
        else:
            present.append(p)
    if not present:
        res.status = "nothing"
        return res
    paths = present
    add = git(["add", "--", *paths])
    if add.returncode != 0:
        res.log.append(f"add failed: {add.stderr.strip()[:300]}")
        return res
    marked = marked_files(git, paths)
    if marked:
        git(["reset", "-q", "--", *paths])
        raise Refused(f"conflict markers in {', '.join(marked)}; not committed (repair the file first)")
    staged = git(["diff", "--cached", "--quiet"])
    if staged.returncode == 0:
        # Nothing new staged; there may still be an earlier unpushed commit to push.
        ahead = git(["rev-list", "--count", f"origin/{branch}..HEAD"])
        if ahead.returncode == 0 and ahead.stdout.strip() == "0":
            res.status = "nothing"
            return res
    else:
        made = git(["commit", "-m", message, "--", *paths])
        if made.returncode != 0:
            res.log.append(f"commit failed: {made.stderr.strip()[:300]}")
            return res
    res.commit = git(["rev-parse", "HEAD"]).stdout.strip()
    if not base:
        base = find_base(git, made_commit=staged.returncode != 0)
    for attempt in range(retries):
        res.attempts = attempt + 1
        exists = git(["ls-remote", "--exit-code", "--heads", "origin", branch])
        if exists.returncode == 2:  # branch not on the remote yet: the push creates it
            pull = subprocess.CompletedProcess([], 0, "", "")
            res.log.append(f"try {attempt + 1}: {branch} not on the remote; pushing to create it")
        elif base:
            pull = git(["fetch", "origin", branch])
            if pull.returncode == 0:
                tip = git(["rev-parse", "FETCH_HEAD"]).stdout.strip()
                pull = git(["rebase", "--autostash", "--onto", tip, base])
                if pull.returncode == 0:
                    base = tip
        else:
            pull = git(["pull", "--rebase", "--autostash", "--no-edit", "origin", branch])
        if pull.returncode == 0:
            keep_own_copy_after_autostash(git, res)
        if pull.returncode != 0:
            git(["rebase", "--abort"])
            res.log.append(f"try {attempt + 1}: rebase failed, aborted: {(pull.stderr or pull.stdout).strip()[:300]}")
        else:
            push = git(["push", "origin", f"HEAD:refs/heads/{branch}"])  # full ref: works from a detached HEAD
            if push.returncode == 0:
                res.status = "pushed"
                res.commit = git(["rev-parse", "HEAD"]).stdout.strip()
                res.log.append(f"try {attempt + 1}: pushed")
                return res
            res.log.append(f"try {attempt + 1}: push refused: {push.stderr.strip()[:300]}")
        if attempt + 1 < retries:
            sleep(delay(attempt, rand))
    return res


def record_failure(res: Result, run: str, slot: str, message: str, paths: list[str], out: Path) -> None:
    from bb import cards  # local import keeps bb.commit importable on its own
    now = datetime.now(timezone.utc)
    cards.write_json(out / "commit_failed.json", {
        "run_id": run, "slot": slot, "message": message, "paths": paths, **res.as_dict(),
        "failed_utc": cards.utc_text(now)})
    card = {
        "card_id": f"ops/commit/{slot.lower()}",  # card ids are lower case
        "version": cards.CONTRACT_VERSION,
        "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=24)),
        "desk_version": cards.desk_version(),
        "writer": slot,
        "model_runs": [],
        "payload": {"title": "A run could not save its work", "verdict": "Push failed",
                    "why": f"Run {run} could not push after {res.attempts} tries; its commit is kept in out/commit_failed.json.",
                    "run_id": run, "commit": res.commit,
                    # why the last try failed, so the reason survives the run's container
                    "last_error": (res.log[-1] if res.log else "no log")[:400]},
    }
    cards.add_to_batch(out / "cards_batch.json", card)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.commit", description=__doc__.splitlines()[0])
    ap.add_argument("--message", "-m", required=True)
    ap.add_argument("--branch", required=True)
    ap.add_argument("--run", default="unknown")
    ap.add_argument("--slot", default="unknown")
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)
    try:
        res = commit_and_push(args.paths, args.message, args.branch, make_git(args.repo))
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res.as_dict(), indent=2))
    if res.status == "failed":
        record_failure(res, args.run, args.slot, args.message, args.paths, args.repo / "out")
        print("failed: ops card added to out/cards_batch.json; publish it", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
