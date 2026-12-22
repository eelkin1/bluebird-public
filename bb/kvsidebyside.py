"""The live side-by-side for shared fetcher changes (step 2 L1; equal-weight addendum section 3).

Recorded inputs can't show a change in how live data is parsed, so a change to a shared fetcher (tier 2 code on
the K-ville path that reads live data: `ens`, `nbm`, `grib`, `wn3fetch`, `obs`, `nwsapi` and the rest) also gets
two live checks before it merges: the pending commit computes K-ville's numbers in shadow, at the same moment as
main, on two afternoon runs, and every night's number must match.

    python -m bb.kvsidebyside run REF [--run RUN]   # one side-by-side now (network; ~5-10 minutes)
    python -m bb.kvsidebyside status REF            # "passed" after matches on two different days
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

LOG = Path("ops/runs/sidebyside")
RUNNER: Callable[[Path, Path, Path], dict] | None = None   # tests: fn(base_dir, ref_dir, scratch) -> {"base", "ref"}
IGNORE = ("issued_utc",)


ALLOWED = re.compile(r"^claude/[A-Za-z0-9._/-]+$")
STRIP_ENV = re.compile(r"(TOKEN|SECRET|KEY|PASSWORD|CREDENTIAL|GH_|GITHUB|ANTHROPIC|CLAUDE|PUSH|NTFY|WN3_SA|GOOGLE)",
                       re.I)


def pending() -> list[str]:
    try:
        refs = list(config.load("sidebyside").get("pending") or [])
    except FileNotFoundError:
        return []
    return [r for r in refs if isinstance(r, str) and ALLOWED.match(r) and ".." not in r]


def branch_env(env: dict | None = None) -> dict:
    import os
    env = dict(os.environ if env is None else env)
    return {k: v for k, v in env.items() if not STRIP_ENV.search(k)}


def _safe(ref: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", ref)[:80]


def _strip(x):
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if k not in IGNORE}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


def _cycles(rec: dict) -> list:
    """The model runs a copy read (from its card batch's `model_runs`, kept as `_runs`)."""
    return sorted(json.dumps(r, sort_keys=True) for r in rec.get("_runs", []))


def compare(base: dict, ref: dict) -> dict:
    from bb import kvreplay
    diffs: list[str] = []
    kvreplay._walk(_strip(base.get("nights", [])), _strip(ref.get("nights", [])), "nights", diffs, 40)
    if not diffs:
        verdict = "match"
    elif _cycles(base) != _cycles(ref):
        verdict = "inconclusive"     # a new model run landed between the two fetches
    else:
        verdict = "differs"
    return {"verdict": verdict, "diffs": diffs}


def _launch(cwd: Path, out: Path, own_env: bool, env: dict | None = None) -> subprocess.Popen:
    out.mkdir(parents=True, exist_ok=True)
    cmd = (["uv", "run", "--frozen", "python"] if own_env else [sys.executable]) + \
        ["-m", "bb.gracerun", "--slot", "sidebyside", "--batch", str(out / "cards_batch.json")]
    return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=open(out / "log.txt", "w"), stderr=subprocess.STDOUT)


def _live(base_dir: Path, ref_dir: Path, scratch: Path, own_env: bool = False,
          timeout_s: int = 900) -> dict:   # pragma: no cover - network
    a = _launch(base_dir, scratch / "base", False)
    b = _launch(ref_dir, scratch / "ref", own_env, env=branch_env())
    out = {}
    for name, p in (("base", a), ("ref", b)):
        try:
            p.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            p.kill()
        f, b = scratch / name / "grace.json", scratch / name / "cards_batch.json"
        if not f.is_file():
            out[name] = {"error": (scratch / name / "log.txt").read_text()[-400:]}
            continue
        out[name] = json.loads(f.read_text())
        writes = json.loads(b.read_text()).get("writes", []) if b.is_file() else []
        out[name]["_runs"] = list({json.dumps(r, sort_keys=True): r for w in writes
                                   for r in w.get("data", {}).get("model_runs", [])}.values())
    return out


def run(ref: str, run_id: str, root: Path | None = None) -> dict:
    root = root or config.ROOT
    if not ALLOWED.match(ref) or ".." in ref:
        raise ValueError(f"side-by-side runs only this repository's claude/ branches, not {ref!r}")
    git = lambda *a: subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, timeout=120)
    rec = {"ref": ref, "run": run_id, "made_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "base": git("rev-parse", "HEAD").stdout.strip()}
    scratch = Path(tempfile.mkdtemp(prefix="sbs-"))
    wt = scratch / "worktree"
    try:
        f = git("fetch", "--quiet", "origin", ref)
        if f.returncode:
            raise RuntimeError(f"fetch {ref}: {f.stderr.strip()[-200:]}")
        rec["commit"] = git("rev-parse", "FETCH_HEAD").stdout.strip()
        w = git("worktree", "add", "--detach", str(wt), rec["commit"])
        if w.returncode:
            raise RuntimeError(f"worktree: {w.stderr.strip()[-200:]}")
        lock_changed = bool(git("diff", "--name-only", "HEAD", rec["commit"], "--", "uv.lock").stdout.strip())
        got = (RUNNER or (lambda b, r, s: _live(b, r, s, own_env=lock_changed)))(root, wt, scratch)
        if "error" in got["base"] or "error" in got["ref"]:
            rec.update(verdict="error", diffs=[f"{k}: {got[k]['error']}" for k in ("base", "ref") if "error" in got[k]])
        else:
            rec.update(compare(got["base"], got["ref"]))
    except Exception as e:  # noqa: BLE001 - a side-by-side never stops the afternoon run
        rec.update(verdict="error", diffs=[f"{type(e).__name__}: {str(e)[:200]}"])
    finally:
        git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(scratch, ignore_errors=True)
    path = root / LOG / f"{run_id}-{_safe(ref)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=1) + "\n")
    rec["path"] = str(path.relative_to(root))
    return rec


def status(ref: str, root: Path | None = None) -> dict:
    root = root or config.ROOT
    recs = [json.loads(p.read_text()) for p in sorted((root / LOG).glob(f"*-{_safe(ref)}.json"))]
    days = sorted({r["made_utc"][:10] for r in recs if r.get("verdict") == "match"})
    bad = [r for r in recs if r.get("verdict") == "differs"]
    state = "failed" if bad else ("passed" if len(days) >= 2 else "waiting")
    return {"ref": ref, "state": state, "match_days": days, "differs": [r["run"] for r in bad],
            "records": len(recs)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvsidebyside")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("ref")
    r.add_argument("--run", default=datetime.now(timezone.utc).strftime("s%Y%m%dT%H%M%SZ"))
    s = sub.add_parser("status")
    s.add_argument("ref")
    a = ap.parse_args(argv)
    out = run(a.ref, a.run) if a.cmd == "run" else status(a.ref)
    print(json.dumps(out))
    return 0 if out.get("verdict", out.get("state")) in ("match", "passed", "waiting", "inconclusive") else 1


if __name__ == "__main__":
    sys.exit(main())
