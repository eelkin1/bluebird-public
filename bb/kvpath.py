"""The K-ville path manifest (step 2 L1, the lock as option (b); next-phase addendum change 1; equal-weight
addendum section 3).

- `protected`: what the agents may do (`.claude/`, `CLAUDE.md`, `ops/hooks/`, `ops/policy/`) and
  `config/budget.yaml`;
- `tier1`: K-ville's own files: the grace models (night 1 and nights 2-7, WeatherNext terms included) and the
  fitted files they read, `config/kville.yaml`, the K-ville card, push, tab and ladder code, the afternoon,
  ladder and night-desk run steps, the replay check and its pin, and the night desk's frozen seat snapshot.

The list is generated, not written by hand (equal-weight addendum section 3):

    python -m bb.kvpath write      # regenerate ops/policy/kville_path.txt (runs the replay once, ~1 min)
    python -m bb.kvpath check      # exit 1 if the static part of the committed list is out of date
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import re
import sys
from pathlib import Path
from typing import Iterator

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "ops" / "policy" / "kville_path.txt"

# Where the K-ville path starts: the 4:22 pm run, the evening ladder, the night check, the night desk, the
# K-ville pushes and the hourly card refresh.
ENTRIES = ("dispatch", "gracerun", "grace", "gracecard", "kvtext", "kvicesnow", "ladder", "laddernext", "refresh",
           "initcheck", "nightcheck", "nightdesk", "kvpushreplay", "kvreplay")

RUN_STEPS = ("ops/run-steps/dispatch-afternoon.md", "ops/run-steps/dispatch-ladder.md",
             "ops/run-steps/kville-night-desk.md", "ops/run-steps/taps.md")
_SHARED_EXTRA = ("bb/desk.py", "bb/desknext.py", "bb/assemble.py", "bb/baseline.py", "bb/challenge.py",
                 "bb/timing.py", "bb/yrlive.py", "bb/validity.py", "bb/snowstart.py", "bb/fullpull.py", "bb/nbmwin.py",
                 "config/yearround.yaml",
                 "ops/run-steps/desk-briefing.md", "ops/run-steps/taps.md", "app/src/js/55-settings.js")

# What the agents may do, and the budget (next-phase addendum change 1).
PROTECTED = (".claude/", ".mcp.json", "CLAUDE.md", "ops/hooks/", "ops/policy/", "config/budget.yaml")

# The ownership rule. K-ville-named modules, the K-ville model family (`bt*`: the grace backtests whose
# functions the live number calls), and the call model.
_OWNED_MODULES = {"grace", "gracerun", "gracecard", "kvtext", "kvicesnow", "kvpushreplay", "kvreplay", "kvpath",
                  "ladder", "laddernext", "nightcheck", "nightdesk", "callmodel", "lockstate", "kvsidebyside", "kvsnapshot"}
_OWNED_CONFIG = {"config/kville.yaml", "config/ladder.yaml", "config/backtest.yaml"}
_OWNED_DATA = ("data/backtest/", "data/kville/")
# Records runs keep appending (readings, archives): data, not code or a model; never listed.
_RUNTIME_DATA = ("data/kville/readings/", "data/kville/readings_context/")
# Non-Python K-ville files no import trace can reach.
_OWNED_EXTRA = ("app/src/js/50-kville.js", "ops/run-steps/dispatch-afternoon.md", "ops/run-steps/dispatch-ladder.md",
                "ops/run-steps/kville-night-desk.md", "bb/tests/test_kvreplay.py", "bb/tests/fixtures/kvreplay/",
                "bb/tests/test_kvpath.py", "knowledge/kville-v1/", "bb/kvsnapshot.py")


def owned_module(name: str) -> bool:
    return name in _OWNED_MODULES or name.startswith("bt")


def owned_file(rel: str) -> bool:
    return rel in _OWNED_CONFIG or rel.startswith(_OWNED_DATA)


# ---- 1. the static import trace -----------------------------------------------------------------

def _imports(name: str) -> set[str]:
    path = REPO / "bb" / f"{name}.py"
    if not path.exists():
        return set()
    out: set[str] = set()
    for n in ast.walk(ast.parse(path.read_text())):
        if isinstance(n, ast.ImportFrom) and n.module:
            if n.module == "bb":
                out |= {a.name for a in n.names}
            elif n.module.startswith("bb."):
                out.add(n.module.split(".")[1])
        elif isinstance(n, ast.Import):
            out |= {a.name.split(".")[1] for a in n.names if a.name.startswith("bb.")}
    return {m for m in out if (REPO / "bb" / f"{m}.py").exists()}


def run_step_modules() -> set[str]:
    out = set()
    for rel in RUN_STEPS:
        for m in re.findall(r"python -m bb\.([a-z_0-9]+)", (REPO / rel).read_text()):
            if (REPO / "bb" / f"{m}.py").exists():
                out.add(m)
    return out


def trace(entries: tuple[str, ...] | None = None) -> set[str]:
    seen: set[str] = set()
    todo = list(entries if entries is not None else ENTRIES + tuple(sorted(run_step_modules())))
    while todo:
        m = todo.pop()
        if m not in seen:
            seen.add(m)
            todo.extend(_imports(m))
    return seen


def _config_names(modules: set[str]) -> set[str]:
    """`config.load("name")` calls in the traced modules: the config files the path reads."""
    out = set()
    for m in modules:
        for n in ast.walk(ast.parse((REPO / "bb" / f"{m}.py").read_text())):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "load"
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "config" and n.args
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                for ext in (".yaml", ".json"):
                    if (REPO / "config" / f"{n.args[0].value}{ext}").exists():
                        out.add(f"config/{n.args[0].value}{ext}")
    return out


# ---- 2. what the replay opened ------------------------------------------------------------------

_SEEN: set[str] | None = None
_HOOKED = False


def _hook(event: str, args) -> None:
    if _SEEN is None or event != "open" or not args or not isinstance(args[0], (str, Path)):
        return
    mode = args[1] if len(args) > 1 and isinstance(args[1], str) else "r"
    if any(c in mode for c in "wax+"):
        return
    try:
        rel = Path(args[0]).resolve().relative_to(REPO).as_posix()
    except (ValueError, OSError):
        return
    if rel.startswith(("config/", "data/")):
        _SEEN.add(rel)


@contextlib.contextmanager
def opened() -> Iterator[set[str]]:
    """Record the repo files under config/ and data/ read inside this block."""
    global _SEEN, _HOOKED
    if not _HOOKED:
        sys.addaudithook(_hook)
        _HOOKED = True
    _SEEN = set()
    got = _SEEN
    try:
        yield got
    finally:
        _SEEN = None


# ---- the manifest -------------------------------------------------------------------------------

def build(read: set[str] | None = None) -> dict[str, list[str]]:
    mods = trace()
    read = {f for f in (read or ()) if not f.startswith(_RUNTIME_DATA)}
    # shared data is listed by folder (its files are dated records); K-ville's fitted files one by one
    read = {f if owned_file(f) or f.startswith("config/") else f.rsplit("/", 1)[0] + "/" for f in read}
    files = {f"bb/{m}.py" for m in mods} | _config_names(mods) | read
    files.discard("config/budget.yaml")
    tier1 = sorted({f for f in files if owned_file(f) or (f.startswith("bb/") and owned_module(Path(f).stem))}
                   | set(_OWNED_EXTRA))
    tier2 = sorted((files | set(_SHARED_EXTRA)) - set(tier1))
    return {"protected": list(PROTECTED), "tier1": tier1, "tier2": tier2}


def render(m: dict[str, list[str]]) -> str:
    head = ("# K-ville path manifest. GENERATED by `python -m bb.kvpath write`; do not edit by hand.\n"
            "# protected + tier1: the lock check (bb.lockstate) enforces on these; Owner's merge approves a change.\n"
            "# tier2: shared code the K-ville path uses; merges daily after an independent review and the\n"
            "# K-ville replay check. A path ending in / covers everything under it.\n")
    lines = [f"{k} {p}" for k in ("protected", "tier1", "tier2") for p in m[k]]
    return head + "\n".join(lines) + "\n"


def parse(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"protected": [], "tier1": [], "tier2": []}
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            kind, _, path = line.partition(" ")
            out.setdefault(kind, []).append(path.strip())
    return out


def load() -> dict[str, list[str]]:
    return parse(MANIFEST.read_text())


def enforced() -> list[str]:
    m = load()
    return m["protected"] + m["tier1"]


def covers(paths: list[str], rel: str) -> bool:
    return any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in paths)


def stale(m: dict[str, list[str]] | None = None) -> list[str]:
    """What the committed list misses from today's static trace (code and config only, no replay)."""
    m = m or load()
    listed = m["protected"] + m["tier1"] + m["tier2"]
    fresh = build()
    out = [f"missing {k} {p}" for k in ("tier1", "tier2") for p in fresh[k] if not covers(listed, p)]
    out += [f"should be tier1: {p}" for p in fresh["tier1"] if p in m["tier2"]]
    out += [f"listed but gone: {p}" for p in m["tier1"] + m["tier2"] if not (REPO / p).exists()]
    return out


def write() -> dict[str, list[str]]:
    from bb import kvreplay
    with opened() as got:
        kvreplay.capture()
    m = build(got)
    MANIFEST.write_text(render(m))
    return m


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.kvpath", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["write", "check"])
    a = ap.parse_args(argv)
    if a.cmd == "write":
        m = write()
        print(f"wrote {MANIFEST.relative_to(REPO)}: {len(m['tier1'])} tier1, {len(m['tier2'])} tier2")
        return 0
    problems = stale()
    print("\n".join(problems) or "kville_path.txt is up to date")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
