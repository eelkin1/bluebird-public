"""What is compared, per case: every record the run wrote (ledger lines, alert records, card batches,
the grace output, app state) and every push message, in a stable form. The wall clock is frozen to
the case's recorded clock while it runs, so stamps like `written_utc` are part of the comparison
instead of noise. Floats are compared to 9 decimal places.

    python -m bb.kvreplay check            # compare with the pin; exit 1 on any difference
    python -m bb.kvreplay tab              # the K-ville tab render check alone
    python -m bb.kvreplay pin              # re-pin both (at the lock, or after an approved K-ville change)
    python -m bb.kvreplay diff CASE        # print one case's differences in full"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import importlib
import json
import pkgutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterator

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO = Path(__file__).resolve().parents[1]
PIN = REPO / "bb" / "tests" / "fixtures" / "kvreplay" / "pinned.json"
KEEP = ("ledger/", "alerts/", "out/")       # what a run wrote: numbers, cards, pushes
SKIP = ("out/taps/",)                        # recorded inputs, not outputs
DECIMALS = 9


# ---- the frozen wall clock ---------------------------------------------------------------------

def _frozen_class(at: _dt.datetime):
    class Frozen(_dt.datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: D401 - same signature as datetime.now
            t = at if tz is None else at.astimezone(tz)
            return _dt.datetime(t.year, t.month, t.day, t.hour, t.minute, t.second, t.microsecond, t.tzinfo)

        @classmethod
        def utcnow(cls):
            return _dt.datetime(at.year, at.month, at.day, at.hour, at.minute, at.second)
    return Frozen


def _all_bb_modules() -> list:
    import bb
    for m in pkgutil.iter_modules(bb.__path__):
        if m.name not in ("__main__",) and not m.name.startswith("test"):
            importlib.import_module(f"bb.{m.name}")
    return [mod for name, mod in sys.modules.items() if name.startswith("bb.") and mod is not None]


@contextlib.contextmanager
def frozen_clock(at: _dt.datetime) -> Iterator[None]:
    """Every `bb` module's `datetime.now()` returns `at` (modules use `from datetime import datetime`;
    a module-level name is swapped, so a function-level import is not covered: none on the K-ville path)."""
    frozen = _frozen_class(at)
    swapped = []
    for mod in _all_bb_modules():
        if getattr(mod, "datetime", None) is _dt.datetime:
            swapped.append(mod)
            mod.datetime = frozen
    try:
        yield
    finally:
        for mod in swapped:
            mod.datetime = _dt.datetime


# ---- a stable form -----------------------------------------------------------------------------

def _round(x):
    if isinstance(x, float):
        return round(x, DECIMALS)
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_round(v) for v in x]
    return x


def stable(text: str, name: str):
    """A file's content as comparable data: JSON parsed and rounded, JSONL line by line, else text."""
    if name.endswith(".json"):
        try:
            return _round(json.loads(text))
        except ValueError:
            return text
    if name.endswith(".jsonl"):
        out = []
        for line in text.splitlines():
            if line.strip():
                try:
                    out.append(_round(json.loads(line)))
                except ValueError:
                    out.append(line)
        return out
    return text


def read_root(root: Path) -> dict:
    files = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if not rel.startswith(KEEP) or rel.startswith(SKIP):
            continue
        if any(q.is_symlink() for q in [p, *p.parents] if q != root and root in q.parents):
            continue
        if p.is_file():
            files[rel] = stable(p.read_text(), rel)
    return files


# ---- the cases ---------------------------------------------------------------------------------

def _ladder_cases() -> list[tuple[str, Callable[[], dict], _dt.datetime]]:
    from bb import rehearse_ladder as rl
    at = _dt.datetime(2026, 1, 23, 21, 22, 40, tzinfo=_dt.timezone.utc)
    return [(f"ladder/{sc.id}", (lambda sc=sc: rl.run_one(sc)), at) for sc in rl.SCENARIOS]


def _afternoon_cases() -> list[tuple[str, Callable[[], dict], _dt.datetime]]:
    from bb import rehearse_afternoon as ra
    return [(f"afternoon/{sc.id}", (lambda sc=sc: ra.run_one(sc)), sc.now) for sc in ra.SCENARIOS]


def _recorded_cases() -> list[tuple[str, Callable[[], dict], _dt.datetime]]:
    """F1 segment 2: recorded afternoon runs on the shipped path (WeatherNext and ECMWF in), and the four
    fallback cases. The rehearsal sets above run without WeatherNext, so only these guard the shipped
    models S (night 1) and C (nights 2-7). Expected pushes here are what the pinned code did (pinned
    observations, JC-S1-2), not separately judged rules."""
    import dataclasses as dc
    from datetime import date
    from bb import rehearse_afternoon as ra, rehearse_ladder as rl
    shift = next(sc for sc in ra.SCENARIOS if sc.id == "shift-night")
    golden = next(sc for sc in rl.SCENARIOS if sc.id == "golden-night")
    pm = [("recorded/afternoon-2026-01-23", dc.replace(shift, id="rec-20260123", inputs="recorded")),
          ("recorded/afternoon-2026-01-24", dc.replace(shift, id="rec-20260124", inputs="recorded",
                                                       day=date(2026, 1, 24))),
          ("recorded/afternoon-2025-01-19", dc.replace(shift, id="rec-20250119", inputs="recorded",
                                                       day=date(2025, 1, 19))),
          ("fallback/weathernext-absent", dc.replace(shift, id="no-wn3", inputs="recorded", drop=("wn3",))),
          ("fallback/ecmwf-absent", dc.replace(shift, id="no-ecmwf", inputs="recorded", drop=("ecmwf",))),
          ("fallback/winter-precip-2026-02-04", dc.replace(shift, id="ice-20260204", inputs="recorded",
                                                          day=date(2026, 2, 4)))]
    ladder = [("recorded/ladder-2026-01-23-18z", dc.replace(golden, id="wn3-18z", wn3=("12z", "18z"), checks=[])),
              ("fallback/18z-late", dc.replace(golden, id="18z-late", wn3=("12z",), checks=[])),
              ("fallback/ladder-ecmwf-absent", dc.replace(golden, id="ladder-no-ecmwf", wn3=("12z", "18z"),
                                                          drop=("ecmwf",), expect=[("2134", "soon")], checks=[]))]
    at = _dt.datetime(2026, 1, 23, 21, 22, 40, tzinfo=_dt.timezone.utc)
    return ([(cid, (lambda sc=sc: ra.run_one(sc)), sc.now) for cid, sc in pm]
            + [(cid, (lambda sc=sc: rl.run_one(sc)), at) for cid, sc in ladder])


def cases() -> list[tuple[str, Callable[[], dict], _dt.datetime]]:
    return _ladder_cases() + _afternoon_cases() + _recorded_cases()


@contextlib.contextmanager
def _capturing(store: dict, pushes: list) -> Iterator[None]:
    """Hook both rehearsal modules: each scratch root is read before removal, each push message kept."""
    from bb import rehearse_afternoon as ra, rehearse_ladder as rl
    saved = (rl.CAPTURE, ra.CAPTURE, rl._hook, ra._hook_check)

    def cap(sid, root):
        store["files"] = read_root(root)

    def ladder_hook(root, message, local_date, real=saved[2]):
        pushes.append(message)
        return real(root, message, local_date)

    def pm_hook(root, message, *args, real=saved[3]):
        pushes.append(message)
        return real(root, message, *args)

    rl.CAPTURE = ra.CAPTURE = cap
    rl._hook, ra._hook_check = ladder_hook, pm_hook
    try:
        yield
    finally:
        rl.CAPTURE, ra.CAPTURE, rl._hook, ra._hook_check = saved


def capture(only: list[str] | None = None) -> dict:
    """Run every case on today's code; return {case: {"pass", "problems", "pushes", "files"}}."""
    out = {}
    for cid, run, at in cases():
        if only and cid not in only:
            continue
        store: dict = {}
        pushes: list[str] = []
        with _capturing(store, pushes), frozen_clock(at):
            res = run()
        out[cid] = {"pass": res["pass"], "problems": res["problems"], "pushes": pushes,
                    "files": store.get("files", {})}
    return out


# ---- the K-ville tab render check ----------------------------------------------------------------

TAB_PIN = PIN.parent / "kville_tab.json"
TAB_SCRIPT = REPO / "app" / "tests" / "kville_tab.js"
# (render id, the replay cases whose card writes make up the card set, the page's clock)
TAB_CASES = [
    ("evening-2026-01-23", ["recorded/afternoon-2026-01-23", "recorded/ladder-2026-01-23-18z"], "2026-01-24T06:40:00Z"),
    ("afternoon-2026-01-24", ["recorded/afternoon-2026-01-24"], "2026-01-24T22:00:00Z"),
    ("winter-precip-2026-02-04", ["fallback/winter-precip-2026-02-04"], "2026-02-04T22:00:00Z"),
    ("weathernext-absent", ["fallback/weathernext-absent"], "2026-01-23T22:00:00Z"),
    ("run-failed", ["afternoon/grace-down"], "2026-01-23T22:00:00Z"),
]


def tab_cards(pinned_cases: dict, ids: list[str]) -> list[dict]:
    """Every card the given replay cases wrote, later writes winning (the database's view after them)."""
    by_id: dict[str, dict] = {}
    for cid in ids:
        files = pinned_cases[cid]["files"]
        for name in sorted(files):
            doc = files[name]
            if name.startswith("out/") and isinstance(doc, dict) and isinstance(doc.get("writes"), list):
                for w in doc["writes"]:
                    if w.get("collection") == "cards" and w.get("op") == "set":
                        by_id[w["data"]["card_id"]] = w["data"]
    return [by_id[k] for k in sorted(by_id)]


def tab_taps(now: str) -> list[dict]:
    """A night-shift tap for the evening drawn (the K-ville tab shows shift state from taps)."""
    from datetime import datetime, timedelta
    t = datetime.fromisoformat(now.replace("Z", "+00:00")) - timedelta(hours=12)
    day = (t - timedelta(hours=5)).date().isoformat()
    return [{"tap_id": f"shift-{day.replace('-', '')}120000-kv01", "kind": "shift", "value": True,
             "tapped_utc": f"{day}T12:00:00Z", "day": day, "shift": "night"}]


def render_tab(pinned_cases: dict | None = None) -> dict:
    """Run the page on each tab case's cards (node + the pre-installed Chromium); {render id: {view: {...}}}."""
    import shutil
    import tempfile
    pinned_cases = pinned_cases if pinned_cases is not None else load_pin()["cases"]
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("node is not installed")
    cases_doc = [{"id": rid, "now": now, "cards": tab_cards(pinned_cases, ids), "taps": tab_taps(now)}
                 for rid, ids, now in TAB_CASES]
    with tempfile.TemporaryDirectory(prefix="bb-kvtab-") as d:
        f = Path(d) / "cases.json"
        f.write_text(json.dumps(cases_doc))
        r = subprocess.run([node, str(TAB_SCRIPT), str(f)], capture_output=True, text=True, timeout=600,
                           cwd=REPO / "app")
    if r.returncode != 0:
        raise RuntimeError(f"kville_tab.js failed: {r.stderr[-800:]}")
    return json.loads(r.stdout)


def load_tab_pin() -> dict:
    return json.loads(TAB_PIN.read_text())


def pin_tab(note: str = "") -> dict:
    doc = {"pinned_at": _head(), "note": note, "renders": render_tab()}
    TAB_PIN.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc


# ---- compare -----------------------------------------------------------------------------------

def _walk(a, b, path: str, out: list[str], limit: int) -> None:
    if len(out) >= limit:
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}.{k}: new {json.dumps(b[k])[:120]}")
            elif k not in b:
                out.append(f"{path}.{k}: gone (was {json.dumps(a[k])[:120]})")
            else:
                _walk(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        for i, (x, y) in enumerate(zip(a, b)):
            if len(a) != len(b) and x != y:      # an item came or went: name the first place they part
                out.append(f"{path}: {len(a)} items -> {len(b)}; first difference at [{i}]: "
                           f"{json.dumps(x)[:120]} -> {json.dumps(y)[:120]}")
                return
            _walk(x, y, f"{path}[{i}]", out, limit)
        if len(a) != len(b):
            out.append(f"{path}: {len(a)} items -> {len(b)} (extra at the end)")
    elif a != b:
        out.append(f"{path}: {json.dumps(a)[:120]} -> {json.dumps(b)[:120]}")


def compare(pinned: dict, now: dict, limit: int = 40) -> dict[str, list[str]]:
    """Per case, the differences between the pin and today's run (empty dict: identical)."""
    diffs: dict[str, list[str]] = {}
    for cid in sorted(set(pinned) | set(now)):
        out: list[str] = []
        if cid not in now:
            out.append("case missing from today's run")
        elif cid not in pinned:
            out.append("case not in the pin (re-pin to add it)")
        else:
            _walk(pinned[cid], now[cid], "", out, limit)
        if out:
            diffs[cid] = out
    return diffs


def load_pin() -> dict:
    return json.loads(PIN.read_text())


def _head() -> str:
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True,
                              text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no", "--", "bb", "config"],
                               cwd=REPO, capture_output=True, text=True).stdout.strip()
        return head + ("+changes" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"



APPSTATE_PIN = PIN.parent / "appstate.json"
APPSTATE_TAPS = ("page_control_taps.json", "page_grace_taps.json", "page_survey_taps.json")
APPSTATE_CLOCKS = ("2026-12-21T05:00:00Z", "2026-12-22T06:00:00Z")   # pause still on; pause lapsed


def appstate_capture() -> dict:
    """bb.appstate on recorded tap listings (and a recorded Sheet that a later strip tap overrides), at two
    clocks: the shift nights, pause, tenting and grace-called state the ladder and alerts read."""
    from bb import appstate, cards
    fx = REPO / "bb" / "tests" / "fixtures"
    taps = [t for f in APPSTATE_TAPS for t in json.loads((fx / f).read_text())]
    valid, rejected = cards.sort_taps(taps)
    sheet = {"2026-12-20": "off", "2026-12-23": "night"}
    times = {"2026-12-20": "2026-12-21T04:00:00Z", "2026-12-23": "2026-12-21T04:00:00Z"}
    out = {"rejected": [r["reason"] for r in rejected]}
    for at in APPSTATE_CLOCKS:
        now = _dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
        out[at] = appstate.state(valid, now=now, sheet=sheet, sheet_times=times)
    return json.loads(json.dumps(out, sort_keys=True))


def pin_appstate() -> dict:
    doc = appstate_capture()
    APPSTATE_PIN.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc


def pin(note: str = "") -> dict:
    pin_appstate()
    now = capture()
    bad = [c for c, r in now.items() if not r["pass"]]
    if bad:
        raise SystemExit(f"not pinned: rehearsal cases fail on this code: {bad}")
    doc = {"pinned_at": _head(), "pinned_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "note": note, "cases": now}
    PIN.parent.mkdir(parents=True, exist_ok=True)
    PIN.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvreplay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    p = sub.add_parser("pin")
    p.add_argument("--note", default="")
    sub.add_parser("tab")
    d = sub.add_parser("diff")
    d.add_argument("case")
    a = ap.parse_args(argv)
    if a.cmd == "pin":
        doc = pin(a.note)
        print(f"pinned {len(doc['cases'])} cases at {doc['pinned_at']} -> {PIN.relative_to(REPO)}")
        tab = pin_tab(a.note)
        print(f"pinned the K-ville tab: {len(tab['renders'])} card sets x {len(next(iter(tab['renders'].values())))} "
              f"views -> {TAB_PIN.relative_to(REPO)}")
        return 0
    if a.cmd == "tab":
        diffs = compare(load_tab_pin()["renders"], render_tab(), limit=20)
        for rid, lines in diffs.items():
            print(f"DIFF  {rid}")
            for line in lines:
                print(f"      {line}")
        print(f"K-ville tab: {len(TAB_CASES) - len(diffs)}/{len(TAB_CASES)} card sets draw as pinned")
        return 1 if diffs else 0
    pinned = load_pin()
    only = [a.case] if a.cmd == "diff" else None
    now = capture(only)
    diffs = compare({k: v for k, v in pinned["cases"].items() if not only or k in only}, now,
                    limit=10_000 if a.cmd == "diff" else 5)
    for cid in sorted(now):
        print(f"{'SAME' if cid not in diffs else 'DIFF'}  {cid}")
        for line in diffs.get(cid, []):
            print(f"      {line}")
    print(f"{len(now) - len(diffs)}/{len(now)} cases match the pin taken at {pinned['pinned_at']}")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
