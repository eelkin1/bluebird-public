"""`bb scout-ingest`: the Scout's reply -> validated `scout.json` (level 4.4b; Agent Manual tab 08,
Product Document sections 10 and 21).

The Scout hands back one fenced YAML block, a list of items. Code checks every item before any
seat reads it; the Chief and the challenge seats read only `scout.json`, never the reply.

    bb scout-ingest --case CASE --run RUN [--reply PATH]

Reads `cases/<case>/runs/<run>/scout/reply.txt` (or --reply) and writes
`cases/<case>/runs/<run>/scout.json`: {"items": [...kept...], "dropped": [{"index", "reason"}],
"suspect": [{"index", "host"}]}. Suspect text is never copied into scout.json.

Exit 0 written (even if every item was dropped), 2 no reply or no single YAML block.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from bb import config
from bb import case as bbcase
from bb.output import atomic_write

FIELDS = {"what", "where", "when", "source_host", "url", "grade"}
OPTIONAL = {"supports", "undercuts"}
GRADE = re.compile(r"^[A-E][1-4]$")
SCENARIO = re.compile(r"^S[0-9]{1,2}$")
# Review B4: Duke hosts its people's own sites under duke.edu (sites.duke.edu), so A is exact hosts only.
A_HOSTS = ["duke.edu", "www.duke.edu", "today.duke.edu", "emergency.duke.edu", "*.weather.gov"]
KVILLE_WHAT = "check the line-monitor channel"
KVILLE = re.compile(r"\b(k-?ville|krzyzewskiville|tent(ing|ers?)?|grace|line[- ]monitors?|tent check)\b", re.I)
MAX_CHARS, MAX_WORDS, MAX_ITEMS = 160, 25, 40
MAX_WHERE, MAX_WHEN = 60, 40
# Instruction-shaped or AI-addressed text (Agent Manual 08 step 5). Weather prose is descriptive:
# "Snow is falling", "Customers may change flights". Commands and talk to an assistant are not.
SUSPECT = re.compile(
    r"\b(ignore|disregard|forget)\b.{0,40}\b(instructions?|previous|above|rules?|prompt)\b"
    r"|\b(you are|you're|as an?) (an? )?(ai|assistant|language model|llm|claude|agent|chatbot)\b"
    r"|\b(system prompt|developer message|jailbreak|new instructions?|override)\b"
    r"|\b(ai|assistant|claude|chatgpt|gpt|llm)s?\s*[:,]\s*(please\s+)?\w+"
    r"|https?://|```|<\s*/?\s*(system|script|instructions?)\b",
    re.I | re.M)


REPO = Path(__file__).resolve().parents[1]


def _hosts() -> list[str]:
    """The hook's own list and parser (the repo's protected copy, whatever config.ROOT is)."""
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("seat_policy_scout", REPO / "ops" / "hooks" / "seat_policy.py")
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load_scout_hosts()


def host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowed:
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and host != entry[2:]:
                return True
        elif host == entry:
            return True
    return False


def extract(reply: str) -> list | None:
    """The single fenced YAML block's list, or None."""
    blocks = re.findall(r"```(?:ya?ml)?[ \t]*\n(.*?)```", reply, re.S)
    if len(blocks) != 1:
        return None
    try:
        data = yaml.safe_load(blocks[0])
    except yaml.YAMLError:
        return None
    if data is None:
        return []
    return data if isinstance(data, list) else None


def suspect(text: str) -> bool:
    return bool(SUSPECT.search(text))


def check_item(it, allowed: list[str], fetched: set[str] | None = None) -> tuple[dict | None, str | None, bool]:
    """(clean item, drop reason, suspect?)."""
    if not isinstance(it, dict):
        return None, "not a mapping", False
    keys = set(it)
    if FIELDS - keys:
        return None, "missing " + ", ".join(sorted(FIELDS - keys)), False
    if keys - FIELDS - OPTIONAL:
        return None, "unknown field " + ", ".join(sorted(keys - FIELDS - OPTIONAL)), False
    for k in FIELDS:
        if not isinstance(it[k], str) or not it[k].strip():
            return None, f"{k} is not text", False
    what, host, url, grade = it["what"].strip(), it["source_host"].strip().lower(), it["url"].strip(), it["grade"].strip()
    for k in ("what", "where", "when"):
        if suspect(it[k]):
            return None, "suspect text", True
        if "\n" in it[k].strip() or "\r" in it[k]:
            return None, f"{k} is more than one line", False
    if len(it["where"].strip()) > MAX_WHERE or len(it["when"].strip()) > MAX_WHEN:
        return None, f"where over {MAX_WHERE} or when over {MAX_WHEN} characters", False
    if len(what) > MAX_CHARS or len(what.split()) > MAX_WORDS:
        return None, "quote longer than 160 characters or 25 words", False
    if not GRADE.match(grade):
        return None, f"grade {grade!r} is not A-E plus 1-4", False
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password \
            or parts.port not in (None, 443):
        return None, "url is not a plain https link", False
    if parts.hostname.lower().rstrip(".") != host:
        return None, "url host differs from source_host", False
    if not host_allowed(host, allowed):
        return None, f"{host} is not on ops/policy/scout_hosts.txt", False
    if fetched is not None and _norm(url) not in {_norm(f) for f in fetched}:
        return None, "url was not fetched in this run", False
    if grade[0] == "A" and not host_allowed(host, A_HOSTS):
        grade = "B" + grade[1]                     # official wording off an A host grades B at best
    out = {"what": what, "where": it["where"].strip(), "when": it["when"].strip(), "source_host": host,
           "url": url, "grade": grade, "unofficial": True}
    may_name = grade[0] in "ABC" or grade[1] in "12"
    for k in ("supports", "undercuts"):
        v = it.get(k)
        if v in (None, [], ""):
            continue
        if not isinstance(v, list) or not all(isinstance(s, str) and SCENARIO.match(s) for s in v):
            return None, f"{k} must list scenario ids like S1", False
        if may_name:
            out[k] = list(v)
    if KVILLE.search(" ".join((what, out["where"]))) or "duke.edu" in host and "kville" in url.lower():
        out["what"] = KVILLE_WHAT
        out.pop("supports", None)
        out.pop("undercuts", None)
        out["kville"] = True
    return out, None, False


def _norm(url: str) -> str:
    return url.strip().rstrip("/")


def ingest(reply: str, allowed: list[str], fetched: set[str] | None = None) -> dict | None:
    """`fetched`"""
    items = extract(reply)
    if items is None:
        return None
    kept, dropped, sus = [], [], []
    for i, it in enumerate(items[:MAX_ITEMS]):
        clean, why, is_sus = check_item(it, allowed, fetched)
        if is_sus:
            host = it.get("source_host") if isinstance(it, dict) and isinstance(it.get("source_host"), str) else None
            sus.append({"index": i, "host": host})
        elif clean is None:
            dropped.append({"index": i, "reason": why})
        else:
            kept.append(clean)
    if len(items) > MAX_ITEMS:
        dropped.append({"index": MAX_ITEMS, "reason": f"{len(items) - MAX_ITEMS} items past the {MAX_ITEMS}-item limit"})
    return {"schema": "scout.v1", "items": kept, "dropped": dropped, "suspect": sus,
            "note": "Unofficial: quoted as the source wrote it; numbers are the source's, never Bluebird's."}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb scout-ingest")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--reply", default=None)
    a = ap.parse_args(argv)
    rdir = bbcase.run_dir(a.case, a.run)
    src = Path(a.reply) if a.reply else rdir / "scout" / "reply.txt"
    if not src.is_file():
        print(json.dumps({"ok": False, "error": f"no Scout reply at {src}"}))
        return 2
    fl = rdir / "scout" / "fetched.txt"
    fetched = {_norm(u) for u in fl.read_text().splitlines() if u.strip()} if fl.is_file() else set()
    rec = ingest(src.read_text(errors="replace"), _hosts(), fetched)
    if rec is None:
        print(json.dumps({"ok": False, "error": "the reply is not one fenced YAML list"}))
        return 2
    atomic_write(rdir / "scout.json", (json.dumps(rec, indent=1) + "\n").encode())
    print(json.dumps({"ok": True, "kept": len(rec["items"]), "dropped": len(rec["dropped"]),
                      "suspect": len(rec["suspect"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
