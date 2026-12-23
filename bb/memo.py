"""Seat memos: find the memo JSON in a seat's hand-back and check it (level 3.1).

The memo contract (Agent Manual, Overview tab; `knowledge/desk-standards.md`) is
`schemas/memo.v1.json`. This module checks a memo in two passes:

1. the schema (`bb.schemalite`): fields, types, limits (3 moves, 8 evidence items), forms,
   evidence kinds, ids, `[judgment]` labels;
2. rules a schema can't say:
   - evidence ids are unique; every id a move or rating cites exists;
   - each move's magnitude lies inside its own range, and the range is ordered;
   - event ids are unique; a `no_basis` event has no basis refs, no judgment and no move;
   - `judgment` evidence has `ref: null`; observed and model evidence cite a ref;
   - round 1 has no ratings and no revision; round 2 must have a revision line;
   - every `{{...}}` in prose is a well-formed `{{ref:<id>|<format>}}` placeholder;
   - with the case's question: same case, events framed in it, the seat was asked a question;
   - with a set of registered mechanism codes (config/mechanisms.yaml, level 3.2): every code
     is registered or starts `NEW_`.

Caps (°F, log-odds, likelihood ratios) are not checked here: `bb assemble` applies them.
Bare digits in prose are `bb lint`'s job (level 3.2).

`extract(text)` takes a seat's final message and returns the memo object: the whole text if
it is JSON, else the last ```json fenced block, else the last top-level {...} that parses.

    python -m bb.memo check MEMO.json [--question cases/<id>/question.json]

prints {"ok": ..., "errors": [...]} and exits 0 when valid, 1 when not, 2 on unreadable input.
Standard library only, so the memo hooks can import it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # run as a file by a hook
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import schemalite  # noqa: E402

PLACEHOLDER = re.compile(r"\{\{ref:([a-z][a-z0-9]*-)?[A-Za-z0-9]+(\.[A-Za-z0-9_]+)*\|[A-Za-z][A-Za-z0-9_]*\}\}")
FENCE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)
PROSE_FIELDS = ("bottom_line", "revision")


class NoMemo(ValueError):
    """No JSON object could be found in the seat's text."""


def schema() -> dict:
    return schemalite.load("memo.v1.json")


def extract(text: str) -> dict:
    s = text.strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    for block in reversed(FENCE.findall(s)):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    dec = json.JSONDecoder()
    found = None
    i = s.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(s, i)
            if isinstance(obj, dict):
                found = obj
            i = s.find("{", end)
        except ValueError:
            i = s.find("{", i + 1)
    if found is None:
        raise NoMemo("no JSON object in the seat's message")
    return found


def _placeholders(path: str, text: str) -> list[str]:
    stripped = PLACEHOLDER.sub("", text)
    if "{{" in stripped or "}}" in stripped:
        return [f"{path}: malformed placeholder (use {{{{ref:<id>|<format>}}}})"]
    return []


LENIENT_LISTS = ("ratings", "what_would_change", "lessons", "gaps", "skill")


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def repair(memo: dict) -> list[str]:
    """Fix or drop, in place, the fields nothing downstream needs strictly; return what changed."""
    sch = schema()
    props = sch["properties"]
    done: list[str] = []
    extra = memo.get("seat_extra") if isinstance(memo.get("seat_extra"), dict) else {}
    for k in [k for k in memo if k not in props]:
        extra.setdefault("unexpected", {})[k] = memo.pop(k)
        done.append(f"moved unexpected field {k!r} to seat_extra.unexpected")
    if memo.get("round") == 1 and memo.get("ratings"):
        memo["ratings"] = []
        done.append("dropped ratings (they come in round two only)")
    if "skill" in memo and not isinstance(memo["skill"], list):   # logged only: it never costs a memo
        del memo["skill"]
        done.append("dropped skill (not a list)")
    for f in LENIENT_LISTS:
        items = memo.get(f)
        if not isinstance(items, list):
            continue
        item_schema = props[f]["items"]
        keep = [x for x in items if not schemalite.check(x, item_schema, sch)]
        if len(keep) < len(items):
            done.append(f"dropped {len(items) - len(keep)} invalid item(s) from {f}")
        cap = props[f].get("maxItems")
        if cap is not None and len(keep) > cap:
            done.append(f"cut {f} to its limit of {cap}")
            keep = keep[:cap]
        memo[f] = keep
    ev = memo.get("evidence")
    if isinstance(ev, list):
        cited = {e for mv in memo.get("moves") or [] if isinstance(mv, dict)
                 for e in (mv.get("evidence") or []) if isinstance(e, str)}
        cited |= {r.get("eid") for r in memo.get("ratings") or [] if isinstance(r, dict)}
        esch = props["evidence"]["items"]
        keep = [x for x in ev if not (isinstance(x, dict) and x.get("eid") not in cited
                                      and (schemalite.check(x, esch, sch) or _placeholders("", str(x.get("text", "")))))]
        cap = props["evidence"]["maxItems"]
        while len(keep) > cap:
            spare = next((x for x in reversed(keep) if isinstance(x, dict) and x.get("eid") not in cited), None)
            if spare is None:
                break
            keep.remove(spare)
        if len(keep) < len(ev):
            done.append(f"dropped {len(ev) - len(keep)} uncited evidence item(s) that were invalid or over the limit")
        memo["evidence"] = keep
    for f in ("bottom_line", "revision"):
        if isinstance(memo.get(f), str) and len(memo[f]) > props[f]["maxLength"]:
            memo[f] = _cut(memo[f], props[f]["maxLength"])
            done.append(f"cut {f} to {props[f]['maxLength']} characters")
    if memo.get("round") == 2 and not isinstance(memo.get("revision"), str):
        memo["revision"] = "No revision line given."
        done.append("added a placeholder revision line")
    if done:
        extra["checker_repairs"] = extra.get("checker_repairs", []) + done
    if extra or "seat_extra" in memo:
        memo["seat_extra"] = extra
    return done


def check(memo, question: dict | None = None, registered: set[str] | None = None,
          numbers: bool = False) -> list[str]:
    """Errors that make the memo unusable (empty list = usable). Repairs the lenient parts of a
    dict memo in place first (see `repair`), so the caller saves the repaired object.

    `numbers=True` also refuses numbers typed in prose (level BQ). The memo hook sets it on the first
    hand-back only, so a seat sees its slips on the one re-ask but a slip never nulls a memo."""
    if isinstance(memo, dict):
        repair(memo)
    errs = schemalite.check(memo, schema())
    if errs or not isinstance(memo, dict):
        return errs  # cross-field rules assume the shape is right

    eids = [e["eid"] for e in memo["evidence"]]
    if len(set(eids)) != len(eids):
        errs.append("$.evidence: duplicate eid")
    known = set(eids)
    for i, ev in enumerate(memo["evidence"]):
        p = f"$.evidence[{i}]"
        if ev["kind"] == "judgment" and ev["ref"] is not None:
            errs.append(f"{p}: judgment evidence has ref null")
        if ev["kind"] != "judgment" and ev["ref"] is None:
            errs.append(f"{p}: {ev['kind']} evidence must cite a ref")
        errs += _placeholders(f"{p}.text", ev["text"])

    ids = [e["id"] for e in memo["events"]]
    if len(set(ids)) != len(ids):
        errs.append("$.events: duplicate event id")
    no_basis = set()
    for i, ev in enumerate(memo["events"]):
        if ev.get("no_basis"):
            no_basis.add(ev["id"])
            if ev["basis_refs"] or "judgment" in ev:
                errs.append(f"$.events[{i}]: a no_basis event has no basis refs and no judgment")

    for i, mv in enumerate(memo["moves"]):
        p = f"$.moves[{i}]"
        lo, hi = mv["range"]
        if lo > hi:
            errs.append(f"{p}.range: low end above high end")
        elif not lo <= mv["magnitude"] <= hi:
            errs.append(f"{p}.magnitude: outside its own range")
        missing = [e for e in mv["evidence"] if e not in known]
        if missing:
            errs.append(f"{p}.evidence: unknown eid(s) {missing}")
        if mv["event"] not in ids:
            errs.append(f"{p}.event: {mv['event']} is not in this memo's events")
        if mv["event"] in no_basis:
            errs.append(f"{p}: a move on an event marked no_basis")
        code = mv["mechanism_code"]
        if registered is not None and not code.startswith("NEW_") and code not in registered:
            errs.append(f"{p}.mechanism_code: {code} is not registered (novel moves start NEW_)")

    unknown_r = [r for r in memo["ratings"] if r["eid"] not in known]
    if unknown_r:                     # lenient: a rating of evidence that isn't there is dropped
        memo["ratings"] = [r for r in memo["ratings"] if r["eid"] in known]
        memo.setdefault("seat_extra", {}).setdefault("checker_repairs", []).append(
            f"dropped {len(unknown_r)} rating(s) of unknown evidence")
    if memo["round"] == 1 and "revision" in memo:
        memo.pop("revision")          # lenient: a round-one revision line is simply not used

    for f in PROSE_FIELDS:
        if f in memo:
            errs += _placeholders(f"$.{f}", memo[f])
    bad_s = [s for s in memo["what_would_change"] if _placeholders("", s["text"])]
    if bad_s:
        memo["what_would_change"] = [s for s in memo["what_would_change"] if s not in bad_s]
        memo.setdefault("seat_extra", {}).setdefault("checker_repairs", []).append(
            f"dropped {len(bad_s)} signpost(s) with a malformed placeholder")

    if question is not None:
        if memo["case"] != question.get("case"):
            errs.append(f"$.case: memo is for {memo['case']}, question is {question.get('case')}")
        framed = {e.get("id") for e in question.get("events", [])}
        stray = [e for e in ids if e not in framed]
        if stray:
            errs.append(f"$.events: event(s) {stray} not framed in question.json")
        if memo["seat"] not in question.get("seat_questions", {}):
            errs.append(f"$.seat: {memo['seat']} was not asked a question in this case")
    typed = typed_numbers(memo) if numbers else []
    if typed:
        errs.append("typed numbers in prose: " + ", ".join(repr(t) for t in dict.fromkeys(typed))
                    + ". Cite each with {{ref:<ref>|<format>}} or say it in words without a number"
                    " (\"near the line\", \"a minority of members\"); clock times like 7 pm are fine")
    return errs


PROSE_KEYS = ("bottom_line", "text", "gaps", "reason")


def _prose(obj, out: list[str], key: str = "") -> list[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _prose(v, out, k)
    elif isinstance(obj, list):
        for v in obj:
            _prose(v, out, key)
    elif isinstance(obj, str) and key in PROSE_KEYS:
        out.append(obj)
    return out


def typed_numbers(memo: dict) -> list[str]:
    """Numbers typed in the memo's prose outside a {{ref}} (bb lint's rule; a sentence that says
    "(judgment)" may carry a judgment number). The seat evals' no_typed_numbers rule uses this, and
    since level BQ the hand-back check does too, so a seat sees its slips on the one re-ask."""
    from bb import numcheck   # standard library only: the memo hook imports this module

    cfg = numcheck.load_json()
    bad = []
    for text in _prose(memo, []):
        clean = re.sub(r"\{\{[^}]*\}\}", "", text)
        for sent in re.split(r"(?<=[.!?])\s+", clean):
            if "(judgment)" in sent.lower():
                continue
            bad += [tok for _, tok in numcheck.bare_digits(sent, cfg, vague=False)]
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.memo")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check one memo file (JSON, or a seat's message holding it)")
    c.add_argument("memo")
    c.add_argument("--question")
    a = ap.parse_args(argv)
    try:
        memo = extract(Path(a.memo).read_text())
        question = json.loads(Path(a.question).read_text()) if a.question else None
    except (OSError, ValueError) as e:
        print(json.dumps({"ok": False, "errors": [f"unreadable: {e}"]}))
        return 2
    errs = check(memo, question)
    print(json.dumps({"ok": not errs, "errors": errs}, indent=1))
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())
