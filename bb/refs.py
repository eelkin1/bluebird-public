"""Resolve `{{ref:<id>|<format>}}` placeholders (level 3.2; Product Document section 10).

`resolve` returns (value, type, command) or raises RefError: an unresolved ref is never filled.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from bb import case as bbcase
from bb import output

PLACEHOLDER = re.compile(r"\{\{ref:(?P<ref>(?:[a-z][a-z0-9]*-)?[A-Za-z0-9]+(?:\.[A-Za-z0-9_]+)*)"
                         r"\|(?P<fmt>[A-Za-z][A-Za-z0-9_]*)\}\}")
HEX = re.compile(r"^[0-9a-f]{12}$")


class RefError(ValueError):
    pass


def _walk(node, path: list[str], ref: str):
    for key in path:
        if isinstance(node, list) and key.isdigit() and int(key) < len(node):
            node = node[int(key)]
        elif isinstance(node, dict) and key in node:
            node = node[key]
        else:
            raise RefError(f"{ref}: no field {key!r}")
    return node


def _event(rec: dict, eid: str, ref: str) -> dict:
    for e in rec.get("events", []):
        if e.get("event") == eid:
            return e
    raise RefError(f"{ref}: no event {eid}")


def _memo_judgment(case_id: str, run_id: str, seat: str, eid: str, ref: str, root) -> float:
    # Challenge seats (the Red Team) file their memo with the challenge files, not under memos/
    # (level 3.5: the Red Team's gut call could not be printed as dissent).
    paths = [bbcase.memo_path(case_id, run_id, rnd, seat, root) for rnd in (2, 1)]
    paths.append(bbcase.challenge_dir(case_id, run_id, root) / f"{seat}.json")
    for p in paths:
        if p.is_file():
            memo = json.loads(p.read_text())
            for e in memo.get("events", []):
                if e.get("id") == eid and e.get("judgment"):
                    return e["judgment"]["p"]
            raise RefError(f"{ref}: {seat} gave no judgment on {eid}")
    raise RefError(f"{ref}: no memo from {seat} in this run")


def _scout_item(case_id: str, run_id: str, n: str, ref: str, root) -> dict:
    """`scout-<N>`"""
    f = bbcase.run_dir(case_id, run_id, root) / "scout.json"
    if not f.is_file():
        raise RefError(f"{ref}: no scout.json in this run")
    items = json.loads(f.read_text()).get("items") or []
    if not n.isdigit() or int(n) >= len(items):
        raise RefError(f"{ref}: no Scout item {n}")
    return items[int(n)]


def _event_line(case_id: str, eid: str, ref: str, root) -> str:
    """The framed event in a few words, as the push says it: the one way a draft may state an event's amount."""
    from bb import render
    try:
        evs = json.loads((bbcase.case_path(case_id, root) / "question.json").read_text())["events"]
    except (OSError, ValueError, KeyError, bbcase.CaseError):
        raise RefError(f"{ref}: no question for this case") from None
    for e in evs:
        if e.get("id") == eid:
            return render.phrase(e)
    raise RefError(f"{ref}: no event {eid}")


def resolve(ref: str, case_id: str, run_id: str | None, root: Path | None = None):
    head, *path = ref.split(".")
    prefix, _, ident = head.rpartition("-")
    if prefix == "scout":
        if run_id is None or path:
            raise RefError(f"{ref}: use scout-<N> in a run")
        return _scout_item(case_id, run_id, ident, ref, root), "unofficial", "bb scout-ingest"
    if prefix == "q":
        if path != ["line"]:
            raise RefError(f"{ref}: use q-<event>.line")
        return _event_line(case_id, ident, ref, root), "event", "bb question"
    if prefix == "fail":
        try:
            line = json.loads((bbcase.run_dir(case_id, run_id, root) / "failures.json").read_text())["failures"][int(ident)]["line"]
        except (OSError, ValueError, KeyError, IndexError, TypeError, bbcase.CaseError):
            line = None
        if path != ["sign"] or not line:
            raise RefError(f"{ref}: no such sign in this run")
        return line, "event", "bb failsigns"
    if prefix in ("base", "asm", "jdg"):
        if run_id is None:
            raise RefError(f"{ref}: needs a run")
        if prefix == "jdg":
            if len(path) != 1:
                raise RefError(f"{ref}: use jdg-<event>.<seat>")
            return _memo_judgment(case_id, run_id, path[0].replace("_", "-"), ident, ref, root), \
                "judgment", None
        name = "baseline.json" if prefix == "base" else "assembled.json"
        f = bbcase.run_dir(case_id, run_id, root) / name
        if not f.is_file():
            raise RefError(f"{ref}: {name} not written for this run")
        val = _walk(_event(json.loads(f.read_text()), ident, ref), path, ref)
        kind = "computed" if prefix == "base" else "assembled"
        cmd = "bb baseline" if prefix == "base" else "bb assemble"
    else:
        if not HEX.match(ident):
            raise RefError(f"{ref}: not a saved output id")
        try:
            rec = output.load(case_id, ident, root)
        except (output.OutputError, OSError, ValueError) as e:
            raise RefError(f"{ref}: {e}") from None
        val = _walk(rec.get("data", {}), path, ref)
        kind, cmd = "computed", rec.get("command")
        if prefix == "told" and path[-1:] == ["line"] and isinstance(val, str):
            return val, "event", cmd
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise RefError(f"{ref}: not a number")
    return float(val), kind, cmd
