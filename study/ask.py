"""Asks the forecasters, through Claude Code in print mode, with every tool switched off. Safe to stop and start again at any time."""
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import answers
import seats
from lib import CFG, DATA, pages, write

LIMIT = re.compile(r"limit|overloaded|too many requests|\b429\b|\b529\b|try again later", re.I)
SIGN_IN = re.compile(r"authenticat|log ?in|sign(?:ed)? ?in|api key|credit balance|billing", re.I)
STOP = threading.Event()


class Pause(Exception):
    """A usage limit, or a busy server: wait and ask again."""


class Halt(Exception):
    """Something only a person can fix, such as signing in."""


def claude() -> str:
    exe = os.environ.get("CLAUDE_BIN") or shutil.which("claude")
    if not exe:
        raise Halt("Claude Code is not installed, or this window can't find it. Install it, open a new window, and try again.")
    return exe


def environment() -> dict:
    """The person's own sign-in only. An API key would be charged by use, and settings of a Claude Code session around this one must not leak in."""
    drop = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDECODE")
    return {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("CLAUDE_CODE_SESSION")} | {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def run(system: str, message: str, model: str, effort: str, stream: bool = False) -> list[dict]:
    """One sealed question: an empty folder, no tools, no memory, no project files, no connectors. Returns Claude Code's own records."""
    with tempfile.TemporaryDirectory(prefix="study-") as d:
        f = Path(d) / "page.txt"
        f.write_text(system, encoding="utf-8")
        cmd = [claude(), "-p", "--safe-mode", "--model", model, "--effort", effort, "--tools", "", "--disallowedTools", "mcp__*", "--strict-mcp-config", "--no-session-persistence",
               "--system-prompt-file", str(f), "--output-format", *(["stream-json", "--verbose"] if stream else ["json"])]
        try:
            r = subprocess.run(cmd, input=message, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=d, env=environment(), timeout=CFG["call"]["timeout_s"])
        except subprocess.TimeoutExpired:
            return [{"type": "result", "is_error": True, "result": "no answer in time"}]
    out = []
    for ln in r.stdout.splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    if not any(isinstance(x, dict) and x.get("type") == "result" for x in out):
        out.append({"type": "result", "is_error": True, "result": (r.stderr or r.stdout or f"exit {r.returncode}").strip()[-400:]})
    return [x for x in out if isinstance(x, dict)]


def read_json(text: str):
    a, b = text.find("{"), text.rfind("}")
    try:
        return json.loads(text[a:b + 1])
    except ValueError:
        return None


def tokens(res: dict) -> dict:
    u = res.get("usage") or {}
    return {k: u.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")}


def ask(page: dict, arm: str) -> bool:
    """One answer, kept whole with who served it and what it used. A bad answer is asked for once more, then recorded as failed."""
    f, s = answers.path(page["id"], arm), CFG["arms"][arm]
    system, message = seats.prompt(page, arm)
    model, last = CFG["models"][s["model"]], ""
    for _ in range(CFG["call"]["tries"]):
        t0 = time.time()
        res = next(x for x in reversed(run(system, message, model, s["effort"])) if x.get("type") == "result")
        said = str(res.get("result") or "")
        if res.get("is_error"):
            if LIMIT.search(said):
                raise Pause(said[:200])
            if SIGN_IN.search(said):
                raise Halt(said[:300])
            last = said[:300]
            continue
        served = sorted(res.get("modelUsage") or {})
        if served and not any(m.startswith(model) for m in served):
            last = f"another model answered: {served}"
            continue
        d = read_json(said)
        if d is None or answers.moves(page["id"], arm, d) is None:
            last = "not a whole answer: " + said[:200]
            continue
        write(f, {"moves": d["moves"], "remembered": bool(d.get("remembered")), "model": model, "effort": s["effort"], "served": served, "tokens": tokens(res),
                  "seconds": round(time.time() - t0), "at": f"{datetime.now():%Y-%m-%dT%H:%M:%S}", "asked": hashlib.sha256((system + "\0" + message).encode()).hexdigest()})
        return True
    write(f, {"failed": last, "model": model, "at": f"{datetime.now():%Y-%m-%dT%H:%M:%S}"})
    return False


def todo(page: dict, stage: int) -> list[str]:
    return [a for a in answers.arms(page, stage) if not answers.path(page["id"], a).exists()]


def stage_pages(stage: int) -> list[dict]:
    """The pages somebody is asked about: the first weeks' have no number from the trained code to start from."""
    return [p for p in pages(stage) if (DATA / "keys" / f"{p['id']}.json").exists() and answers.arms(p, stage)]


def stage(n: int, at_once: int, most: int | None) -> int:
    """Asks what is left of a stage; returns how many pages are still unfinished."""
    left = [p for p in stage_pages(n) if todo(p, n)]
    ahead, total, t0, done, lock, calls = left[:most], len(stage_pages(n)), time.time(), [0], threading.Lock(), [0, 0]
    print(f"{CFG['stages'][n]['name']}: {total - len(left)} of {total} pages done, asking about {len(ahead)} now", flush=True)

    def one(page):
        for arm in todo(page, n):
            while not STOP.is_set():
                try:
                    ok = ask(page, arm)
                    with lock:
                        calls[0] += 1
                        calls[1] += not ok
                    break
                except Pause as e:
                    print(f"  {datetime.now():%H:%M} usage limit or busy server ({e}). Waiting {CFG['call']['limit_wait_min']} minutes, then trying again. You can also stop with Ctrl+C and come back.", flush=True)
                    STOP.wait(60 * CFG["call"]["limit_wait_min"])
            if STOP.is_set():
                return
        with lock:
            done[0] += 1
            each = (time.time() - t0) / done[0]
            print(f"  {datetime.now():%H:%M} page {total - len(left) + done[0]} of {total}; {calls[0]} answers this time, {calls[1]} failed; about {each * (len(ahead) - done[0]) / 3600:.1f} hours left of these", flush=True)

    ex = cf.ThreadPoolExecutor(at_once)
    jobs = [ex.submit(one, p) for p in ahead]
    try:
        for j in cf.as_completed(jobs):
            j.result()
    except (KeyboardInterrupt, Halt):
        STOP.set()
        ex.shutdown(wait=True, cancel_futures=True)
        raise
    ex.shutdown()
    return sum(bool(todo(p, n)) for p in stage_pages(n))
