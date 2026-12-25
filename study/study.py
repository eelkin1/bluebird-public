# /// script
# requires-python = "==3.13.*"
# dependencies = ["numpy==2.5.5", "pint==0.26.2", "pyyaml==6.0.4", "tzdata==2026.6"]
# [tool.uv]
# no-build = true
# ///
"""The study, one command per step. Run from the repository's main folder:   uv run --frozen study/study.py STEP
    check                      is everything ready? (asks each model one tiny question)
    forecast                   ask the forecasters. --pages N asks about N pages only; --at-once N asks about N pages at a time
    status                     how far along it is
    lock                       freeze every answer; no forecast can be added after this
    outcomes                   fetch what really happened (only after the lock)
    results                    the main answers and every table
    pack                       one file with everything, to send back"""
import argparse
import hashlib
import importlib.metadata
import json
import lzma
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile

import ask
import memorycheck
import outcomes
from lib import CFG, DATA, HERE, ROOT, get, read, write
from places import PLACES

PACK = HERE / "pages.tar.xz"


def unpack():
    """The sealed pages travel as one file; its fingerprint is in the repository."""
    if (DATA / "unpacked").exists():
        return
    want, got = (HERE / "pages.sha256").read_text().split()[0], hashlib.sha256(PACK.read_bytes()).hexdigest()
    if want != got:
        raise SystemExit("study/pages.tar.xz is not the file the study was designed with. Download the repository again.")
    DATA.mkdir(parents=True, exist_ok=True)
    with lzma.open(PACK) as z, tarfile.open(fileobj=z) as t:
        t.extractall(DATA, filter="data")
    (DATA / "unpacked").write_text(got)


def check(a) -> int:
    bad = []

    def say(ok, good, wrong=""):
        print(("  ok    " if ok else "  FIX   ") + (good if ok else wrong), flush=True)
        if not ok:
            bad.append(wrong)
    unpack()
    n = len(list((DATA / "pages").glob("*.md")))
    say(n and n == 2 * len(ask.stage_pages(1)), f"{len(ask.stage_pages(1))} sealed pages to ask about, each in two versions", "Some sealed pages are missing. Download the repository again.")
    say(sys.version_info[:2] == (3, 13), "Python 3.13", "Run it with uv, as written: uv run --frozen study/study.py check")
    free = shutil.disk_usage(DATA).free / 1e9
    say(free > 2, f"{free:.0f} GB of disk free", "Free up at least 2 GB of disk")
    try:
        v = subprocess.run([ask.claude(), "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
        say(True, f"Claude Code {v}")
    except ask.Halt as e:
        say(False, "", str(e))
        return 1
    for name, model in CFG["models"].items():
        out = ask.run("Answer with one JSON object and nothing else.", 'Reply {"p": 0.5}', model, "low", stream=True)
        init, res = next((x for x in out if x.get("subtype") == "init"), {}), next(x for x in reversed(out) if x.get("type") == "result")
        tools = [*init.get("tools", ["unknown"]), *[m.get("name") for m in init.get("mcp_servers", [])]]
        answered = not res.get("is_error") and isinstance(ask.read_json(str(res.get("result"))), dict)
        served = [m for m in res.get("modelUsage") or {}]
        say(answered and any(m.startswith(model) for m in served), f"{model} answers", f"{model} did not answer: {str(res.get('result'))[:200]} {served}")
        say(tools == [], f"{model} has no tools, so it can't look anything up", f"{model} could use {tools}. Do not go on; tell the owner.")
        say(init.get("apiKeySource", "none") == "none", "signed in with a Claude plan, not an API key", f"This would be charged to an API key ({init.get('apiKeySource')}). Sign in with the Claude plan instead.")
    for u in ("https://mesonet.agron.iastate.edu/", "https://data.rcc-acis.org/"):
        try:
            get(u, tries=2)
            say(True, f"can reach {u}")
        except Exception as e:  # noqa: BLE001 - said, not raised
            say(getattr(e, "code", 0) != 0, f"can reach {u}", f"can't reach {u}: {type(e).__name__}")
    print("\nReady." if not bad else f"\n{len(bad)} to fix before you start.")
    return bool(bad)


def forecast(a) -> int:
    unpack()
    if outcomes.LOCK.exists():
        raise SystemExit("The answers are locked. No more forecasts can be asked for.")
    try:
        memorycheck.run()
        left = ask.stage(1, a.at_once, a.pages)
    except ask.Halt as e:
        raise SystemExit(f"\nStopped: {e}\nNothing is lost. Fix that, then run the same command again.") from None
    except KeyboardInterrupt:
        raise SystemExit("\nStopped. Nothing is lost: run the same command to go on.") from None
    print("Every page is done." if not left else f"{left} pages are left. Run the same command to go on.")
    return 0


def status(a) -> int:
    unpack()
    P = ask.stage_pages(1)
    print(f"  {sum(not ask.todo(p, 1) for p in P)} of {len(P)} pages done")
    F = [f for f in (DATA / "answers").rglob("*.json")] if (DATA / "answers").exists() else []
    print(f"  {len(F)} answers; {sum('failed' in read(f) for f in F)} failed; " + ("locked" if outcomes.LOCK.exists() else "not locked yet"))
    return 0


def lock(a) -> int:
    unpack()
    P = ask.stage_pages(1)
    left = sum(bool(ask.todo(p, 1)) for p in P)
    if left == len(P):
        raise SystemExit("No page is finished yet, so there is nothing to lock. Run the forecast step first.")
    if left and not a.unfinished and not outcomes.LOCK.exists():
        raise SystemExit(f"{left} of {len(P)} pages are not finished, and after the lock none can be added. Go on with the forecast step, or, if you mean to stop here, run:  uv run --frozen study/study.py lock --unfinished")
    code = outcomes.lock()
    print(f"Locked {len(read(outcomes.LOCK)['files'])} files.\nThe lock code is {code}\nPut it in the report.")
    return 0


def fetch(a) -> int:
    bad = outcomes.fetch()
    memorycheck.score()
    print("Every airport's reports are here." if not bad else f"{bad} airports are left: run this again")
    return bool(bad)


def results(a) -> int:
    outcomes.check_lock()
    import grade
    if len(list((DATA / "airports").glob("*.csv"))) < len(PLACES):
        raise SystemExit("Run the outcomes step until every airport is there.")
    R = grade.rows()
    T = "# Results\n\n" + grade.tables(R)
    write(DATA / "results.md", T)
    write(DATA / "results.json", grade.main_results(R))
    write(DATA / "rows.jsonl", "\n".join(json.dumps(r) for r in R) + "\n")
    print(T.split("\n## Every step against the Blend at")[0] + f"\n\nEverything: {DATA / 'results.md'}")
    return 0


def pack(a) -> int:
    rep = DATA / "report.md"
    if not rep.exists():
        raise SystemExit("Write the report first: study/data/report.md, from study/REPORT.md")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    changed = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=ROOT).stdout.splitlines()
    write(DATA / "machine.json", {"commit": commit, "changed_files": changed, "system": platform.system(), "python": platform.python_version(), "numpy": importlib.metadata.version("numpy"),
                                  "claude_code": subprocess.run([ask.claude(), "--version"], capture_output=True, text=True).stdout.strip()})
    out = HERE / "data" / "study-results.zip" if DATA == HERE / "data" else DATA / "study-results.zip"
    keep = ["report.md", "results.md", "results.json", "rows.jsonl", "lock.json", "memory-score.json", "machine.json", "check.md"]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in [DATA / k for k in keep] + [f for d in ("answers", "memory") for f in sorted((DATA / d).rglob("*.json"))]:
            if f.exists() and f != out:
                z.write(f, f.relative_to(DATA).as_posix())
    print(f"Send back these two files:\n  {rep}\n  {out}  ({out.stat().st_size / 1e6:.0f} MB)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="step", required=True)
    for n, fn in (("check", check), ("status", status), ("outcomes", fetch), ("results", results), ("pack", pack)):
        sub.add_parser(n).set_defaults(fn=fn)
    k = sub.add_parser("lock")
    k.add_argument("--unfinished", action="store_true")
    k.set_defaults(fn=lock)
    f = sub.add_parser("forecast")
    f.add_argument("--pages", type=int)
    f.add_argument("--at-once", type=int, default=3)
    f.set_defaults(fn=forecast)
    a = ap.parse_args(argv)
    return int(a.fn(a) or 0)


if __name__ == "__main__":
    if os.name == "nt" and not sys.flags.utf8_mode:            # Windows reads files in an old alphabet unless it is told not to
        sys.exit(subprocess.run([sys.executable, *sys.argv], env=os.environ | {"PYTHONUTF8": "1"}).returncode)
    sys.exit(main())
