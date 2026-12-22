"""Environment check for bluebird-run (Implementation Plan level 1.2).

Run inside a standalone cloud session in the bluebird-run environment:

    python -m bb.envcheck

Standard library only, so it runs before `uv sync`. It never stores a response
body, a header or a token; URLs are redacted before they are written.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
ENV_DIR = ROOT / "ops" / "env" / "bluebird-run"
SETUP_MARKER = Path("/var/tmp/bluebird-setup.json")
REDACT_KEYS = {"token", "key", "apikey", "api_key", "sig", "signature", "hash"}
# The Synoptic token lives only in a network secret, never in a variable (the platform sets its own).
SECRET_NAME_RE = re.compile(r"SYNOPTIC", re.IGNORECASE)


@dataclass
class Fetched:
    status: int
    body: bytes


@dataclass
class Result:
    name: str
    kind: str  # reach | refuse | synoptic
    url: str  # redacted
    outcome: str  # reached | refused | error
    status: int | None
    detail: str
    passed: bool


Fetcher = Callable[[str, dict, float], Fetched]


class Refused(Exception):
    """The egress proxy refused the connection (host not allowed)."""


def load_allowlist(path: Path = ENV_DIR / "allowlist.txt") -> list[str]:
    lines = [ln.strip() for ln in path.read_text().splitlines()]
    return [ln for ln in lines if ln and not ln.startswith("#")]


def load_checks(path: Path = ENV_DIR / "checks.json") -> dict:
    return json.loads(path.read_text())


def host_allowed(host: str, patterns: list[str]) -> bool:
    """Exact host, or a leading `*.` that matches any subdomain (not the bare domain)."""
    host = host.lower().rstrip(".")
    for p in patterns:
        p = p.lower()
        if p.startswith("*."):
            if host.endswith(p[1:]) and host != p[2:]:
                return True
        elif host == p:
            return True
    return False


def redact(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query = [
        (k, "REDACTED" if k.lower() in REDACT_KEYS else v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query, safe="")))


def _ssl_context() -> ssl.SSLContext:
    cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    return ssl.create_default_context(cafile=cafile if cafile and Path(cafile).exists() else None)


def is_proxy_refusal(exc: BaseException) -> bool:
    text = str(getattr(exc, "reason", exc)).lower()
    return "tunnel connection failed" in text and "403" in text


def http_fetch(url: str, headers: dict, timeout: float, form: dict | None = None) -> Fetched:
    """GET (or a form POST when `form` is given) through the session's proxy (urllib reads
    HTTPS_PROXY). HTTP errors still count as reached."""
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            return Fetched(resp.status, resp.read(2_000_000))
    except urllib.error.HTTPError as e:
        return Fetched(e.code, e.read(2_000_000) if e.fp else b"")
    except (urllib.error.URLError, OSError) as e:
        if is_proxy_refusal(e):
            raise Refused(str(getattr(e, "reason", e))) from e
        raise


def _probe(url: str, headers: dict, timeout: float, fetch: Fetcher):
    try:
        got = fetch(url, headers, timeout)
        return got, "reached", got.status, f"HTTP {got.status}"
    except Refused as e:
        return None, "refused", None, f"proxy refused: {e}"[:200]
    except Exception as e:  # noqa: BLE001 - any other failure is inconclusive, never a pass for refuse
        return None, "error", None, f"{type(e).__name__}: {e}"[:200]


def synoptic_detail(body: bytes) -> tuple[bool, str]:
    """Pass only when Synoptic says RESPONSE_CODE 1 and returns at least one station."""
    try:
        doc = json.loads(body)
    except ValueError:
        return False, "response was not JSON"
    if not isinstance(doc, dict):
        return False, "response was not a JSON object"
    summary = doc.get("SUMMARY") or {}
    code = summary.get("RESPONSE_CODE")
    stations = doc.get("STATION") or []
    msg = str(summary.get("RESPONSE_MESSAGE", ""))[:120]
    ok = code == 1 and len(stations) > 0
    return ok, f"RESPONSE_CODE={code}; stations={len(stations)}; message={msg!r}"


def run_checks(checks: dict, allowlist: list[str], fetch: Fetcher = http_fetch) -> list[Result]:
    headers = {"User-Agent": checks["user_agent"], "Accept": "application/json, */*"}
    timeout = float(checks.get("timeout_s", 20))
    results: list[Result] = []

    for kind in ("reach", "refuse"):
        for t in checks[kind]:
            _, outcome, status, detail = _probe(t["url"], headers, timeout, fetch)
            passed = outcome == ("reached" if kind == "reach" else "refused")
            results.append(Result(t["name"], kind, redact(t["url"]), outcome, status, detail, passed))

    syn = checks["synoptic"]
    form = dict(syn.get("form", {}))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(syn["url"]).query)
    if any(k.lower() == "token" for k in list(form) + list(query)):
        raise ValueError("the Synoptic request must carry no token; the network secret adds it to the body")
    got, outcome, status, detail = _probe(syn["url"], headers, timeout,
                                          lambda u, h, t: fetch(u, h, t, form=form))
    passed = False
    if got is not None:
        passed, detail = synoptic_detail(got.body)
        detail = f"HTTP {got.status}; {detail}"
        passed = passed and got.status == 200
    results.append(Result(syn["name"], "synoptic", redact(syn["url"]), outcome, status, detail, passed))
    return results


def environment_facts(environ: dict | None = None, marker: Path = SETUP_MARKER) -> dict:
    environ = dict(os.environ if environ is None else environ)
    names = sorted(k for k in environ if SECRET_NAME_RE.search(k))
    setup = None
    if marker.exists():
        try:
            setup = json.loads(marker.read_text())
        except ValueError:
            setup = {"error": "setup marker is not JSON"}
    return {
        "bluebird_role": environ.get("BLUEBIRD_ROLE"),
        "bash_default_timeout_ms": environ.get("BASH_DEFAULT_TIMEOUT_MS"),
        "bash_max_timeout_ms": environ.get("BASH_MAX_TIMEOUT_MS"),
        "remote_session": environ.get("CLAUDE_CODE_REMOTE") == "true",
        "secret_like_variable_names": names,  # names only, never values
        "setup_marker": setup,
        "python": sys.version.split()[0],
    }


def static_checks(checks: dict, allowlist: list[str]) -> list[str]:
    """Problems with the check targets themselves (also enforced by the tests)."""
    problems = []
    for t in checks["reach"] + [checks["synoptic"]]:
        host = urllib.parse.urlsplit(t["url"]).hostname or ""
        if not host_allowed(host, allowlist):
            problems.append(f"reach target {t['name']} ({host}) is not on the allowlist")
    for t in checks["refuse"]:
        host = urllib.parse.urlsplit(t["url"]).hostname or ""
        if host_allowed(host, allowlist):
            problems.append(f"refuse target {t['name']} ({host}) is on the allowlist")
    return problems


def new_run_id(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    return f"envcheck-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"


def build_report(results: list[Result], facts: dict, run_id: str, now: dt.datetime) -> dict:
    role_ok = facts.get("bluebird_role") == "run"
    no_secret_vars = not facts.get("secret_like_variable_names")
    return {
        "run_id": run_id,
        "check": "bluebird-run environment (Implementation Plan level 1.2)",
        "time_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "passed": all(r.passed for r in results) and role_ok and no_secret_vars,
        "role_ok": role_ok,
        "no_secret_variables": no_secret_vars,
        "environment": facts,
        "results": [asdict(r) for r in results],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.envcheck", description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", default=str(ROOT / "ops" / "runs"))
    ap.add_argument("--run-id", default=None)
    args = ap.parse_args(argv)

    checks, allowlist = load_checks(), load_allowlist()
    problems = static_checks(checks, allowlist)
    if problems:
        print("check targets disagree with the allowlist:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 2

    now = dt.datetime.now(dt.timezone.utc)
    run_id = args.run_id or new_run_id(now)
    report = build_report(run_checks(checks, allowlist), environment_facts(), run_id, now)

    out = Path(args.out_dir) / f"{run_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")

    for r in report["results"]:
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['kind']:<8} {r['name']:<24} {r['outcome']:<8} {r['detail']}")
    print(f"{'PASS' if report['role_ok'] else 'FAIL'}  role     BLUEBIRD_ROLE={report['environment']['bluebird_role']}")
    print(f"{'PASS' if report['no_secret_variables'] else 'FAIL'}  secrets  secret-like variable names: "
          f"{report['environment']['secret_like_variable_names'] or 'none'}")
    print(f"\n{'ALL PASSED' if report['passed'] else 'SOME CHECKS FAILED'}  ->  {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
