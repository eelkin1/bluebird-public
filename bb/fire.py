"""Scheduled runs have no `fire_trigger` tool, so code starts `bluebird-alert` and
`desk-briefing` with each task's own API token:

    python -m bb.fire <task-name> --text TEXT [--run RUN]"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "ops" / "policy" / "triggers.json"
FIRE_URL = "https://api.anthropic.com/v1/claude_code/routines/{tid}/fire"
HEADERS = {"anthropic-version": "2023-06-01", "anthropic-beta": "experimental-cc-routine-2026-04-01",
           "content-type": "application/json"}
TRIG_RE = re.compile(r"trig_[A-Za-z0-9]{8,64}")
TOKEN_ENV_RE = re.compile(r"BLUEBIRD_FIRE_TOKEN_[A-Z]{2,20}")
RUN_ID_RE = re.compile(r"[A-Za-z0-9_-]{4,60}")


class FireError(Exception):
    pass


@dataclass
class Reply:
    status: int
    body: bytes
    retry_after: float | None = None


Poster = Callable[[str, dict, bytes, float], Reply]


def http_post(url: str, headers: dict, body: bytes, timeout: float) -> Reply:
    from bb.envcheck import _ssl_context

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            return Reply(resp.status, resp.read(100_000))
    except urllib.error.HTTPError as e:
        ra = e.headers.get("Retry-After") if e.headers else None
        try:
            retry = float(ra) if ra else None
        except ValueError:
            retry = None
        return Reply(e.code, e.read(100_000) if e.fp else b"", retry)


def load_rules(path: Path = POLICY) -> dict:
    data = json.loads(path.read_text())
    return {r.get("name"): {"trigger_id": tid, **r} for tid, r in (data.get("triggers") or {}).items()}


def resolve(task: str, text: str, rules: dict) -> tuple[str, str]:
    rule = rules.get(task)
    if not rule:
        raise FireError(f"{task!r} is not on ops/policy/triggers.json")
    tid, env = rule["trigger_id"], rule.get("token_env")
    if not TRIG_RE.fullmatch(tid):
        raise FireError(f"bad trigger id for {task}")
    if not isinstance(env, str) or not TOKEN_ENV_RE.fullmatch(env):
        raise FireError(f"{task} has no token_env in ops/policy/triggers.json")
    if re.fullmatch(rule["text_regex"], text) is None:
        raise FireError(f"fire text for {task} does not match its rule")
    return tid, env


def fire(task: str, text: str, *, rules: dict | None = None, environ=os.environ,
         post: Poster = http_post, sleep=time.sleep, timeout: float = 20.0) -> dict:
    tid, env = resolve(task, text, rules if rules is not None else load_rules())
    token = environ.get(env, "")
    if not token:
        raise FireError(f"{env} is not set in this environment")
    headers = {**HEADERS, "authorization": f"Bearer {token}"}
    body = json.dumps({"text": text}).encode()
    url = FIRE_URL.format(tid=tid)
    reply = post(url, headers, body, timeout)
    retried = False
    if reply.status == 429:
        retried = True
        sleep(min(reply.retry_after or 5.0, 30.0))
        reply = post(url, headers, body, timeout)
    session_url = None
    error = None
    if reply.status == 200:
        try:
            session_url = json.loads(reply.body).get("claude_code_session_url")
        except ValueError:
            pass
    else:
        try:
            error = (json.loads(reply.body).get("error") or {}).get("type")
        except (ValueError, AttributeError):
            error = None
    result = {"task": task, "trigger_id": tid, "status": reply.status, "ok": reply.status == 200,
              "session_url": session_url, "error": error, "retried": retried}
    if token in json.dumps(result):  # belt and braces: the token never leaves this function
        raise FireError("refusing to return a result that contains the token")
    return result


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def log(run_id: str, text: str, result: dict) -> Path:
    folder = Path(os.environ.get("BLUEBIRD_RUNS_DIR", ROOT / "ops" / "runs")) / "fires"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{run_id}.jsonl"
    with open(path, "a") as f:
        f.write(json.dumps({"utc": now_utc(), "text": text, **result}, sort_keys=True) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.fire")
    ap.add_argument("task", help="task name on ops/policy/triggers.json, e.g. desk-briefing")
    ap.add_argument("--text", required=True)
    ap.add_argument("--run", default="adhoc", help="run id for the log file")
    a = ap.parse_args(argv)
    if not RUN_ID_RE.fullmatch(a.run):
        ap.error("--run must be 4-60 letters, digits, '-' or '_'")
    try:
        if (ROOT / "ops" / "PAUSE").exists():      # level 5.1: paused runs start no other task (section 25)
            raise FireError("ops/PAUSE exists: nothing is fired while Bluebird is paused")
        result = fire(a.task, a.text)
    except FireError as e:
        result = {"task": a.task, "ok": False, "status": None, "error": str(e)}
    log(a.run, a.text, result)
    print(f"fire {a.task}: {'OK ' + str(result.get('session_url')) if result['ok'] else 'FAILED ' + str(result.get('error') or result.get('status'))}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
