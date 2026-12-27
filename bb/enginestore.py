"""The forecasting engine's own branch (config/engine.yaml `branch`): each morning's numbers, what the code learns from, and its scores.

Files are only ever added, never changed: a forecast that could be rewritten after the weather would prove nothing. Readers fetch the branch's
list and the one small file they need; the morning job (bb.enginerun) fetches everything once."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

from bb import config
from bb.snowbranch import Exists, _git

__all__ = ["Exists", "Store", "aside"]


def aside(name: str, repo: Path | None = None, remote: str = "origin") -> Path:
    """An empty git folder of its own (out/git/<name>) with the same address and sign-in, for a job that runs beside others: two shallow fetches in one folder break
    each other, and a fetch without files makes every later fetch of that folder leave them out too (reports/reviews/same-day-build.md, B1)."""
    repo = Path(repo or config.ROOT)
    at = repo / "out" / "git" / name
    if (at / "HEAD").exists():
        return at
    at.parent.mkdir(parents=True, exist_ok=True)
    new = Path(tempfile.mkdtemp(dir=at.parent, prefix=f".{name}-"))
    try:
        _git(["init", "-q", "--bare", "."], new)
        kept = _git(["config", "--local", "-z", "--list"], repo).decode().split("\0")
        for key, _, value in (x.partition("\n") for x in kept):
            if key in (f"remote.{remote}.url", f"remote.{remote}.pushurl", "core.sshcommand") or key.startswith(("http.", "credential.", "url.")):
                _git(["config", "--add", key, value], new)
        try:
            new.rename(at)
        except OSError:                     # another process made it first
            if not (at / "HEAD").exists():
                raise
    finally:
        shutil.rmtree(new, ignore_errors=True)
    return at


class Store:
    def __init__(self, repo: Path | None = None, remote: str = "origin", branch: str | None = None):
        self.repo, self.remote = Path(repo or config.ROOT), remote
        self.branch = branch or config.load("engine")["branch"]
        if not self.branch.startswith("claude/"):
            raise ValueError(f"{self.branch!r} is not a branch of the engine's own")
        self.ref = f"refs/remotes/{remote}/{self.branch}"

    def tip(self, whole: bool = False) -> str | None:
        """The newest commit; None before the first. Without `whole` only the list of files comes, each file when it is read."""
        if not _git(["ls-remote", self.remote, f"refs/heads/{self.branch}"], self.repo).strip():
            return None
        for k in range(3):
            try:
                _git(["fetch", "--depth", "1", *([] if whole else ["--filter=blob:none"]), self.remote, f"+refs/heads/{self.branch}:{self.ref}"], self.repo)
                break
            except RuntimeError as e:
                if k == 2 or "shallow" not in str(e):          # another shallow fetch in the same folder at the same moment
                    raise
                time.sleep(1 + k)
        return _git(["rev-parse", self.ref], self.repo).decode().strip()

    def names(self, under: str = "", tip: str | None = None) -> list[str]:
        t = tip or self.tip()
        return [] if t is None else [n for n in _git(["ls-tree", "-r", "--name-only", t], self.repo).decode().splitlines() if n.startswith(under)]

    def read(self, files: list[str], tip: str | None = None) -> dict[str, bytes]:
        t = (tip or self.tip()) if files else None
        if files and t is None:
            raise FileNotFoundError(f"no branch {self.branch} yet")
        return {n: _git(["show", f"{t}:{n}"], self.repo) for n in files}

    def add(self, files: dict[str, bytes], message: str, tries: int = 4, sleep=time.sleep) -> str | None:
        """One ordinary commit on top of the branch, pushed. A file already there with the same bytes is skipped; with others, Exists."""
        for k in range(tries):
            parent = self.tip()
            with tempfile.TemporaryDirectory() as td:
                env, have = {"GIT_INDEX_FILE": str(Path(td) / "index")}, {}
                if parent:
                    _git(["read-tree", parent], self.repo, env)
                    have = {line.split("\t", 1)[1]: line.split()[2] for line in _git(["ls-tree", "-r", parent], self.repo).decode().splitlines()}
                new = 0
                for name, data in sorted(files.items()):
                    sha = _git(["hash-object", "-w", "--stdin"], self.repo, env, data).decode().strip()
                    if name in have:
                        if have[name] != sha:
                            raise Exists(f"{name} is already saved and is never changed")
                        continue
                    _git(["update-index", "--add", "--cacheinfo", f"100644,{sha},{name}"], self.repo, env)
                    new += 1
                if not new:
                    return parent
                tree = _git(["write-tree", "--missing-ok"], self.repo, env).decode().strip()
                commit = _git(["commit-tree", tree, *(["-p", parent] if parent else []), "-m", message], self.repo, env).decode().strip()
            try:
                _git(["push", self.remote, f"{commit}:refs/heads/{self.branch}"], self.repo)
                return commit
            except RuntimeError:
                if k == tries - 1:
                    raise
                sleep(2 ** (k + 1))
        raise AssertionError
