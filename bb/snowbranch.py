"""The snow trial's own branch: saved mornings and answers go there, never to main (ops/prereg/snow-forecasters.md, "Where it runs").

`add` puts files on top of whatever the branch holds and pushes one ordinary commit; a file already there is never changed, because
an answer that could be rewritten later would be worth nothing. `read` gives files back.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path

from bb import config

WHO = {"GIT_AUTHOR_NAME": "bluebird-snow", "GIT_AUTHOR_EMAIL": "snow@bluebird.invalid",
       "GIT_COMMITTER_NAME": "bluebird-snow", "GIT_COMMITTER_EMAIL": "snow@bluebird.invalid"}


class Exists(ValueError):
    pass


def _git(args: list[str], cwd: Path, env: dict | None = None, data: bytes | None = None) -> bytes:
    r = subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True, env={**os.environ, **WHO, **(env or {})})
    if r.returncode:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.decode(errors='replace')[:300]}")
    return r.stdout


def branch(which: str = "branch") -> str:
    b = config.load("snowtrial")[which]
    if not b.startswith("claude/"):
        raise ValueError(f"{b!r} is not a branch of the trial")
    return b


def tip(repo: Path | None = None, remote: str = "origin", which: str = "branch") -> str | None:
    """The branch's newest commit, fetched without its files (hundreds of MB by spring; one is fetched when read); None before its first."""
    repo, b = repo or config.ROOT, branch(which)
    ref = f"refs/remotes/{remote}/{b}"
    if not _git(["ls-remote", remote, f"refs/heads/{b}"], repo).strip():
        return None
    _git(["fetch", "--depth", "1", "--filter=blob:none", remote, f"+refs/heads/{b}:{ref}"], repo)
    return _git(["rev-parse", ref], repo).decode().strip()


def names(under: str = "", repo: Path | None = None, remote: str = "origin") -> list[str]:
    repo = repo or config.ROOT
    t = tip(repo, remote)
    return [] if t is None else [n for n in _git(["ls-tree", "-r", "--name-only", t], repo).decode().splitlines() if n.startswith(under)]


def read(files: list[str], repo: Path | None = None, remote: str = "origin") -> dict[str, bytes]:
    repo = repo or config.ROOT
    t = tip(repo, remote) if files else None
    if files and t is None:
        raise FileNotFoundError(f"no branch {branch()} yet")
    return {n: _git(["show", f"{t}:{n}"], repo) for n in files}


def add(files: dict[str, bytes], message: str, repo: Path | None = None, remote: str = "origin", tries: int = 4, sleep=time.sleep,
        which: str = "branch") -> str:
    """Commit new files onto the branch and push. A file already there with the same bytes is skipped; with others, Exists."""
    repo, b = repo or config.ROOT, branch(which)
    for k in range(tries):
        parent = tip(repo, remote, which)
        with tempfile.TemporaryDirectory() as td:
            env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
            have = {}
            if parent:
                _git(["read-tree", parent], repo, env)
                have = {line.split("\t", 1)[1]: line.split()[2] for line in _git(["ls-tree", "-r", parent], repo).decode().splitlines()}
            new = 0
            for name, data in sorted(files.items()):
                sha = _git(["hash-object", "-w", "--stdin"], repo, env, data).decode().strip()
                if name in have:
                    if have[name] != sha:
                        raise Exists(f"{name} is already saved and is never changed")
                    continue
                _git(["update-index", "--add", "--cacheinfo", f"100644,{sha},{name}"], repo, env)
                new += 1
            if not new:
                return parent
            tree = _git(["write-tree", "--missing-ok"], repo, env).decode().strip()
            commit = _git(["commit-tree", tree, *(["-p", parent] if parent else []), "-m", message], repo, env).decode().strip()
        try:
            _git(["push", remote, f"{commit}:refs/heads/{b}"], repo)
            return commit
        except RuntimeError:
            if k == tries - 1:
                raise
            sleep(2 ** (k + 1))
    raise AssertionError
