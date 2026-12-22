"""Rule B10 (ladder-lessons addendum): rehearsals and replays never touch the repository.

`guarded(fn, repo)` runs `fn` and lists every path whose git status changed while it ran, so a
rehearsal that writes into the real repo is caught where it runs (the daily smoke check files it as
a failed result; level 5.1 drill "rehearsal-writes-repo")."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable


def snapshot(repo: Path) -> dict[str, str]:
    p = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo,
                       capture_output=True, text=True)
    out = {}
    for ln in p.stdout.splitlines():
        if len(ln) > 3:
            path = ln[3:].split(" -> ")[-1].strip('"')
            fp = repo / path
            try:
                out[path] = ln[:2] + str(fp.stat().st_mtime_ns if fp.exists() else "gone")
            except OSError:
                out[path] = ln[:2]
    return out


def changed(before: dict[str, str], after: dict[str, str], allow: tuple[str, ...] = ()) -> list[str]:
    paths = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
    return sorted(p for p in paths if not any(p.startswith(a) for a in allow))


def guarded(fn: Callable, repo: Path, allow: tuple[str, ...] = ()):
    """(fn's result, paths fn wrote into the repo outside `allow`)."""
    before = snapshot(repo)
    res = fn()
    return res, changed(before, snapshot(repo), allow)
