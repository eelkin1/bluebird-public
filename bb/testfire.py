"""`python -m bb.testfire`: builders start runtime tests themselves (step 1 F1 item 2; next-phase addendum change 7).

    python -m bb.testfire list                      # the fixed list
    python -m bb.testfire fire TEST [--note TEXT]   # builder: start one run; prints the session link
    python -m bb.testfire result [--test TEST]      # builder: newest results on origin/main
    python -m bb.testfire facts --run RUN           # runner (runtime-facts): record what the session loaded
    python -m bb.testfire done --fire F --test T --status ok|failed [--note TEXT]   # runner: closing record"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS = REPO / "ops" / "testfire" / "tests.yaml"
OUT = REPO / "ops" / "runs" / "testfire"
API_VERSION = "2026-10-21"
ID = re.compile(r"^[a-z0-9-]+$")
URL_SHAPE = re.compile(r"^https://api\.anthropic\.com/v1/claude_code/routines/trig_[A-Za-z0-9]+/fire$")


def load_tests() -> dict:
    import yaml
    return (yaml.safe_load(TESTS.read_text()) or {}).get("tests", {})


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- builder side ------------------------------------------------------------------------------

class FireError(RuntimeError):
    pass


def _post(url: str, token: str, body: dict, timeout: float = 30.0) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "anthropic-version": API_VERSION, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            doc = json.loads(e.read() or b"{}")
        except ValueError:
            doc = {}
        if e.code == 429:
            doc["retry_after"] = e.headers.get("Retry-After")
        return e.code, doc


def fire(test: str, note: str = "", env: dict | None = None, post=_post) -> dict:
    """Start one run of a listed test. Returns {session_id, session_url, test, fired_utc}."""
    env = os.environ if env is None else env
    if test not in load_tests():
        raise FireError(f"{test!r} is not in ops/testfire/tests.yaml")
    url, token = env.get("BB_TESTFIRE_URL", "").strip(), env.get("BB_TESTFIRE_TOKEN", "").strip()
    if not url or not token:
        raise FireError("BB_TESTFIRE_URL or BB_TESTFIRE_TOKEN is not set in this environment (Owner's setup step)")
    if not URL_SHAPE.match(url):
        raise FireError("BB_TESTFIRE_URL is not a routine fire URL (https://api.anthropic.com/v1/claude_code/"
                        "routines/trig_.../fire)")
    text = test + (" " + " ".join(note.split())[:200] if note else "")
    code, doc = post(url, token, {"text": text})
    if code != 200:
        err = (doc.get("error") or {})
        hint = {401: "the token doesn't match this routine (regenerated? retyped?)",
                400: "the routine may be paused, or the API version was refused",
                404: "the routine no longer exists",
                429: f"fire limit reached; retry after {doc.get('retry_after')} s"}.get(code, "")
        raise FireError(f"fire refused: HTTP {code} {err.get('type', '')} {hint}".strip())
    return {"test": test, "fired_utc": _now(), "session_id": doc.get("claude_code_session_id"),
            "session_url": doc.get("claude_code_session_url")}


def results(test: str | None = None, ref: str = "origin/main", fetch: bool = True) -> list[dict]:
    """The runner's closing records on `ref`, newest first."""
    if fetch:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=REPO, capture_output=True)
    ls = subprocess.run(["git", "ls-tree", "--name-only", f"{ref}:ops/runs/testfire"], cwd=REPO,
                        capture_output=True, text=True)
    out = []
    for name in sorted(ls.stdout.split(), reverse=True):
        if not name.endswith(".json") or name.startswith(("facts-", "usage-")):
            continue
        doc = json.loads(subprocess.run(["git", "show", f"{ref}:ops/runs/testfire/{name}"], cwd=REPO,
                                        capture_output=True, text=True).stdout or "{}")
        if test is None or doc.get("test") == test:
            out.append(doc)
    return out


# ---- runner side -------------------------------------------------------------------------------

def _probe(url: str, timeout: float = 8.0) -> str:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "bluebird-testfire"}),
                                    timeout=timeout) as r:
            return f"http {r.status}"
    except urllib.error.HTTPError as e:
        return f"http {e.code}"
    except Exception as e:  # noqa: BLE001 - the error kind is the fact
        return type(e).__name__


def facts(run: str, since_utc: str | None = None) -> dict:
    """What a routine-started session loaded. Settings: the `env` block of .claude/settings.json reaches the
    session; hooks: the SessionStart hook wrote this session's record under ops/runs/sessions."""
    import yaml  # noqa: F401 - proves the locked environment imports
    sessions = sorted((REPO / "ops" / "runs" / "sessions").glob("*.json"), key=lambda p: p.stat().st_mtime)
    newest = json.loads(sessions[-1].read_text()) if sessions else {}
    started = newest.get("ts", "")
    if since_utc is None:      # records cloned from earlier runs are older; this session's is minutes old
        from datetime import timedelta
        since_utc = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = bool(started) and started >= since_utc
    remote = subprocess.run(["git", "ls-remote", "origin", "HEAD"], cwd=REPO, capture_output=True, text=True)
    doc = {
        "run": run, "kind": "runtime_facts", "measured_utc": _now(),
        "settings_env_loaded": os.environ.get("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH") == "1",
        "session_start_hook": {"fresh_record": fresh, "role": newest.get("role"), "ts": started},
        "repo_reachable": remote.returncode == 0,
        "network": {"api.weather.gov": _probe("https://api.weather.gov/"),
                    "example.com (should be refused)": _probe("https://example.com/")},
        "python": sys.version.split()[0],
    }
    ok = doc["settings_env_loaded"] and fresh and doc["repo_reachable"]
    doc["verdict"] = "ok" if ok else "missing something"
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"facts-{run}.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc


PROBE_CARD = "ops/test/delete-probe"


def probe_batches(run: str, out_dir: Path, now: datetime | None = None) -> dict:
    """card-delete test: a harmless card no page view reads (`ops/test/delete-probe`, stale in 30 minutes), as a
    `set` batch and a `delete` batch for ArtifactData. The page reads no `ops/test/` cards. The document id is the
    card id with "~" for "/" (cards.doc_id), as every writer stores cards; ArtifactData refuses slashes."""
    from datetime import timedelta
    from bb import cards
    now = now or datetime.now(timezone.utc)
    card = cards.validate_card({
        "card_id": PROBE_CARD, "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(minutes=30)), "desk_version": "test",
        "writer": run, "model_runs": [], "payload": {"run": run, "what": "delete probe; safe to remove"}})
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {"set": out_dir / "probe_set.json", "delete": out_dir / "probe_delete.json"}
    paths["set"].write_text(json.dumps({"writer": run, "writes": [
        {"op": "set", "collection": "cards", "doc_id": cards.doc_id(PROBE_CARD), "data": card}]}, indent=1))
    paths["delete"].write_text(json.dumps({"writer": run, "writes": [
        {"op": "delete", "collection": "cards", "doc_id": cards.doc_id(PROBE_CARD)}]}, indent=1))
    return {k: str(v) for k, v in paths.items()}


def listed(listing_dir: Path, doc_id: str = PROBE_CARD) -> bool:
    """Whether an ArtifactData `list` saved into `listing_dir` holds `doc_id` (files are named by id or hold it)."""
    if not listing_dir.is_dir():
        return False
    for f in listing_dir.rglob("*"):
        if f.is_file() and any(x in f.name for x in (doc_id.replace("/", "_"), doc_id.replace("/", "~"))) or \
                f.is_file() and doc_id in f.read_text(errors="ignore"):
            return True
    return False


def answer_batch(run: str, out: Path, root: Path = REPO, now: datetime | None = None) -> dict:
    """request-cards test"""
    from bb import cards, requests
    now = now or datetime.now(timezone.utc)
    recs = [json.loads(p.read_text()) for p in sorted((root / "requests").glob("*/q-*.json"))]
    recs = [r for r in recs if r.get("status") == "done" and r.get("done_utc")]
    rec = max(recs, key=lambda r: r["done_utc"])
    out.unlink(missing_ok=True)
    cards.add_to_batch(out, requests._card(rec, run, now, None))
    return {"batch": str(out), "doc_id": cards.doc_id(f"replies/{rec['id']}/reply")}


USAGE_KEYS = ("five_hour", "seven_day", "utilization", "rate_limit", "weekly_limit", "usage_limit")


def usage_sources(home: Path | None = None, env: dict | None = None) -> dict:
    """usage-read test: where, if anywhere, a runtime session can see the account's usage figure. Looks for the
    rate-limit fields Claude Code keeps (key names only, never values) under ~/.claude, and for environment
    variable names that mention usage or limits (names only)."""
    home = home or Path.home() / ".claude"
    env = os.environ if env is None else env
    hits: dict[str, list[str]] = {}
    if home.is_dir():
        for f in home.rglob("*"):
            if not f.is_file() or f.stat().st_size > 50_000_000:
                continue
            try:
                text = f.read_text(errors="ignore")
            except OSError:
                continue
            found = [k for k in USAGE_KEYS if f'"{k}' in text]
            if found:
                hits[str(f.relative_to(home))] = found
    names = sorted(k for k in env if re.search(r"USAGE|RATE_?LIMIT|QUOTA", k))
    return {"files_with_usage_keys": hits, "env_names": names,
            "verdict": "a source exists" if hits or names else "no usage figure visible to code"}


def done(fire_id: str, test: str, status: str, note: str = "") -> Path:
    if not ID.match(test) or status not in ("ok", "failed"):
        raise SystemExit("bad test id or status")
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{fire_id}-{test}.json"
    p.write_text(json.dumps({"fire": fire_id, "test": test, "status": status, "note": note[:300],
                             "finished_utc": _now()}, indent=1, sort_keys=True) + "\n")
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.testfire")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    f = sub.add_parser("fire")
    f.add_argument("test")
    f.add_argument("--note", default="")
    r = sub.add_parser("result")
    r.add_argument("--test")
    fa = sub.add_parser("facts")
    fa.add_argument("--run", required=True)
    pb = sub.add_parser("probe-card")
    pb.add_argument("--run", required=True)
    pb.add_argument("--out", type=Path, default=Path("out/probe"))
    ab = sub.add_parser("answer-batch")
    ab.add_argument("--run", required=True)
    pl = sub.add_parser("probe-listed")
    pl.add_argument("listing", type=Path)
    pu = sub.add_parser("probe-usage")
    pu.add_argument("--run", required=True)
    d = sub.add_parser("done")
    d.add_argument("--fire", required=True)
    d.add_argument("--test", required=True)
    d.add_argument("--status", required=True)
    d.add_argument("--note", default="")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        for k, v in load_tests().items():
            print(f"{k:<26} {v['what']}")
        return 0
    if a.cmd == "fire":
        try:
            res = fire(a.test, a.note)
        except FireError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps(res))
        return 0
    if a.cmd == "answer-batch":
        print(json.dumps(answer_batch(a.run, Path("out/answer_batch.json"))))
        return 0
    if a.cmd == "result":
        rows = results(a.test)
        for row in rows[:10]:
            print(json.dumps(row))
        if not rows:
            print("no results on origin/main yet")
        return 0
    if a.cmd == "facts":
        doc = facts(a.run)
        print(f"runtime facts {a.run}: {doc['verdict']} (settings {doc['settings_env_loaded']}, "
              f"hook {doc['session_start_hook']['fresh_record']}, repo {doc['repo_reachable']}, "
              f"network {doc['network']})")
        return 0
    if a.cmd == "probe-card":
        print(json.dumps(probe_batches(a.run, a.out)))
        return 0
    if a.cmd == "probe-listed":
        print("present" if listed(a.listing) else "absent")
        return 0
    if a.cmd == "probe-usage":
        doc = {"run": a.run, "kind": "usage_sources", "measured_utc": _now(), **usage_sources()}
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"usage-{a.run}.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        print(f"usage sources {a.run}: {doc['verdict']} ({len(doc['files_with_usage_keys'])} files, "
              f"{len(doc['env_names'])} variable names)")
        return 0
    p = done(a.fire, a.test, a.status, a.note)
    print(f"wrote {p.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
